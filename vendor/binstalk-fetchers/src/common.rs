#![allow(unused)]

use std::future::Future;

pub(super) use binstalk_downloader::{
	download::{DataVerifier, DownloadError},
	remote::{
		Client, Response, StatusCode, Url,
		header::{self, HeaderMap},
		rate_limit_retry_after,
	},
};
pub(super) use binstalk_git_repo_api::gh_api_client::GhApiClient;
use binstalk_git_repo_api::gh_api_client::{GhApiError, GhRelease, ReleaseArtifacts};
pub(super) use binstalk_types::cargo_toml_binstall::{PkgFmt, PkgMeta};
pub(super) use compact_str::CompactString;
pub(super) use tokio::task::JoinHandle;
pub(super) use tracing::{debug, instrument, warn};

use crate::fetchers::FetchError;

/// Get the assets of a release the web listing could not describe.
pub(super) async fn get_gh_release_artifacts(
	client: &GhApiClient,
	release: &GhRelease,
) -> Result<Option<ReleaseArtifacts>, FetchError> {
	if !crate::network::github_token_accepted().await {
		return Err(FetchError::RejectedToken);
	}
	match client.get_release_artifacts(release).await {
		Ok(artifacts) => Ok(artifacts),
		Err(GhApiError::NotFound) => Ok(None),
		Err(GhApiError::Unauthorized) => Err(FetchError::RejectedToken),
		Err(err) => Err(err.into()),
	}
}

/// Whether `url` serves a file. A host that never or no longer has it (404, 410) or refuses
/// the tokenless client (a 403 without rate-limit headers) is a miss; any other answer but
/// success is an error rather than a miss, so a transient failure never falls through to a less
/// preferred candidate.
pub(super) async fn get_if_exists(client: &Client, url: &Url) -> Result<Option<Response>, FetchError> {
	let response = Box::pin(client.get(url.clone()).send(false)).await?;
	let status = response.status();
	if matches!(status, StatusCode::NOT_FOUND | StatusCode::GONE)
		|| (status == StatusCode::FORBIDDEN && !rate_limited(response.headers()))
	{
		return Ok(None);
	}
	let status = response.error_for_status_ref()?.status();
	if !status.is_success() {
		// A redirect left unfollowed, such as one without a Location, is a broken host, not a miss.
		let err = std::io::Error::other(format!("{url} answered {status}, not a file"));
		return Err(DownloadError::from(err).into());
	}
	Ok(Some(response))
}

/// The most bytes of a signature file, or of quickinstall's target list, a host may send.
pub(super) const SMALL_FILE: u64 = 64 << 10;

/// `url`'s body, failing once it passes `limit` bytes.
pub(super) async fn download_bytes(client: &Client, url: Url, limit: u64) -> Result<Vec<u8>, FetchError> {
	let mut bytes = Vec::new();
	read_body(client.get(url.clone()).send(true).await?, &url, limit, |chunk| {
		bytes.extend_from_slice(chunk);
		Ok(())
	})
	.await?;
	Ok(bytes)
}

/// Stream `url`'s body into `file` through `verifier`, failing once it passes `limit` bytes.
pub(super) async fn download_to(
	response: Response,
	url: &Url,
	file: &mut std::fs::File,
	verifier: &mut dyn DataVerifier,
	limit: u64,
) -> Result<(), FetchError> {
	use std::io::Write;
	read_body(response, url, limit, |chunk| {
		verifier.update(chunk);
		file.write_all(chunk)
	})
	.await
}

async fn read_body(
	mut response: Response,
	url: &Url,
	limit: u64,
	mut sink: impl FnMut(&bytes::Bytes) -> std::io::Result<()>,
) -> Result<(), FetchError> {
	let too_large = || FetchError::TooLarge(Box::new(url.clone()), limit);
	let declared = response.headers().get(header::CONTENT_LENGTH);
	if declared
		.and_then(|length| length.to_str().ok()?.parse::<u64>().ok())
		.is_some_and(|length| length > limit)
	{
		return Err(too_large());
	}
	let mut total = 0u64;
	while let Some(chunk) = response.chunk().await? {
		total += chunk.len() as u64;
		if total > limit {
			return Err(too_large());
		}
		sink(&chunk).map_err(DownloadError::from)?;
	}
	Ok(())
}

