use crate::fetchers::Receipt;
use crate::{network, origin};
use anyhow::{Context, Result, bail, ensure};
use semver::Version;
use serde::Deserialize;
use sigstore_verify::{
	VerificationPolicy, Verifier,
	trust_root::{TrustedRoot, TufConfig},
	types::{Bundle, Sha256Hash, SignatureContent},
};
use std::{fs::File, io::BufReader, path::Path, time::Duration};

#[derive(Deserialize)]
struct Page {
	#[serde(deserialize_with = "one_attestation")]
	attestations: Option<Attestation>,
}

#[derive(Deserialize)]
struct Attestation {
	bundle: Option<Bundle>,
	bundle_url: Option<reqwest::Url>,
}

fn one_attestation<'de, D: serde::Deserializer<'de>>(
	deserializer: D,
) -> std::result::Result<Option<Attestation>, D::Error> {
	struct One;
	impl<'de> serde::de::Visitor<'de> for One {
		type Value = Option<Attestation>;
		fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
			f.write_str("a page containing at most one attestation")
		}
		fn visit_seq<A: serde::de::SeqAccess<'de>>(self, mut seq: A) -> std::result::Result<Self::Value, A::Error> {
			let first = seq.next_element()?;
			if seq.next_element::<serde::de::IgnoredAny>()?.is_some() {
				return Err(serde::de::Error::custom("GitHub ignored the attestation page size"));
			}
			Ok(first)
		}
	}
	deserializer.deserialize_seq(One)
}

/// The crate and release `receipt`'s archive must be attested as, and the GitHub repository
/// `origin` found that attests it, if any.
pub struct Subject<'a> {
	pub name: &'a str,
	pub version: &'a Version,
	pub repo: Option<String>,
	/// The release asset URL that names the attested tag.
	pub asset: reqwest::Url,
}

/// The most attestation pages crabx reads for one archive, one attestation each.
const PAGES: usize = 32;
/// The most bytes of one attestation page or external bundle, which run to tens of kilobytes.
const BUNDLE_BYTES: u64 = 4 << 20;
/// How long verifying one archive's attestations may take, Sigstore's trust roots included.
const DEADLINE: Duration = Duration::from_secs(120);

/// Check every attestation GitHub publishes for `receipt`'s archive, returning how it was verified.
pub async fn verify(receipt: &Receipt, subject: Subject<'_>, stage: &Path) -> Result<String> {
	within_deadline(attestations(receipt, subject, stage)).await
}

async fn within_deadline(verification: impl Future<Output = Result<String>>) -> Result<String> {
	tokio::time::timeout(DEADLINE, verification)
		.await
		.with_context(|| format!("verifying GitHub attestations took longer than {DEADLINE:?}"))?
}

async fn attestations(receipt: &Receipt, subject: Subject<'_>, stage: &Path) -> Result<String> {
	let Subject {
		name,
		version,
		repo,
		asset,
	} = subject;
	let Some(repo) = repo else {
		return Ok("author release (repository does not support GitHub attestations)".into());
	};
	let digest = Sha256Hash::new(receipt.sha256).to_hex();
	let api = network::github_api_client_builder().build()?;
	let bundles = network::client()?;
	// Request one bundle per page. An attestation for a different digest is never queried.
	let endpoint = format!("https://api.github.com/repos/{repo}/attestations/sha256:{digest}");
	let mut cursor = Cursor {
		url: reqwest::Url::parse(&format!("{endpoint}?per_page=1"))?,
		page: 1,
	};
	let token = network::github_token()?;
	let mut verified = 0;
	let mut roots: [Option<TrustedRoot>; 2] = [None, None];
	loop {
		let Some(response) = query(&api, &cursor, token.as_deref()).await? else {
			return Ok("author release (no published attestation)".into());
		};
		let next = response.headers().get("link").map(|v| v.to_str()).transpose()?;
		let next = next_page(next, &cursor)?;
		let file = network::spool(response, stage, BUNDLE_BYTES).await?;
		let Some(attestation) = read_page(BufReader::new(File::open(file.path())?), next.as_ref())? else {
			break;
		};
		let bundle = match attestation.bundle {
			Some(bundle) => bundle,
			None => {
				let url = attestation
					.bundle_url
					.context("attestation has neither bundle nor bundle_url")?;
				ensure!(
					url.scheme() == "https" && url.username().is_empty() && url.password().is_none(),
					"invalid attestation bundle URL"
				);
				// External bundle storage receives no GitHub credential.
				let response = network::send(bundles.get(url), &[]).await?.error_for_status()?;
				let file = network::spool(response, stage, BUNDLE_BYTES).await?;
				external_bundle(file.path())?
			}
		};
		// GitHub's timestamp-only trust domain has its own CA and TSA. A
		// public-good bundle cannot lose its log and verify under that CA.
		let github = bundle.verification_material.tlog_entries.is_empty();
		let root = match &mut roots[usize::from(github)] {
			Some(root) => root,
			slot => slot.insert(if github {
				TrustedRoot::from_tuf(TufConfig::github()).await?
			} else {
				TrustedRoot::production().await?
			}),
		};
		let verifier = Verifier::new(root)?;
		verify_bundle(
			&verifier,
			&bundle,
			Artifact {
				digest: &digest,
				repo: &repo,
				name,
				version,
				asset: &asset,
			},
		)?;
		verified += 1;
		let Some(next) = next else { break };
		cursor = next;
	}
	if verified > 0 {
		Ok(format!("GitHub attestations ({verified}) sha256:{digest}"))
	} else {
		Ok("author release (no published attestation)".into())
	}
}

