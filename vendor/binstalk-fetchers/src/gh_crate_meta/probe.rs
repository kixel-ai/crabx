//! Narrow candidates by GitHub's git refs and web asset lists before asking for the archive.

use std::{
	collections::{BTreeSet, HashSet},
	sync::{Arc, Mutex},
	time::Duration,
};

use binstalk_git_repo_api::{
	gh_api_client::{GhReleaseArtifact, ReleaseAssets, ReleaseAssetsPage},
	git_refs::{self, ReleaseTag},
};
use itertools::Itertools;
use tokio::time::{Instant, timeout_at};

use super::{GhCrateMeta, Resolved};
use crate::fetchers::{FetchError, common::*, futures_resolver::FuturesResolver};

// Give each optional metadata stage part of the discovery window so a stalled
// git or web endpoint leaves time to request the asset itself.
const METADATA_TIMEOUT: Duration = Duration::from_secs(5);

/// A rendered package URL and the values needed to find its signature and binaries.
#[derive(Debug)]
pub(super) struct Candidate {
	url: Url,
	pkg_fmt: PkgFmt,
	archive_suffix: Option<&'static str>,
	target_arch: Option<&'static str>,
	release_tag: Option<ReleaseTag>,
	gh_artifact: Option<GhReleaseArtifact>,
}

impl Candidate {
	pub(super) fn new(
		url: Url,
		pkg_fmt: PkgFmt,
		archive_suffix: Option<&'static str>,
		target_arch: Option<&'static str>,
	) -> Self {
		// Custom hosts can use the same path layout. Ask GitHub for metadata only
		// when the asset has a public GitHub URL and an ordinary repository path.
		let gh_artifact = GhReleaseArtifact::try_extract_from_url(&url).filter(|asset| {
			url.scheme() == "https"
				&& url.port().is_none()
				&& url.username().is_empty()
				&& url.password().is_none()
				&& [&asset.release.repo.owner, &asset.release.repo.repo]
					.into_iter()
					.all(|part| {
						!part.is_empty()
							&& part
								.bytes()
								.all(|byte| byte.is_ascii_alphanumeric() || b"-_.".contains(&byte))
					})
		});
		let release_tag = gh_artifact.as_ref().and_then(|_| ReleaseTag::of_asset(&url));
		Self {
			url,
			pkg_fmt,
			archive_suffix,
			target_arch,
			release_tag,
			gh_artifact,
		}
	}
}

/// The candidates of one target, checked with as few requests as possible.
pub(super) struct Probe {
	shared: Arc<Shared>,
	candidates: Vec<Candidate>,
}

struct Shared {
	fetcher: Arc<GhCrateMeta>,
	repo: Option<String>,
	subcrate: Option<String>,
}

impl Probe {
	pub(super) fn new(
		fetcher: Arc<GhCrateMeta>,
		candidates: Vec<Candidate>,
		repo: Option<&str>,
		subcrate: Option<&str>,
	) -> Self {
		Self {
			shared: Arc::new(Shared {
				fetcher,
				repo: repo.map(str::to_owned),
				subcrate: subcrate.map(str::to_owned),
			}),
			candidates,
		}
	}

	/// Try a single candidate directly. Narrow multiple candidates by tag and
	/// then by GitHub's asset list. Check unlisted formats on hosts that
	/// have no usable listing with direct GETs.
	pub(super) async fn resolve(mut self) -> Result<Option<Resolved>, FetchError> {
		self.drop_missing_tags().await;
		if self.candidates.len() == 1 {
			return self.shared.check(self.candidates.pop().unwrap()).await;
		}
		let listed = self.take_listed_on_web().await;
		let listed_result = self.shared.check_all(listed).await;
		if listed_result.as_ref().is_ok_and(Option::is_some) {
			return listed_result;
		}
		self.filter_with_api().await?;

		match (listed_result, self.shared.check_all(self.candidates).await) {
			(_, found @ Ok(Some(_))) => found,
			(failed @ Err(_), _) => failed,
			(_, remaining) => remaining,
		}
	}

