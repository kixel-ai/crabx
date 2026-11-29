#![cfg_attr(docsrs, feature(doc_cfg))]

use std::{borrow::Cow, sync::Arc};

use binstalk_downloader::{download::DownloadError, remote::Error as RemoteError};
use binstalk_git_repo_api::gh_api_client::GhApiError;
use binstalk_types::cargo_toml_binstall::{SigningAlgorithm, Strategy};
use thiserror::Error as ThisError;
use tokio::{sync::OnceCell, task::JoinError};
pub use url::ParseError as UrlParseError;

mod gh_crate_meta;
pub use gh_crate_meta::*;

mod quickinstall;
pub use quickinstall::*;

mod common;
use common::*;

mod signing;
use signing::*;

mod futures_resolver;

mod fetch_context;
pub use fetch_context::FetchContext;

use gh_crate_meta::hosting::RepositoryHost;

#[derive(Debug, ThisError)]
#[error(
	"Invalid pkg-url {pkg_url} for {crate_name}@{version} on {target}: {reason}; use --build to compile explicitly"
)]
pub struct InvalidPkgFmtError {
	pub crate_name: CompactString,
	pub version: CompactString,
	pub target: CompactString,
	pub pkg_url: Box<str>,
	pub reason: &'static &'static str,
}

#[derive(Debug, ThisError, miette::Diagnostic)]
#[non_exhaustive]
pub enum FetchError {
	#[error(transparent)]
	Download(#[from] DownloadError),

	#[error("Failed to parse template: {0}")]
	#[diagnostic(transparent)]
	TemplateParse(#[from] leon::ParseError),

	#[error("Failed to render template: {0}")]
	#[diagnostic(transparent)]
	TemplateRender(#[from] leon::RenderError),

	#[error("invalid pkg-url; use --build to compile explicitly")]
	InvalidPkgUrl(#[source] Box<FetchError>),

	#[error("GitHub API request failed: {0}")]
	GhApi(#[from] GhApiError),

	#[error("{}", crate::network::REJECTED_TOKEN)]
	RejectedToken,

	#[error(transparent)]
	InvalidPkgFmt(Box<InvalidPkgFmtError>),

	#[error("Failed to parse url: {0}")]
	UrlParse(#[from] UrlParseError),

	#[error("Signing algorithm not supported: {0:?}")]
	UnsupportedSigningAlgorithm(SigningAlgorithm),

	#[error("No signature present")]
	MissingSignature,

	#[error("Failed to verify signature")]
	InvalidSignature,

	#[error("Failed to wait for task: {0}")]
	TaskJoinError(#[from] JoinError),

	#[error("{0} is larger than {1} bytes")]
	TooLarge(Box<Url>, u64),
}

impl From<RemoteError> for FetchError {
	fn from(e: RemoteError) -> Self {
		DownloadError::from(e).into()
	}
}

impl From<InvalidPkgFmtError> for FetchError {
	fn from(e: InvalidPkgFmtError) -> Self {
		Self::InvalidPkgFmt(Box::new(e))
	}
}

#[async_trait::async_trait]
pub trait Fetcher: Send + Sync {
	/// Create a new fetcher from some data
	#[allow(clippy::new_ret_no_self)]
	fn new(
		client: Client,
		gh_api_client: GhApiClient,
		data: Arc<Data>,
		target_data: Arc<TargetDataErased>,
		signature_policy: SignaturePolicy,
	) -> Arc<dyn Fetcher>
	where
		Self: Sized;

	/// Download the found package into `archive`, checking any signature against every byte
	/// before anything reads it.
	async fn download(&self, archive: &mut std::fs::File) -> Result<(), FetchError>;

	/// Find the package, if it is available for download
	///
	/// This may look for multiple remote targets, but must write (using some form of interior
	/// mutability) the best one to the implementing struct in some way so [`Fetcher::download`]
	/// needs only its URL and signature settings, with no further discovery.
	///
	/// Must return `true` if a package is available, `false` if none is, and reserve errors to
	/// fatal conditions only.
	fn find(self: Arc<Self>) -> JoinHandle<Result<bool, FetchError>>;

	/// Report to upstream that cargo-binstall tries to use this fetcher.
	/// Currently it is only overridden by [`quickinstall::QuickInstall`].
	fn report_to_upstream(self: Arc<Self>) {}

	/// Return the archive digest and provenance after a successful download.
	fn receipt(&self) -> Option<&Receipt> {
		None
	}

	/// Where the archive comes from, once [`Fetcher::find`] has found it.
	fn source(&self) -> Option<Source> {
		None
	}

	/// Return the package format
	fn pkg_fmt(&self) -> PkgFmt;

	/// Return finalized target meta.
	fn target_meta(&self) -> PkgMeta;

	/// A short human-readable name or descriptor for the package source
	fn source_name(&self) -> CompactString;

	/// A short human-readable name, must contains only characters
	/// and numbers and it also must be unique.
	fn fetcher_name(&self) -> &'static str;

	/// The strategy used by this fetcher
	fn strategy(&self) -> Strategy;

	/// Should return true if the remote is from a third-party source
	fn is_third_party(&self) -> bool;

	/// Return the target for this fetcher
	fn target(&self) -> &str;

	fn target_data(&self) -> &Arc<TargetDataErased>;

	/// The name `{ target-arch }` was rendered as in the found package's
	/// URL, if [`Fetcher::find`] picked an alias rather than the name from
	/// [`TargetData::target_related_info`].
	///
	/// Templates rendered for the found package, such as `bin-dir`, should
	/// use it too, see [`TargetArchOverride`].
	fn resolved_target_arch(&self) -> Option<&str> {
		None
	}
}

/// [`leon::Values`] that gives `target-arch` from
/// [`Fetcher::resolved_target_arch`] when it is set, and everything else
/// from `values`.
pub struct TargetArchOverride<'a> {
	pub values: &'a dyn leon::Values,
	pub target_arch: Option<&'a str>,
}

impl leon::Values for TargetArchOverride<'_> {
	fn get_value<'s>(&'s self, key: &str) -> Option<Cow<'s, str>> {
		match (key, self.target_arch) {
			("target-arch", Some(target_arch)) => Some(Cow::Borrowed(target_arch)),
			_ => self.values.get_value(key),
		}
	}
}

#[derive(Clone, Debug)]
struct RepoInfo {
	repo: Url,
	repository_host: RepositoryHost,
	subcrate: Option<CompactString>,
}

/// What to do about package signatures
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum SignaturePolicy {
	/// Don't process any signing information at all
	Ignore,

	/// Verify and fail if a signature is found, but pass a signature-less package
	IfPresent,

	/// Require signatures to be present (and valid)
	Require,
}

/// Data required to fetch a package
#[derive(Clone, Debug)]
pub struct Data {
	name: CompactString,
	version: CompactString,
	repo: Option<String>,
	repo_info: OnceCell<Option<RepoInfo>>,
	context: Arc<FetchContext>,
}

impl Data {
	pub fn new(name: CompactString, version: CompactString, repo: Option<String>, context: Arc<FetchContext>) -> Self {
		Self {
			name,
			version,
			repo,
			repo_info: OnceCell::new(),
			context,
		}
	}

	#[instrument(skip(client))]
	async fn get_repo_info(&self, client: &Client) -> Result<Option<&RepoInfo>, FetchError> {
		self.repo_info
			.get_or_try_init(|| async {
				let Some(repo) = self.repo.as_deref() else {
					return Ok(None);
				};
				let (repo, subcrate) = RepoInfo::split_subcrate(repo);
				let cell = self.context.repo_info(&repo);
				let info = cell.get_or_try_init(|| RepoInfo::get(&repo, client)).await?;
				Ok(Some(RepoInfo {
					subcrate: subcrate.or_else(|| info.subcrate.clone()),
					..info.clone()
				}))
			})
			.await
			.map(Option::as_ref)
	}
}

impl RepoInfo {
	/// Resolve a repository with the public web client.
	async fn get(repo: &str, client: &Client) -> Result<Self, FetchError> {
		let mut repo = Url::parse(repo)?;
		if repo.domain() == Some("github.com")
			&& let Some(name) = repo
				.path_segments()
				.and_then(|mut segments| segments.next_back())
				.and_then(|name| name.strip_suffix(".git"))
				.map(CompactString::from)
			&& let Ok(mut path) = repo.path_segments_mut()
		{
			path.pop().push(&name);
		}
		let get_after_404 = repo.domain() != Some("github.com");
		let mut repo = client
			.get_redirected_final_url(repo.clone(), get_after_404)
			.await
			.unwrap_or(repo);
		let repository_host = RepositoryHost::guess_git_hosting_services(&repo);
		let subcrate = Self::detect_subcrate(&mut repo, repository_host);
		if let Some(repo) = repo.as_str().strip_suffix(".git").and_then(|s| Url::parse(s).ok())
			&& let Ok(repo) = client.get_redirected_final_url(repo, get_after_404).await
		{
			return Ok(Self {
				subcrate,
				repository_host: RepositoryHost::guess_git_hosting_services(&repo),
				repo,
			});
		}
		Ok(Self {
			repo,
			repository_host,
			subcrate,
		})
	}

	/// Split a known subcrate before caching its repository.
	fn split_subcrate(repo: &str) -> (Cow<'_, str>, Option<CompactString>) {
		if let Ok(mut url) = Url::parse(repo) {
			let host = RepositoryHost::guess_git_hosting_services(&url);
			if let Some(subcrate) = Self::detect_subcrate(&mut url, host) {
				return (Cow::Owned(url.into()), Some(subcrate));
			}
		}
		(Cow::Borrowed(repo), None)
	}

	/// If `repo` contains a subcrate, then extracts and returns it.
	/// It will also remove that subcrate path from `repo` to match
	/// `scheme:/{repo_owner}/{repo_name}`
	fn detect_subcrate(repo: &mut Url, repository_host: RepositoryHost) -> Option<CompactString> {
		match repository_host {
			RepositoryHost::GitHub => Self::detect_subcrate_common(repo, &["tree"]),
			RepositoryHost::GitLab => Self::detect_subcrate_common(repo, &["-", "blob"]),
			RepositoryHost::Codeberg => Self::detect_subcrate_common(repo, &["src", "branch"]),
			_ => None,
		}
	}

	fn detect_subcrate_common(repo: &mut Url, seps: &[&str]) -> Option<CompactString> {
		let mut path_segments = repo.path_segments()?;

		let _repo_owner = path_segments.next()?;
		let _repo_name = path_segments.next()?;

		// Skip separators
		for sep in seps.iter().copied() {
			if path_segments.next()? != sep {
				return None;
			}
		}

		// Skip branch name
		let _branch_name = path_segments.next()?;

		let (subcrate, is_crate_present) = match path_segments.next()? {
			// subcrate url is of path /crates/$subcrate_name, e.g. wasm-bindgen-cli
			"crates" => (path_segments.next()?, true),
			// subcrate url is of path $subcrate_name, e.g. cargo-audit
			subcrate => (subcrate, false),
		};

		if path_segments.next().is_some() {
			// A subcrate url should not contain anything more.
			None
		} else {
			let subcrate = subcrate.into();

			// Pop subcrate path to match regular repo style:
			//
			// scheme:/{addr}/{repo_owner}/{repo_name}
			//
			// path_segments() succeeds, so path_segments_mut()
			// must also succeeds.
			let mut paths = repo.path_segments_mut().unwrap();

			paths.pop(); // pop subcrate
			if is_crate_present {
				paths.pop(); // pop crate
			}
			paths.pop(); // pop branch name
			seps.iter().for_each(|_| {
				paths.pop();
			}); // pop separators

			Some(subcrate)
		}
	}
}

/// Target specific data required to fetch a package
#[derive(Clone, Debug)]
pub struct TargetData<T: leon::Values + ?Sized> {
	pub target: String,
	pub meta: PkgMeta,
	/// More target related info, it's recommend to provide the following keys:
	///  - target_family,
	///  - target_arch
	///  - target_libc
	///  - target_vendor
	pub target_related_info: T,
}

pub type TargetDataErased = TargetData<dyn leon::Values + Send + Sync + 'static>;

/// Where the archive comes from, known once discovery has found it.
#[derive(Clone, Debug)]
pub struct Source {
	/// The repository crates.io lists for the crate.
	pub declared: Option<String>,
	/// `declared` after redirects, as binstalk derives default archive URLs from it.
	pub repository: Option<String>,
	/// Whether the crate's own `pkg-url` chose the archive URL without taking the repository from `{ repo }`.
	pub explicit: bool,
	/// The resolved archive URL before redirects.
	pub url: url::Url,
}

/// The archive bytes that supplied the extracted files.
#[derive(Clone, Debug)]
pub struct Receipt {
	pub source: Source,
	/// SHA-256 of every downloaded archive byte.
	pub sha256: [u8; 32],
}