/// Only a final page may end the walk without an attestation.
fn read_page(reader: impl std::io::Read, next: Option<&Cursor>) -> Result<Option<Attestation>> {
	let page: Page = serde_json::from_reader(reader)?;
	ensure!(
		page.attestations.is_some() || next.is_none(),
		"empty attestation page has a next page"
	);
	Ok(page.attestations)
}

/// The attestation page at `cursor`, or none when GitHub has no attestation for the digest.
async fn query(api: &reqwest::Client, cursor: &Cursor, token: Option<&str>) -> Result<Option<reqwest::Response>> {
	use reqwest::StatusCode;
	let mut request = api
		.get(cursor.url.clone())
		.header("Accept", "application/vnd.github+json");
	if let Some(token) = token {
		request = request.bearer_auth(token);
	}
	// Both answers are final, so neither waits out a rate limit they carry to be asked again.
	let definitive: &[_] = match cursor.page {
		1 => &[StatusCode::NOT_FOUND, StatusCode::UNAUTHORIZED],
		_ => &[StatusCode::UNAUTHORIZED],
	};
	let response = network::send(request, definitive)
		.await
		.context("query GitHub attestations")?;
	// GitHub returns 404 when there are no attestations for this digest.
	if response.status() == StatusCode::NOT_FOUND && cursor.page == 1 {
		return Ok(None);
	}
	ensure!(
		response.status() != StatusCode::UNAUTHORIZED || token.is_none(),
		network::REJECTED_TOKEN
	);
	Ok(Some(response.error_for_status().context("query GitHub attestations")?))
}

// Bound allocation before decompressing, rather than trusting the advertised output length.
fn external_bundle(path: &Path) -> Result<Bundle> {
	let compressed = std::fs::read(path)?;
	let length = snap::raw::decompress_len(&compressed)?;
	ensure!(
		length as u64 <= BUNDLE_BYTES,
		"attestation bundle expands past {BUNDLE_BYTES} bytes"
	);
	let json = snap::raw::Decoder::new().decompress_vec(&compressed)?;
	Ok(serde_json::from_slice(&json)?)
}

/// An attestation page's URL, and how many pages it is from the first.
#[derive(Debug)]
struct Cursor {
	url: reqwest::Url,
	page: usize,
}