	/// Learn every candidate tag in a repository with one git request.
	/// If git cannot answer, the release URLs still tell us what is present.
	async fn drop_missing_tags(&mut self) {
		let fetcher = &self.shared.fetcher;
		let repos = self
			.candidates
			.iter()
			.filter_map(|candidate| candidate.release_tag.as_ref())
			.map(|release| (&release.repo, release.tag.as_str()))
			.into_grouping_map()
			.collect::<BTreeSet<_>>();
		let mut missing = HashSet::new();
		let deadline = Instant::now() + METADATA_TIMEOUT;
		for (repo, tags) in repos {
			let known = fetcher.data.context.repo_tags(repo);
			let mut known = known.lock().await;
			let unasked = known.unasked(tags.iter().copied());
			if tags.len() > 1 && !unasked.is_empty() {
				let listed = timeout_at(
					deadline,
					git_refs::list_tags(fetcher.gh_api_client.remote_client(), repo, unasked, None),
				)
				.await;
				known.add(
					listed
						.inspect_err(|err| debug!("Tag lookup for {repo} timed out: {err}"))
						.ok()
						.and_then(|result| {
							result
								.inspect_err(|err| debug!("Failed to list the release tags of {repo}: {err}"))
								.ok()
						}),
				);
			}
			missing.extend(
				tags.into_iter()
					.filter(|tag| known.exists(tag) == Some(false))
					.map(|tag| (repo.clone(), CompactString::from(tag))),
			);
		}
		self.candidates.retain(|candidate| {
			candidate
				.release_tag
				.as_ref()
				.is_none_or(|ReleaseTag { repo, tag }| !missing.contains(&(repo.clone(), tag.clone())))
		});
	}

	/// Set aside listed candidates to check first. Keep candidates whose page
	/// could not be read for direct checks or authenticated API lookup.
	async fn take_listed_on_web(&mut self) -> Vec<Candidate> {
		let mut unknown = Vec::new();
		let mut listed = Vec::new();
		let fetcher = &self.shared.fetcher;
		let deadline = Instant::now() + METADATA_TIMEOUT;
		while let Some(release) = self
			.candidates
			.iter()
			.find_map(|candidate| Some(candidate.gh_artifact.as_ref()?.release.clone()))
		{
			let of_release: Vec<_> = self
				.candidates
				.extract_if(.., |candidate| {
					candidate
						.gh_artifact
						.as_ref()
						.is_some_and(|asset| asset.release == release)
				})
				.collect();
			let names = of_release
				.iter()
				.map(|candidate| candidate.gh_artifact.as_ref().unwrap().artifact_name.as_str());
			let page = fetcher.data.context.release_assets_page(&release);
			let page = page
				.get_or_init(|| async {
					timeout_at(
						deadline,
						ReleaseAssetsPage::fetch(fetcher.gh_api_client.remote_client(), &release),
					)
					.await
					.inspect_err(|err| debug!("Web asset listing for {release:?} timed out: {err}"))
					.ok()
				})
				.await;
			match page.as_ref().map(|page| page.lists(names)) {
				Some(ReleaseAssets::NotFound | ReleaseAssets::NoAssets) => (),
				Some(ReleaseAssets::Listed(indices)) => listed.extend(
					of_release
						.into_iter()
						.enumerate()
						.filter_map(|(i, candidate)| indices.contains(&i).then_some(candidate)),
				),
				Some(ReleaseAssets::Unknown) | None => unknown.extend(of_release),
			}
		}
		self.candidates.append(&mut unknown);
		listed
	}

	/// Use the API only for authenticated discovery when the web listing is
	/// unavailable. An API failure must reach the caller before any download wins.
	async fn filter_with_api(&mut self) -> Result<(), FetchError> {
		let fetcher = &self.shared.fetcher;
		if !fetcher.gh_api_client.has_gh_token() {
			return Ok(());
		}

		let mut retained = Vec::with_capacity(self.candidates.len());
		for candidate in self.candidates.drain(..) {
			if let Some(asset) = &candidate.gh_artifact {
				let cell = fetcher.data.context.release_artifacts(&asset.release);
				let artifacts = cell
					.get_or_try_init(|| get_gh_release_artifacts(&fetcher.gh_api_client, &asset.release))
					.await?;
				if artifacts
					.as_ref()
					.is_none_or(|artifacts| artifacts.artifact_url(&asset.artifact_name).is_none())
				{
					continue;
				}
			}
			retained.push(candidate);
		}
		self.candidates = retained;
		Ok(())
	}
}

impl Shared {
	async fn check_all(self: &Arc<Self>, candidates: Vec<Candidate>) -> Result<Option<Resolved>, FetchError> {
		let resolver = FuturesResolver::default();
		resolver.extend(candidates.into_iter().map(|candidate| {
			let shared = self.clone();
			async move { shared.check(candidate).await }
		}));
		resolver.resolve().await
	}

	async fn check(&self, candidate: Candidate) -> Result<Option<Resolved>, FetchError> {
		debug!("Checking for package at: '{}'", candidate.url);
		let Some(response) = get_if_exists(&self.fetcher.client, &candidate.url).await? else {
			return Ok(None);
		};

		Ok(Some(Resolved {
			url: candidate.url,
			pkg_fmt: candidate.pkg_fmt,
			archive_suffix: candidate.archive_suffix.map(str::to_owned),
			target_arch: candidate.target_arch,
			repo: self.repo.clone(),
			subcrate: self.subcrate.clone(),
			response: Mutex::new(Some(response)),
		}))
	}
}
