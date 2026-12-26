use std::{
	borrow::Cow,
	fmt, iter,
	sync::{Arc, Mutex, OnceLock},
};

use binstalk_types::cargo_toml_binstall::{SigningAlgorithm, Strategy};
use compact_str::{CompactString, ToCompactString};
use either::Either;
use itertools::Itertools;
use leon::Template;
use strum::IntoEnumIterator;
use tracing::{debug, info, trace, warn};
use url::Url;

use crate::fetchers::{
	Data, FetchError, InvalidPkgFmtError, RepoInfo, SignaturePolicy, SignatureVerifier, TargetDataErased, common::*,
};

pub const FETCHER_GH_CRATE_META: &str = "GhCrateMeta";

pub(crate) mod hosting;
mod probe;
use probe::{Candidate, Probe};

pub struct GhCrateMeta {
	client: Client,
	gh_api_client: GhApiClient,
	data: Arc<Data>,
	target_data: Arc<TargetDataErased>,
	signature_policy: SignaturePolicy,
	resolution: OnceLock<Resolved>,
	receipt: OnceLock<crate::fetchers::Receipt>,
}

#[derive(Debug)]
struct Resolved {
	url: Url,
	pkg_fmt: PkgFmt,
	archive_suffix: Option<String>,
	repo: Option<String>,
	subcrate: Option<String>,
	/// The alias from [`target_arch_aliases`] that `{ target-arch }` was
	/// rendered as in `url`, if not the architecture's own name.
	target_arch: Option<&'static str>,
	response: Mutex<Option<Response>>,
}

/// Other names commonly used for an architecture in release assets, tried
/// after the architecture's own name when `pkg-url` uses `{ target-arch }`.
///
/// Keep this short: each alias is one more request per `pkg-url` candidate.
pub(crate) fn target_arch_aliases(target_arch: &str) -> &'static [&'static str] {
	match target_arch {
		"aarch64" => &["arm64"],
		"x86_64" => &["amd64"],
		_ => &[],
	}
}

/// All candidates a template may render for this target.
fn candidate_urls<'a>(
	data: &'a Data,
	target: &'a TargetDataErased,
	pkg_fmt: PkgFmt,
	pkg_url: &'a Template<'_>,
	repo: Option<&'a str>,
	subcrate: Option<&'a str>,
) -> impl Iterator<Item = Result<Candidate, FetchError>> + 'a {
	// `None` renders the architecture's own name, which is tried first.
	let target_arches = iter::once(None).chain(
		pkg_url
			.has_key("target-arch")
			.then(|| target.target_related_info.get_value("target-arch"))
			.flatten()
			.map(|target_arch| target_arch_aliases(&target_arch))
			.unwrap_or_default()
			.iter()
			.copied()
			.map(Some),
	);

	let exts = if pkg_url.has_any_of_keys(&["format", "archive-format", "archive-suffix"]) {
		// build up list of potential URLs
		Either::Left(
			pkg_fmt
				.extensions(target.target.contains("windows"))
				.iter()
				.copied()
				.map(Some),
		)
	} else {
		Either::Right(iter::once(None))
	};

	let per_bin = pkg_url.has_key("bin");
	target_arches
		.cartesian_product(exts)
		.filter_map(move |(target_arch, ext)| {
			let mut ctx =
				Context::from_data_with_repo(data, &target.target, &target.target_related_info, ext, repo, subcrate);
			ctx.target_arch = target_arch;
			match ctx.render_pkg_url(pkg_url) {
				// crabx installs a single archive, so only validate per-binary URLs.
				Ok(_) if per_bin => None,
				Ok(url) => Some(Ok(Candidate::new(url, pkg_fmt, ext, target_arch))),
				Err(err) => Some(Err(err)),
			}
		})
}

#[async_trait::async_trait]
impl super::Fetcher for GhCrateMeta {
	fn new(
		client: Client,
		gh_api_client: GhApiClient,
		data: Arc<Data>,
		target_data: Arc<TargetDataErased>,
		signature_policy: SignaturePolicy,
	) -> Arc<dyn super::Fetcher> {
		Arc::new(Self {
			client,
			gh_api_client,
			data,
			target_data,
			signature_policy,
			resolution: OnceLock::new(),
			receipt: OnceLock::new(),
		})
	}