// Every page carries the token, so the next one must stay on GitHub's API. A page for
// another digest or repository fails the signature and identity checks.
fn next_page(link: Option<&str>, current: &Cursor) -> Result<Option<Cursor>> {
	let mut next = None;
	for part in link.into_iter().flat_map(|link| link.split(',')) {
		let mut fields = part.split(';');
		let target = fields.next().context("missing pagination URL")?.trim();
		if !fields.any(|field| field.trim() == "rel=\"next\"") {
			continue;
		}
		let target = target
			.strip_prefix('<')
			.and_then(|s| s.strip_suffix('>'))
			.context("invalid pagination URL")?;
		let url = reqwest::Url::parse(target)?;
		ensure!(
			url.scheme() == "https"
				&& url.host_str() == Some("api.github.com")
				&& url.port().is_none()
				&& url.username().is_empty()
				&& url.password().is_none()
				&& url.fragment().is_none(),
			"invalid attestation pagination origin"
		);
		ensure!(
			url.query_pairs()
				.filter(|(key, _)| key == "per_page")
				.map(|(_, value)| value)
				.collect::<Vec<_>>()
				== ["1"],
			"pagination changed the attestation page size"
		);
		ensure!(
			current.page < PAGES,
			"GitHub lists more than {PAGES} attestations for one archive"
		);
		next = Some(Cursor {
			url,
			page: current.page + 1,
		});
	}
	Ok(next)
}

#[derive(Clone, Copy)]
struct Artifact<'a> {
	digest: &'a str,
	repo: &'a str,
	/// The crate the archive must have been built from.
	name: &'a str,
	version: &'a Version,
	asset: &'a reqwest::Url,
}

fn verify_bundle(verifier: &Verifier, bundle: &Bundle, artifact: Artifact<'_>) -> Result<()> {
	let github = bundle.verification_material.tlog_entries.is_empty();
	let release = release(bundle)?;
	let mut policy = if release.is_some() {
		ensure!(github, "GitHub release attestation uses the wrong trust domain");
		VerificationPolicy::any_identity().require_identity("https://dotcom.releases.github.com")
	} else {
		VerificationPolicy::any_identity().require_issuer("https://token.actions.githubusercontent.com")
	};
	if github {
		// This CA issues timestamp-only bundles without public CT or Rekor.
		// The verifier still requires a verified RFC 3161 time, CA chain,
		// signature and artifact digest. Never apply this policy to the
		// public-good root in the download path.
		policy = policy.skip_tlog_unsafe().skip_sct();
	}
	let result = verifier
		.verify(Sha256Hash::from_hex(artifact.digest)?, bundle, &policy)
		.context("invalid published attestation")?;
	ensure!(
		result.certificate_verified()
			&& !result.verified_timestamps().is_empty()
			&& (github || (result.sct_verified() && result.tlog_verified())),
		"attestation verification is incomplete"
	);
	if let Some(release) = release {
		ensure!(
			release.repository.eq_ignore_ascii_case(artifact.repo),
			"release attestation names another repository"
		);
		return artifact.tag(&release.tag);
	}
	let cert = result.certificate().context("attestation has no certificate")?;
	if artifact.authorize(&cert.ci_claims)? == Signer::Pipeline {
		let statement = payload(bundle)?.context("pipeline attestation is not an in-toto statement")?;
		artifact.check_build(statement)?;
	}
	Ok(())
}

#[derive(Deserialize)]
struct Release {
	repository: String,
	tag: String,
}

/// The in-toto statement a DSSE bundle signs, if it is one.
fn payload(bundle: &Bundle) -> Result<Option<&[u8]>> {
	let SignatureContent::DsseEnvelope(envelope) = &bundle.content else {
		return Ok(None);
	};
	ensure!(
		envelope.payload_type == "application/vnd.in-toto+json",
		"unsupported attestation payload type"
	);
	Ok(Some(envelope.payload.as_bytes()))
}

fn release(bundle: &Bundle) -> Result<Option<Release>> {
	let Some(payload) = payload(bundle)? else {
		return Ok(None);
	};
	#[derive(Deserialize)]
	struct Header {
		#[serde(rename = "predicateType")]
		kind: String,
	}
	let header: Header = serde_json::from_slice(payload)?;
	if header.kind != "https://in-toto.io/attestation/release/v0.2" {
		return Ok(None);
	}
	#[derive(Deserialize)]
	struct Statement {
		predicate: Release,
	}
	let statement: Statement = serde_json::from_slice(payload)?;
	Ok(Some(statement.predicate))
}

/// The reusable workflow whose builds crabx trusts for any repository that calls it.
const PIPELINE_SIGNER: &str = "https://github.com/kixel-ai/crabx/.github/workflows/crabx.yml@";