/// Whether a 403 asks the client to wait, as GitHub's rate limits do, rather than refusing it.
fn rate_limited(headers: &HeaderMap) -> bool {
	headers.contains_key(header::RETRY_AFTER) || rate_limit_retry_after(headers).is_some()
}

/// Abort the task if its handle is dropped before it finishes.
#[derive(Debug)]
pub(crate) struct AutoAbortJoinHandle<T>(JoinHandle<T>);

impl<T> AutoAbortJoinHandle<T> {
	pub(crate) fn new(handle: JoinHandle<T>) -> Self {
		Self(handle)
	}

	pub(crate) async fn join(mut self) -> Result<T, tokio::task::JoinError> {
		(&mut self.0).await
	}
}

impl<T> AutoAbortJoinHandle<T>
where
	T: Send + 'static,
{
	pub(super) fn spawn<F>(future: F) -> Self
	where
		F: Future<Output = T> + Send + 'static,
	{
		Self::new(tokio::spawn(future))
	}
}

impl<T> Drop for AutoAbortJoinHandle<T> {
	fn drop(&mut self) {
		self.0.abort();
	}
}

impl<T, E> AutoAbortJoinHandle<Result<T, E>>
where
	E: Into<FetchError>,
{
	pub(super) async fn flattened_join(self) -> Result<T, FetchError> {
		self.join().await?.map_err(Into::into)
	}
}

#[cfg(test)]
mod tests {
	use super::*;

	#[test]
	fn signatures_and_archives_stop_at_their_limit() {
		struct Counted(u64);
		impl DataVerifier for Counted {
			fn update(&mut self, data: &bytes::Bytes) {
				self.0 += data.len() as u64;
			}
			fn validate(&mut self) -> bool {
				true
			}
		}
		let builder = Client::default_builder("crabx-test", None, true, Default::default(), &mut std::iter::empty());
		let client = Client::from_builder(builder.no_proxy(), 1.try_into().unwrap(), 100.try_into().unwrap()).unwrap();
		let serve =
			|declared| async move { Url::parse(&crate::network::tests::serve(vec![7; 1000], declared).await).unwrap() };
		crate::network::runtime().unwrap().block_on(async {
			for declared in [true, false] {
				let error = download_bytes(&client, serve(declared).await, 999).await.unwrap_err();
				assert!(matches!(error, FetchError::TooLarge(_, 999)), "{error}");
				assert_eq!(
					download_bytes(&client, serve(declared).await, 1000).await.unwrap(),
					[7; 1000]
				);
				let mut file = tempfile::tempfile().unwrap();
				let mut counted = Counted(0);
				let url = serve(declared).await;
				let error = download_to(
					client.get(url.clone()).send(true).await.unwrap(),
					&url,
					&mut file,
					&mut counted,
					999,
				)
				.await;
				assert!(matches!(error, Err(FetchError::TooLarge(_, 999))));
				// Nothing past the limit is written or verified.
				assert!(file.metadata().unwrap().len() <= 999 && counted.0 <= 999);
				let mut file = tempfile::tempfile().unwrap();
				let mut counted = Counted(0);
				let url = serve(declared).await;
				download_to(
					client.get(url.clone()).send(true).await.unwrap(),
					&url,
					&mut file,
					&mut counted,
					1000,
				)
				.await
				.unwrap();
				assert_eq!((file.metadata().unwrap().len(), counted.0), (1000, 1000));
			}
		});
	}

	#[test]
	fn only_a_bare_403_is_a_refusal() {
		let headers = |pairs: &[(&'static str, &'static str)]| {
			let mut map = HeaderMap::new();
			for (name, value) in pairs {
				map.insert(*name, header::HeaderValue::from_static(value));
			}
			map
		};
		assert!(!rate_limited(&headers(&[])));
		assert!(!rate_limited(&headers(&[("x-ratelimit-remaining", "12")])));
		assert!(rate_limited(&headers(&[("retry-after", "60")])));
		assert!(rate_limited(&headers(&[("retry-after", "soon")])));
		assert!(rate_limited(&headers(&[("x-ratelimit-remaining", "0")])));
	}
}