	fn find(self: Arc<Self>) -> JoinHandle<Result<bool, FetchError>> {
		tokio::spawn(async move {
			let info = self.data.get_repo_info(&self.client).await?;

			let repo = info.map(|info| info.repo.as_str().trim_end_matches('/'));
			let subcrate = info.and_then(|info| info.subcrate.as_deref());
			let invalid_pkg_url = |err| FetchError::InvalidPkgUrl(Box::new(err));

			let mut pkg_fmt = self.target_data.meta.pkg_fmt;

			let explicit = self.target_data.meta.pkg_url.is_some();
			let pkg_urls = if let Some(pkg_url) = self.target_data.meta.pkg_url.as_deref() {
				let template = Template::parse(pkg_url).map_err(|err| invalid_pkg_url(err.into()))?;

				if pkg_fmt.is_none() && !template.has_any_of_keys(&["format", "archive-format", "archive-suffix"]) {
					// The crate does not specify the pkg-fmt, yet its pkg-url
					// template doesn't contains format, archive-format or
					// archive-suffix which is required for automatically
					// deducing the pkg-fmt.
					//
					// We will attempt to guess the pkg-fmt there, but this is
					// just a best-effort
					pkg_fmt = PkgFmt::guess_pkg_format(pkg_url);

					let crate_name = &self.data.name;
					let version = &self.data.version;
					let target = &self.target_data.target;

					if pkg_fmt.is_none() {
						// No format placeholder needs a guessed format in order to render.
						let ctx = Context::from_data_with_repo(
							&self.data,
							target,
							&self.target_data.target_related_info,
							None,
							repo,
							subcrate,
						);
						ctx.render_pkg_url(&template).map_err(invalid_pkg_url)?;
						return Err(InvalidPkgFmtError {
							crate_name: crate_name.clone(),
							version: version.clone(),
							target: target.into(),
							pkg_url: pkg_url.into(),
							reason: &"pkg-fmt is not specified, yet pkg-url does not contain format, \
                                archive-format or archive-suffix which is required for automatically \
                                deducing pkg-fmt",
						}
						.into());
					}

					warn!(
						"Crate {crate_name}@{version} on target {target} does not specify pkg-fmt \
                        but its pkg-url also does not contain key format, archive-format or \
                        archive-suffix.\nbinstall was able to guess that from pkg-url, but \
                        just note that it could be wrong:\npkg-fmt=\"{pkg_fmt}\", pkg-url=\"{pkg_url}\"",
						pkg_fmt = pkg_fmt.unwrap(),
					);
				}

				Either::Left(iter::once(template))
			} else if let Some(RepoInfo {
				repo, repository_host, ..
			}) = info
			{
				if let Some(pkg_urls) = repository_host.get_default_pkg_url_template() {
					let has_subcrate = subcrate.is_some();

					Either::Right(
						pkg_urls
							.map(Template::cast)
							.filter(move |template| has_subcrate || !template.has_key("subcrate")),
					)
				} else {
					warn!(
						concat!(
							"Unknown repository {}, cargo-binstall cannot provide default pkg_url for it.\n",
							"Please ask the upstream to provide it for target {}."
						),
						repo, self.target_data.target
					);

					return Ok(false);
				}
			} else {
				warn!(
					concat!(
						"Package does not specify repository, cargo-binstall cannot provide default pkg_url for it.\n",
						"Please ask the upstream to provide it for target {}."
					),
					self.target_data.target
				);

				return Ok(false);
			};

			let pkg_fmts = if let Some(pkg_fmt) = pkg_fmt {
				Either::Left(iter::once(pkg_fmt))
			} else {
				Either::Right(PkgFmt::iter())
			};

			let mut candidates = Vec::new();
			for pkg_url in pkg_urls {
				for pkg_fmt in pkg_fmts.clone() {
					for candidate in candidate_urls(&self.data, &self.target_data, pkg_fmt, &pkg_url, repo, subcrate) {
						match candidate {
							Ok(candidate) => candidates.push(candidate),
							Err(err) if explicit => return Err(invalid_pkg_url(err)),
							Err(err) => warn!(
								"Failed to render default pkg-url for {}@{} on {}: {err}",
								self.data.name, self.data.version, self.target_data.target
							),
						}
					}
				}
			}
			let probe = Probe::new(self.clone(), candidates, repo, subcrate);
			if let Some(resolved) = probe.resolve().await? {
				debug!(?resolved, "Winning URL found!");
				self.resolution
					.set(resolved)
					.expect("find() should be only called once");
				Ok(true)
			} else {
				Ok(false)
			}
		})
	}