/// Who signed an attestation: the crate's own workflow, or crabx's pipeline.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Signer {
	Author,
	Pipeline,
}

impl Artifact<'_> {
	fn authorize(&self, claims: &sigstore_verify::crypto::FulcioCiClaims) -> Result<Signer> {
		let expected = format!("https://github.com/{}", self.repo);
		ensure!(
			claims
				.source_repository_uri
				.as_deref()
				.is_some_and(|uri| uri.eq_ignore_ascii_case(&expected)),
			"attestation was issued for a different repository"
		);
		let signer = claims
			.build_signer_uri
			.as_deref()
			.context("attestation lacks a workflow identity")?;
		let signer = signer.to_ascii_lowercase();
		// The pipeline's signed statement is stricter, so it wins where both match.
		let signer = if signer.starts_with(PIPELINE_SIGNER) {
			ensure!(
				claims.runner_environment.as_deref() == Some("github-hosted"),
				"pipeline attestation certificate does not name a GitHub-hosted runner"
			);
			Signer::Pipeline
		} else if signer.starts_with(&format!("{expected}/.github/workflows/")) {
			Signer::Author
		} else {
			bail!("attestation signer is neither the author's workflow nor the crabx pipeline");
		};
		let reference = claims
			.source_repository_ref
			.as_deref()
			.context("attestation lacks a source ref")?;
		if let Some(tag) = reference.strip_prefix("refs/tags/") {
			ensure!(!tag.is_empty(), "attestation has an empty source tag");
			// The pipeline can publish under a different tag for the same commit. Its signed
			// crate and version bind the archive, just as they do for a branch build.
			if signer == Signer::Author {
				self.tag(tag)?;
			}
		} else if reference.starts_with("refs/heads/") {
			// A branch names no release, and binstalk's templates may reuse one asset name across
			// versions, so only the pipeline's signed crate and version can bind a branch build.
			ensure!(
				signer == Signer::Pipeline,
				"attestation from branch {reference:?} is not signed by the crabx pipeline"
			);
		} else {
			bail!("attestation was issued from an untrusted ref {reference:?}");
		}
		Ok(signer)
	}

	/// Require the pipeline's signed SLSA statement to name this crate and version, built on a
	/// GitHub-hosted runner, since its one signature covers every archive of the run.
	fn check_build(&self, statement: &[u8]) -> Result<()> {
		#[derive(Deserialize)]
		struct Statement {
			#[serde(rename = "predicateType")]
			kind: String,
			predicate: Predicate,
		}
		#[derive(Deserialize)]
		struct Predicate {
			#[serde(rename = "buildDefinition")]
			build: Build,
		}
		#[derive(Deserialize)]
		struct Build {
			#[serde(rename = "externalParameters")]
			external: External,
			#[serde(rename = "internalParameters")]
			internal: Internal,
		}
		#[derive(Deserialize)]
		struct External {
			#[serde(rename = "crate")]
			name: String,
			version: String,
		}
		#[derive(Deserialize)]
		struct Internal {
			github: Github,
		}
		#[derive(Deserialize)]
		struct Github {
			runner_environment: String,
		}
		let statement: Statement = serde_json::from_slice(statement).context("malformed pipeline attestation")?;
		ensure!(
			statement.kind == "https://slsa.dev/provenance/v1",
			"pipeline attestation is not SLSA provenance"
		);
		let Build { external, internal } = statement.predicate.build;
		ensure!(
			external.name.eq_ignore_ascii_case(self.name),
			"pipeline attestation is for crate {:?}, not {:?}",
			external.name,
			self.name
		);
		ensure!(
			Version::parse(&external.version).is_ok_and(|version| &version == self.version),
			"pipeline attestation is for version {:?}, not {}",
			external.version,
			self.version
		);
		ensure!(
			internal.github.runner_environment == "github-hosted",
			"pipeline attestation was built on a {:?} runner, not a GitHub-hosted one",
			internal.github.runner_environment
		);
		Ok(())
	}

	fn tag(&self, tag: &str) -> Result<()> {
		let matches = match origin::release(self.asset)? {
			Some((_, expected)) => tag == expected,
			None => tag == self.version.to_string() || tag == format!("v{}", self.version),
		};
		ensure!(matches, "attestation is for another release tag");
		Ok(())
	}
}

#[cfg(test)]
mod differential;

#[cfg(test)]
mod verification;

#[cfg(test)]
mod tests {
	use super::*;

	#[test]
	fn external_bundles_decode_raw_snappy_and_reject_corruption() {
		let temp = tempfile::NamedTempFile::new().unwrap();
		let json = include_bytes!("../tests/data/github-attestation.json");
		let compressed = snap::raw::Encoder::new().compress_vec(json).unwrap();
		std::fs::write(temp.path(), compressed).unwrap();
		external_bundle(temp.path()).unwrap();
		std::fs::write(temp.path(), b"invalid snappy").unwrap();
		assert!(external_bundle(temp.path()).is_err());
		let large = vec![b' '; BUNDLE_BYTES as usize + 1];
		let compressed = snap::raw::Encoder::new().compress_vec(&large).unwrap();
		std::fs::write(temp.path(), compressed).unwrap();
		let error = external_bundle(temp.path()).unwrap_err().to_string();
		assert!(error.contains("expands past"), "{error}");
	}

	#[test]
	fn attestation_queries_retry_transient_errors_and_fail_closed() {
		use std::sync::atomic::Ordering;
		let api = network::github_api_client_builder()
			.https_only(false)
			.no_proxy()
			.build()
			.unwrap();
		let query = async |heads, page, token| {
			let (url, count) = network::tests::script(heads).await;
			let cursor = Cursor {
				url: reqwest::Url::parse(&url).unwrap(),
				page,
			};
			let result = query(&api, &cursor, token).await;
			(
				result.map(|page| page.map(|response| response.status().as_u16())),
				count.load(Ordering::SeqCst),
			)
		};
		network::runtime().unwrap().block_on(async {
			let (page, count) = query(vec!["502 Bad Gateway", "200 OK"], 1, None).await;
			assert_eq!((page.unwrap(), count), (Some(200), 2));
			// Still failing after its retries, the query is an error, never "no attestation".
			let (page, count) = query(vec!["502 Bad Gateway"; 3], 1, None).await;
			let error = format!("{:#}", page.unwrap_err());
			assert!(error.contains("502 Bad Gateway"), "{error}");
			assert_eq!(count, 3);
			// The first page's 404 says there is none, even with a short rate limit.
			let limited = "404 Not Found\r\nx-ratelimit-remaining: 0\r\nx-ratelimit-reset: 60";
			let (page, count) = query(vec![limited], 1, None).await;
			assert_eq!((page.unwrap(), count), (None, 1));
			let (page, _) = query(vec!["404 Not Found"], 2, None).await;
			assert!(page.is_err());
			let rejected = "401 Unauthorized\r\nx-ratelimit-remaining: 0\r\nx-ratelimit-reset: 60";
			let (page, count) = query(vec![rejected], 2, Some("token")).await;
			assert_eq!(page.unwrap_err().to_string(), network::REJECTED_TOKEN);
			assert_eq!(count, 1);
		});
	}