	async fn download(&self, archive: &mut std::fs::File) -> Result<(), FetchError> {
		let resolved = self
			.resolution
			.get()
			.expect("find() should be called once before download()");
		trace!(?resolved, "preparing to fetch");

		let verifier = match (self.signature_policy, &self.target_data.meta.signing) {
			(SignaturePolicy::Ignore, _) | (SignaturePolicy::IfPresent, None) => SignatureVerifier::Noop,
			(SignaturePolicy::Require, None) => {
				return Err(FetchError::MissingSignature);
			}
			(_, Some(config)) => {
				if !matches!(config.algorithm, SigningAlgorithm::Minisign) {
					return Err(FetchError::UnsupportedSigningAlgorithm(config.algorithm));
				}
				let template = match config.file.as_deref() {
					Some(file) => Template::parse(file)?,
					None => leon_macros::template!("{ url }.sig"),
				};
				trace!(?template, "parsed signature file template");

				let sign_url = {
					let mut ctx = Context::from_data_with_repo(
						&self.data,
						&self.target_data.target,
						&self.target_data.target_related_info,
						resolved.archive_suffix.as_deref(),
						resolved.repo.as_deref(),
						resolved.subcrate.as_deref(),
					);
					ctx.target_arch = resolved.target_arch;
					ctx.with_url(&resolved.url).render_url_with(&template)?
				};

				debug!(?sign_url, "Downloading signature");
				let signature = download_bytes(&self.client, sign_url, SMALL_FILE).await?;
				trace!(?signature, "got signature contents");

				SignatureVerifier::new(config, &signature)?
			}
		};

		debug!(url=%resolved.url, fmt=?resolved.pkg_fmt, "Downloading package");
		use sha2::Digest;
		let mut data_verifier = crate::fetchers::signing::DigestVerifier {
			inner: verifier.data_verifier()?,
			digest: sha2::Sha256::new(),
		};
		let response = resolved
			.response
			.lock()
			.unwrap()
			.take()
			.expect("download is called once");
		download_to(
			response,
			&resolved.url,
			archive,
			&mut data_verifier,
			crate::archive::Limits::RELEASE.archive,
		)
		.await?;
		trace!("validating signature (if any)");
		if data_verifier.validate() {
			if let Some(info) = verifier.info() {
				info!("Verified signature for package '{}': {info}", self.data.name);
			}
			self.receipt
				.set(crate::fetchers::Receipt {
					source: self.source().expect("download follows discovery"),
					sha256: data_verifier.digest.finalize().into(),
				})
				.expect("download is called once");
			Ok(())
		} else {
			Err(FetchError::InvalidSignature)
		}
	}

	fn receipt(&self) -> Option<&crate::fetchers::Receipt> {
		self.receipt.get()
	}

	fn source(&self) -> Option<crate::fetchers::Source> {
		let resolved = self.resolution.get()?;
		Some(crate::fetchers::Source {
			declared: self.data.repo.clone(),
			repository: resolved.repo.clone(),
			// `{ repo }` expands to the redirect-resolved repository, so it names nothing itself.
			explicit: self
				.target_data
				.meta
				.pkg_url
				.as_deref()
				.is_some_and(|url| Template::parse(url).is_ok_and(|template| !template.has_key("repo"))),
			url: resolved.url.clone(),
		})
	}

	fn pkg_fmt(&self) -> PkgFmt {
		self.resolution.get().unwrap().pkg_fmt
	}

	fn target_meta(&self) -> PkgMeta {
		let mut meta = self.target_data.meta.clone();
		meta.pkg_fmt = Some(self.pkg_fmt());
		meta
	}

	fn resolved_target_arch(&self) -> Option<&str> {
		self.resolution.get()?.target_arch
	}

	fn source_name(&self) -> CompactString {
		self.resolution
			.get()
			.map(|resolved| {
				if let Some(domain) = resolved.url.domain() {
					domain.to_compact_string()
				} else if let Some(host) = resolved.url.host_str() {
					host.to_compact_string()
				} else {
					resolved.url.to_compact_string()
				}
			})
			.unwrap_or_else(|| "invalid url".into())
	}