	#[test]
	fn an_attestation_page_holds_at_most_one_attestation() {
		let page = |json: &str| serde_json::from_str::<Page>(json);
		assert!(page(r#"{"attestations":[]}"#).unwrap().attestations.is_none());
		let bundle = include_str!("../tests/data/attestation.json");
		let one = page(&format!(r#"{{"attestations":[{{"bundle":{bundle}}}]}}"#)).unwrap();
		assert!(one.attestations.unwrap().bundle.is_some());
		let external = page(r#"{"attestations":[{"bundle":null,"bundle_url":"https://example.com/b"}]}"#).unwrap();
		assert!(external.attestations.unwrap().bundle_url.is_some());
		// A server that ignores per_page=1, or omits the list, is refused rather than truncated.
		let error = page(r#"{"attestations":[{},{}]}"#).err().unwrap();
		assert!(error.to_string().contains("ignored the attestation page size"));
		assert!(page("{}").is_err());
		assert!(page(r#"{"attestations":null}"#).is_err());
	}

	#[test]
	fn release_attestations_need_an_in_toto_payload() {
		let json = include_str!("../tests/data/github-attestation.json");
		assert!(release(&Bundle::from_json(json).unwrap()).unwrap().is_some());
		let mut changed: serde_json::Value = serde_json::from_str(json).unwrap();
		changed["dsseEnvelope"]["payloadType"] = "text/plain".into();
		let changed = Bundle::from_json(&serde_json::to_string(&changed).unwrap()).unwrap();
		assert!(release(&changed).is_err());
		// Another predicate, such as a build provenance, is no release attestation.
		assert!(
			release(&Bundle::from_json(include_str!("../tests/data/attestation.json")).unwrap())
				.unwrap()
				.is_none()
		);
	}

	#[test]
	fn github_cursor_pagination_preserves_the_cursor_and_api_boundary() {
		let mut current = Cursor {
			url: reqwest::Url::parse("https://api.github.com/repos/a/b/attestations/sha256:abc?per_page=1").unwrap(),
			page: 1,
		};
		let target = "https://api.github.com/repositories/192136193/attestations/sha256:abc?per_page=1&after=58893410";
		let link = format!("<{target}>; rel=\"next\", <https://docs.github.com/api>; rel=\"deprecation\"");
		let next = next_page(Some(&link), &current).unwrap().unwrap();
		assert_eq!((next.url.as_str(), next.page), (target, 2));
		assert!(next_page(None, &current).unwrap().is_none());
		for bad in [
			target.replace("api.github.com", "evil.example"),
			target.replace("https:", "http:"),
			target.replace("api.github.com", "user@api.github.com"),
			target.replace("per_page=1", "per_page=100"),
		] {
			assert!(
				next_page(Some(&format!("<{bad}>; rel=\"next\"")), &current).is_err(),
				"{bad}"
			);
		}
		// The last page GitHub may list ends the walk, and only one after it is refused.
		current.page = PAGES - 1;
		assert_eq!(next_page(Some(&link), &current).unwrap().unwrap().page, PAGES);
		current.page = PAGES;
		let error = next_page(Some(&link), &current).unwrap_err().to_string();
		assert!(error.contains("more than 32 attestations"), "{error}");
	}

	#[test]
	fn github_release_checks_repository_tag_and_trust_domain() {
		let root = TrustedRoot::from_embedded(sigstore_verify::trust_root::SigstoreInstance::GitHub).unwrap();
		let verifier = Verifier::new(&root).unwrap();
		let json = include_str!("../tests/data/github-attestation.json");
		let bundle = Bundle::from_json(json).unwrap();
		let version = Version::new(0, 1, 9);
		let asset =
			reqwest::Url::parse("https://github.com/jdx/communique/releases/download/v0.1.9/asset.tgz").unwrap();
		let artifact = Artifact {
			digest: "76f1fe8593bf227cca2c089e3c16dc95014a8d3e89c5dd220530469ca043c428",
			repo: "jdx/communique",
			name: "tool",
			version: &version,
			asset: &asset,
		};
		verify_bundle(&verifier, &bundle, artifact).unwrap();
		let other_tag =
			reqwest::Url::parse("https://github.com/jdx/communique/releases/download/communique-v0.1.9/asset.tgz")
				.unwrap();
		let error = verify_bundle(
			&verifier,
			&bundle,
			Artifact {
				asset: &other_tag,
				..artifact
			},
		)
		.unwrap_err();
		assert!(error.to_string().contains("another release tag"), "{error}");
		assert!(
			verify_bundle(
				&verifier,
				&bundle,
				Artifact {
					repo: "other/repo",
					..artifact
				}
			)
			.is_err()
		);
		let public = TrustedRoot::from_json(include_str!("../tests/data/trusted-root.json")).unwrap();
		assert!(verify_bundle(&Verifier::new(&public).unwrap(), &bundle, artifact).is_err());
	}

	#[test]
	fn author_refs_match_the_exact_release_tag_when_the_asset_names_one() {
		let mut claims = sigstore_verify::crypto::FulcioCiClaims::default();
		claims.source_repository_uri = Some("https://github.com/a/b".into());
		claims.build_signer_uri = Some("https://github.com/a/b/.github/workflows/release.yml@refs/tags/v1.2.3".into());
		let version = Version::new(1, 2, 3);
		let tagged = reqwest::Url::parse("https://github.com/a/b/releases/download/tool%2Dv1.2.3/asset.tgz").unwrap();
		let artifact = Artifact {
			digest: "",
			repo: "a/b",
			name: "tool",
			version: &version,
			asset: &tagged,
		};
		for tag in ["1.2.3", "v1.2.3"] {
			claims.source_repository_ref = Some(format!("refs/tags/{tag}"));
			assert!(artifact.authorize(&claims).is_err(), "{tag}");
		}
		claims.source_repository_ref = Some("refs/tags/tool-v1.2.3".into());
		assert_eq!(artifact.authorize(&claims).unwrap(), Signer::Author);
		for url in [
			"https://example.com/a/b/releases/download/tool-v1.2.3/asset.tgz",
			"https://github.com/a/b/raw/main/releases/download/tool-v1.2.3/asset.tgz",
		] {
			let asset = reqwest::Url::parse(url).unwrap();
			let artifact = Artifact {
				asset: &asset,
				..artifact
			};
			assert!(artifact.authorize(&claims).is_err(), "{url}");
		}
		// The pipeline signer matches in any case.
		claims.build_signer_uri = Some("https://github.com/Kixel-AI/Crabx/.github/workflows/crabx.yml@main".into());
		claims.runner_environment = Some("github-hosted".into());
		assert_eq!(artifact.authorize(&claims).unwrap(), Signer::Pipeline);
	}

	#[test]
	fn the_pipelines_signed_statement_names_the_crate_version_and_runner() {
		let bundle = Bundle::from_json(include_str!("../tests/data/pipeline-attestation.json")).unwrap();
		let real = payload(&bundle).unwrap().unwrap();
		let version = Version::new(0, 1, 0);
		let asset =
			reqwest::Url::parse("https://github.com/kixel-ai/crabx/releases/download/crabx-v0.1.0/a.tgz").unwrap();
		let artifact = Artifact {
			digest: "",
			repo: "kixel-ai/crabx",
			name: "crabx",
			version: &version,
			asset: &asset,
		};
		artifact.check_build(real).unwrap();
		let with = |edit: &dyn Fn(&mut serde_json::Value)| {
			let mut value: serde_json::Value = serde_json::from_slice(real).unwrap();
			edit(&mut value);
			serde_json::to_vec(&value).unwrap()
		};
		let external = |key: &'static str, to: &'static str| {
			with(&move |v| v["predicate"]["buildDefinition"]["externalParameters"][key] = to.into())
		};
		artifact.check_build(&external("crate", "CrabX")).unwrap();
		for (changed, expect) in [
			(external("crate", "other"), "for crate"),
			(external("version", "0.1.1"), "for version"),
			(external("version", "0.1.0+build"), "for version"),
			(
				with(&|v| {
					v["predicate"]["buildDefinition"]["internalParameters"]["github"]["runner_environment"] =
						"self-hosted".into()
				}),
				"not a GitHub-hosted one",
			),
			(
				with(&|v| v["predicateType"] = "https://example.com/other".into()),
				"not SLSA provenance",
			),
		] {
			let error = format!("{:#}", artifact.check_build(&changed).unwrap_err());
			assert!(error.contains(expect), "{error}");
		}
	}

	#[test]
	fn a_real_pipeline_attestation_binds_the_crate_and_version() {
		let root = TrustedRoot::from_json(include_str!("../tests/data/trusted-root.json")).unwrap();
		let verifier = Verifier::new(&root).unwrap();
		let bundle = Bundle::from_json(include_str!("../tests/data/pipeline-attestation.json")).unwrap();
		// crabx 0.1.0's Windows archive, signed from a branch by the pipeline.
		let digest = "ad37ee971cde7a8ada1a29ee78660e4adeaab0e9cd768aa1052dc9e60174d23e";
		let version = Version::new(0, 1, 0);
		let asset = reqwest::Url::parse(
			"https://github.com/kixel-ai/crabx/releases/download/crabx-v0.1.0/crabx-x86_64-pc-windows-msvc-v0.1.0.tgz",
		)
		.unwrap();
		let artifact = Artifact {
			digest,
			repo: "kixel-ai/crabx",
			name: "crabx",
			version: &version,
			asset: &asset,
		};
		verify_bundle(&verifier, &bundle, artifact).unwrap();
	}
}