	fn fetcher_name(&self) -> &'static str {
		FETCHER_GH_CRATE_META
	}

	fn strategy(&self) -> Strategy {
		Strategy::CrateMetaData
	}

	fn is_third_party(&self) -> bool {
		false
	}

	fn target(&self) -> &str {
		&self.target_data.target
	}

	fn target_data(&self) -> &Arc<TargetDataErased> {
		&self.target_data
	}
}

/// Template for constructing download paths
#[derive(Clone)]
struct Context<'c> {
	name: &'c str,
	repo: Option<&'c str>,
	target: &'c str,
	version: &'c str,

	/// Archive format e.g. tar.gz, zip
	archive_format: Option<&'c str>,

	archive_suffix: Option<&'c str>,

	/// Filename extension on the binary, i.e. .exe on Windows, nothing otherwise
	binary_ext: &'c str,

	/// Workspace of the crate inside the repository.
	subcrate: Option<&'c str>,

	/// Url of the file being downloaded (only for signing.file)
	url: Option<&'c Url>,

	/// Supply a dummy `bin` only while validating package URLs.
	validate_pkg_url: bool,

	/// Replaces `target-arch` from `target_related_info`.
	target_arch: Option<&'c str>,

	target_related_info: &'c dyn leon::Values,
}

impl fmt::Debug for Context<'_> {
	fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
		f.debug_struct("Context")
			.field("name", &self.name)
			.field("repo", &self.repo)
			.field("target", &self.target)
			.field("version", &self.version)
			.field("archive_format", &self.archive_format)
			.field("binary_ext", &self.binary_ext)
			.field("subcrate", &self.subcrate)
			.field("url", &self.url)
			.finish_non_exhaustive()
	}
}

impl leon::Values for Context<'_> {
	fn get_value<'s>(&'s self, key: &str) -> Option<Cow<'s, str>> {
		match key {
			"name" => Some(Cow::Borrowed(self.name)),
			"repo" => self.repo.map(Cow::Borrowed),
			"target" => Some(Cow::Borrowed(self.target)),
			"version" => Some(Cow::Borrowed(self.version)),

			"archive-format" => self.archive_format.map(Cow::Borrowed),

			// Soft-deprecated alias for archive-format
			"format" => self.archive_format.map(Cow::Borrowed),

			"archive-suffix" => self.archive_suffix.map(Cow::Borrowed),

			"binary-ext" => Some(Cow::Borrowed(self.binary_ext)),

			"subcrate" => self.subcrate.map(Cow::Borrowed),

			"url" => self.url.map(|url| Cow::Borrowed(url.as_str())),

			"bin" if self.validate_pkg_url => Some(Cow::Borrowed("binary")),

			"target-arch" if self.target_arch.is_some() => self.target_arch.map(Cow::Borrowed),

			key => self.target_related_info.get_value(key),
		}
	}
}

impl<'c> Context<'c> {
	fn from_data_with_repo(
		data: &'c Data,
		target: &'c str,
		target_related_info: &'c dyn leon::Values,
		archive_suffix: Option<&'c str>,
		repo: Option<&'c str>,
		subcrate: Option<&'c str>,
	) -> Self {
		let archive_format = archive_suffix.map(|archive_suffix| {
			if archive_suffix.is_empty() {
				// Empty archive_suffix means PkgFmt::Bin
				"bin"
			} else {
				debug_assert!(archive_suffix.starts_with('.'), "{archive_suffix}");

				&archive_suffix[1..]
			}
		});

		Self {
			name: &data.name,
			repo,
			target,

			version: &data.version,
			archive_format,
			archive_suffix,
			binary_ext: if target.contains("windows") { ".exe" } else { "" },
			subcrate,
			url: None,
			validate_pkg_url: false,
			target_arch: None,

			target_related_info,
		}
	}

	fn with_url(&mut self, url: &'c Url) -> &mut Self {
		self.url = Some(url);
		self
	}

	fn render_pkg_url(mut self, template: &Template<'_>) -> Result<Url, FetchError> {
		self.validate_pkg_url = true;
		self.render_url_with(template)
	}

	fn render_url_with(&self, template: &Template<'_>) -> Result<Url, FetchError> {
		debug!(?template, context=?self, "render url template");
		Ok(Url::parse(&template.render(self)?)?)
	}
}
