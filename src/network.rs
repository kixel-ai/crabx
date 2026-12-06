use crate::{
	cache::{self, Cache, Record},
	cargo,
	cli::{Args, Spec},
	index::{Index, MinimumAge},
	install,
};
use anyhow::{Context, Result, ensure};
use reqwest::{Client, Response, StatusCode};
use semver::Version;
use serde::{Deserialize, Serialize};
use std::{
	fs::{self, File},
	io::Write,
	path::PathBuf,
	process::{Command, Stdio},
	time::{Duration, SystemTime},
};

pub fn runtime() -> Result<tokio::runtime::Runtime> {
	Ok(tokio::runtime::Builder::new_current_thread().enable_all().build()?)
}

pub fn client() -> Result<Client> {
	Ok(client_builder().build()?)
}

fn client_builder() -> reqwest::ClientBuilder {
	Client::builder()
		.https_only(true)
		.user_agent(concat!("crabx/", env!("CARGO_PKG_VERSION")))
		.timeout(Duration::from_secs(30))
}

/// A GitHub API client builder that keeps every redirect on the request's origin.
pub fn github_api_client_builder() -> reqwest::ClientBuilder {
	client_builder().redirect(reqwest::redirect::Policy::custom(|attempt| {
		let previous = attempt.previous();
		if previous.len() > 10 || previous[0].origin() != attempt.url().origin() {
			attempt.error("GitHub API redirected outside its origin or too many times")
		} else {
			attempt.follow()
		}
	}))
}

/// Query GitHub's release metadata without following redirects to another origin.
pub fn github_discovery_client() -> Result<binstalk_downloader::remote::Client> {
	Ok(binstalk_downloader::remote::Client::from_builder(
		github_api_client_builder(),
		1000.try_into()?,
		100.try_into()?,
	)?)
}

/// The `GH_TOKEN` or `GITHUB_TOKEN` credential, which raises GitHub's API rate limit.
// It is sent only to the fixed GitHub API origin, never to archive hosts, sparse
// indexes, or Sigstore's trust-root services.
pub fn github_token() -> Result<Option<String>> {
	for name in ["GH_TOKEN", "GITHUB_TOKEN"] {
		match std::env::var(name) {
			Ok(token) if token.is_empty() => (),
			// Release discovery would silently drop a token it can't send in a header.
			Ok(token) => {
				ensure!(
					token.bytes().all(|b| b.is_ascii_graphic()),
					"{name} holds characters a token cannot"
				);
				return Ok(Some(token));
			}
			Err(std::env::VarError::NotPresent) => (),
			Err(_) => anyhow::bail!("{name} is not UTF-8"),
		}
	}
	Ok(None)
}

/// The error for a token GitHub rejects.
pub const REJECTED_TOKEN: &str = "GitHub rejected the GH_TOKEN or GITHUB_TOKEN token; replace or unset it";

/// The most attempts [`send`] makes, binstalk-downloader's `MAX_RETRY_COUNT`.
const ATTEMPTS: u8 = 3;
/// The longest rate limit [`send`] waits out, binstalk-downloader's `MAX_RETRY_DURATION`.
const LONGEST_WAIT: Duration = Duration::from_secs(120);
/// The wait after a timeout or transient status, binstalk-downloader's `RETRY_DURATION_FOR_TIMEOUT`;
/// none in unit tests, so they never sleep.
const TRANSIENT_WAIT: Duration = if cfg!(test) {
	Duration::ZERO
} else {
	Duration::from_millis(200)
};

/// Send an idempotent `request`, retrying transient failures as binstalk-downloader's
/// `remote::Client` does, except that a status in `definitive` returns at once.
// Its client checks rate-limit headers before the status, so a 404 or 304 sent with a short limit
// would wait it out and be asked again; crabx's callers already know what those mean.
pub async fn send(request: reqwest::RequestBuilder, definitive: &[StatusCode]) -> reqwest::Result<Response> {
	let (client, request) = request.build_split();
	let request = request?;
	let mut attempt = 1;
	loop {
		let retry = request.try_clone().expect("crabx sends no streaming bodies");
		let wait = match client.execute(retry).await {
			Err(error) if error.is_timeout() || error.is_connect() => match attempt < ATTEMPTS {
				true => TRANSIENT_WAIT,
				false => return Err(error),
			},
			Err(error) => return Err(error),
			Ok(response) => {
				let status = response.status();
				let wait = match binstalk_downloader::remote::rate_limit_retry_after(response.headers()) {
					_ if definitive.contains(&status) => None,
					// A limit outlasting the retries, or one only later requests must respect.
					Some(wait) if wait > LONGEST_WAIT || status.is_success() => None,
					Some(wait) => Some(wait),
					None => matches!(
						status,
						StatusCode::INTERNAL_SERVER_ERROR
							| StatusCode::BAD_GATEWAY
							| StatusCode::SERVICE_UNAVAILABLE
							| StatusCode::GATEWAY_TIMEOUT
							| StatusCode::REQUEST_TIMEOUT
							| StatusCode::TOO_MANY_REQUESTS
					)
					.then_some(TRANSIENT_WAIT),
				};
				match wait {
					Some(wait) if attempt < ATTEMPTS => wait,
					_ => return Ok(response),
				}
			}
		};
		tokio::time::sleep(wait).await;
		attempt += 1;
	}
}

/// Spool `response` to a file in `directory`, failing once it passes `limit` bytes, instead of
/// holding the sparse index or attestation bundles in memory.
pub async fn spool(mut response: Response, directory: &std::path::Path, limit: u64) -> Result<tempfile::NamedTempFile> {
	let url = response.url().clone();
	let too_large = || anyhow::anyhow!("{url} is larger than {limit} bytes");
	if response.content_length().is_some_and(|length| length > limit) {
		return Err(too_large());
	}
	let mut file = tempfile::NamedTempFile::new_in(directory)?;
	let mut total = 0u64;
	while let Some(chunk) = response.chunk().await? {
		total += chunk.len() as u64;
		if total > limit {
			return Err(too_large());
		}
		file.write_all(&chunk)?;
	}
	Ok(file)
}

/// What an unpinned run executes, or why it cannot, and whether to start a background refresh either way.
pub struct Unpinned {
	pub record: Result<Record>,
	pub refresh: bool,
}

/// The release an unpinned run executes: the newest installed one `age` allows at `now` by the cached
/// index, else the newest one it allows, installed first. Only a cache without an index fetches it.
pub fn unpinned(cache: &Cache, name: &str, args: &Args, age: MinimumAge, now: SystemTime) -> Result<Unpinned> {
	report_refresh(cache, name, policy(args)?)?;
	let usable = |record: &Record| install::usable(cache, record, args);
	let index = match Index::load(cache)? {
		Some(index) => index,
		// Nothing cached says which release is old enough and not yanked.
		None => runtime()?.block_on(Index::fetch(cache, name, None, now))?,
	};
	let chosen = (|| -> Result<_> {
		let mut installed = cache.installed()?;
		loop {
			let choice = index
				.choose(&installed, age, now)
				.with_context(|| format!("choose a release of {name}"))?;
			let record = match &choice.installed {
				Some(version) => cache
					.load(version)?
					.with_context(|| format!("{} vanished", cache.version(version).display()))?,
				None => {
					let version = choice.newest.as_ref().ok_or_else(|| index.too_young(name, age))?;
					// The run admits or refuses it, naming the release.
					break Ok((
						runtime()?.block_on(install::resolve(cache, name, version, args))?,
						choice.newest,
					));
				}
			};
			// An older attested or prebuilt release beats a newer one the policy refuses.
			if usable(&record)? {
				break Ok((record, choice.newest));
			}
			installed.remove(&record.version);
		}
	})();
	Ok(match chosen {
		Ok((record, newest)) => Unpinned {
			// A refused release is downloaded again in the background, in case it has been attested since.
			refresh: index.due(now) || newest.as_ref() != Some(&record.version) || !usable(&record)?,
			record: Ok(record),
		},
		// A stale index may be why nothing runs, so a due check still starts for the next run.
		Err(error) => Unpinned {
			refresh: index.due(now),
			record: Err(error),
		},
	})
}

/// The detached refresh: the daily index check when due, then installing the newest release `age`
/// allows, so the next unpinned run finds it.
pub async fn refresh(cache: &Cache, name: &str, args: &Args, age: MinimumAge) -> Result<()> {
	let Some(_lock) = cache.try_refresh_lock()? else {
		return Ok(());
	};
	let policy = policy(args)?;
	let previous = Failure::load(cache, policy)?;
	let now = SystemTime::now();
	if previous.as_ref().is_some_and(|failure| now < failure.retry_at) {
		return Ok(());
	}
	let mut pending = None;
	let result = async {
		let index = match Index::load(cache)? {
			Some(index) if !index.due(now) => index,
			// A failed check leaves the index due, so only the backoff above delays its retry.
			previous => Index::fetch(cache, name, previous, now).await?,
		};
		let Some(version) = index
			.newest(age, now)
			.with_context(|| format!("choose a release of {name}"))?
		else {
			return Ok(());
		};
		pending = Some(version.clone());
		let mut installed = cache.load(version)?.is_none();
		let mut record = install::resolve(cache, name, version, args).await?;
		// A release cached before the policy refused it is downloaded again, in case its author attested
		// it since; still unattested, it fails here, so the next run reports why it runs an older one.
		if cache.ratchet.admit(&record, args.require_attestation).is_err() {
			record = install::reinstall(cache, name, version, args).await?;
			installed = true;
		}
		// No terminal sees this refresh compile, so the next run says it did.
		if installed && record.source == cache::FALLBACK {
			cache::atomic(&compiled(cache), version.to_string().as_bytes())?;
		}
		Ok(())
	}
	.await;
	Failure::save(
		cache,
		policy,
		Failure::next(previous, result.as_ref().err(), pending, SystemTime::now()).as_ref(),
	)?;
	result
}

/// A background refresh's last error, kept until a refresh succeeds.
#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Failure {
	message: String,
	/// The release the refresh was installing, if it got that far.
	version: Option<Version>,
	reported: bool,
	delay: Duration,
	retry_at: SystemTime,
}

impl Failure {
	/// Kept apart per policy, since a strict refresh fails where a default one need not.
	fn path(cache: &Cache, policy: Policy) -> PathBuf {
		cache.root.join(match policy {
			Policy::Default => "failure.json",
			Policy::RequireAttestation => "failure-require-attestation.json",
			Policy::NoBuild => "failure-no-build.json",
		})
	}

	fn load(cache: &Cache, policy: Policy) -> Result<Option<Self>> {
		let path = Self::path(cache, policy);
		let file = match File::open(&path) {
			Ok(file) => file,
			Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
			Err(error) => return Err(error).with_context(|| format!("read {}", path.display())),
		};
		serde_json::from_reader(file).with_context(|| format!("corrupt refresh state {}", path.display()))
	}

	fn save(cache: &Cache, policy: Policy, failure: Option<&Self>) -> Result<()> {
		let path = Self::path(cache, policy);
		match failure {
			Some(failure) => cache::atomic(&path, &serde_json::to_vec(failure)?),
			None => match fs::remove_file(&path) {
				Err(error) if error.kind() != std::io::ErrorKind::NotFound => Err(error.into()),
				_ => Ok(()),
			},
		}
	}

	/// The state after a refresh that ended at `now`: none after a success, and a retry after 30
	/// seconds that doubles, up to 30 minutes, while the same error repeats for the same release.
	fn next(
		previous: Option<Self>,
		error: Option<&anyhow::Error>,
		version: Option<Version>,
		now: SystemTime,
	) -> Option<Self> {
		let message = format!("{:#}", error?);
		let previous = previous.filter(|failure| failure.message == message && failure.version == version);
		let delay = previous.as_ref().map_or(Duration::from_secs(30), |failure| {
			failure.delay.saturating_mul(2).min(Duration::from_secs(30 * 60))
		});
		Some(Self {
			message,
			version,
			reported: previous.is_some_and(|failure| failure.reported),
			delay,
			retry_at: now + delay,
		})
	}
}

/// Which releases a refresh may end with, so each policy reports only its own refresh's failure.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Policy {
	Default,
	RequireAttestation,
	/// Refuses only compiling, which --require-attestation refuses too.
	NoBuild,
}

pub fn policy(args: &Args) -> Result<Policy> {
	Ok(if args.require_attestation {
		Policy::RequireAttestation
	} else if args.no_build()? {
		Policy::NoBuild
	} else {
		Policy::Default
	})
}

/// The detached refresh's command, carrying the policy this run applied.
fn refresh_command(spec: &Spec, args: &Args, age: MinimumAge, caller: &cargo::Caller) -> Result<Command> {
	let mut command = Command::new(std::env::current_exe()?);
	command.env(crate::launcher::REFRESH, "1");
	// The updater outlives this invocation, so it must not keep the caller's directory in use.
	command.current_dir(cargo::root(&caller.dir));
	// The effective delay, whether it came from the flag, the environment or the default.
	command.arg("--minimum-release-age").arg(age.to_string());
	if args.build {
		command.arg("--build");
	}
	// Resolved here for every mode, since a release with no usable prebuilt binary compiles and the
	// updater runs from another directory. A refused toolchain still lets the updater fetch the
	// index and prebuilt releases, which need no Cargo, so a yank is noticed; it refuses only to build.
	match cargo::Toolchain::new(caller) {
		Ok(toolchain) => toolchain.env(&mut command),
		Err(error) => {
			command.env(cargo::REFUSED, format!("{error:#}"));
		}
	}
	if args.allow_quickinstall {
		command.arg("--allow-quickinstall");
	}
	if args.require_attestation {
		command.arg("--require-attestation");
	}
	// Carried as the flag, whether the flag or CRABX_NO_BUILD set it.
	if args.no_build()? {
		command.arg("--no-build");
	}
	command.arg(&spec.name);
	Ok(command)
}

pub fn spawn_refresh(spec: &Spec, args: &Args, age: MinimumAge) -> Result<()> {
	let mut command = refresh_command(spec, args, age, &cargo::Caller::current()?)?;
	command.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
	#[cfg(unix)]
	{
		use std::os::unix::process::CommandExt;
		// Reparent the updater so a long-running CLI never inherits a zombie.
		// Only async-signal-safe libc calls run between fork and exec.
		unsafe {
			command.pre_exec(|| {
				if libc::setsid() < 0 {
					return Err(std::io::Error::last_os_error());
				}
				match libc::fork() {
					-1 => Err(std::io::Error::last_os_error()),
					0 => Ok(()),
					_ => libc::_exit(0),
				}
			});
		}
	}
	// The forked updater outlives this short-lived child, whose exit reports the fork.
	#[cfg(unix)]
	ensure!(
		command.status().context("start sparse-index refresh")?.success(),
		"start sparse-index refresh failed"
	);
	#[cfg(windows)]
	{
		use std::os::windows::process::CommandExt;
		// DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP: no console, and no console Ctrl-C.
		command.creation_flags(0x00000008 | 0x00000200);
		command.spawn().context("start sparse-index refresh")?;
	}
	Ok(())
}

/// Report, once, a release the last background update compiled and any error it hit.
pub fn report_refresh(cache: &Cache, name: &str, policy: Policy) -> Result<()> {
	if let Some(version) = take_compiled(cache)? {
		eprintln!(
			"crabx: the last background update compiled {name}@{version} with cargo install, since it has no usable prebuilt release for {}",
			env!("TARGET")
		);
	}
	if let Some(error) = take_refresh_error(cache, policy)? {
		eprintln!("crabx: the last background update failed: {error}");
	}
	Ok(())
}

/// Where a background update records the release it compiled, until a run reports it.
fn compiled(cache: &Cache) -> PathBuf {
	cache.root.join("compiled")
}

fn take_compiled(cache: &Cache) -> Result<Option<String>> {
	let path = compiled(cache);
	if !path.try_exists()? {
		return Ok(None);
	}
	let Some(_lock) = cache.try_refresh_lock()? else {
		return Ok(None);
	};
	let version = match fs::read_to_string(&path) {
		Ok(version) => version,
		Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
		Err(error) => return Err(error).with_context(|| format!("read {}", path.display())),
	};
	fs::remove_file(&path)?;
	Ok(Some(version))
}

fn take_refresh_error(cache: &Cache, policy: Policy) -> Result<Option<String>> {
	if !cache.root.try_exists()? {
		return Ok(None);
	}
	let Some(_lock) = cache.try_refresh_lock()? else {
		return Ok(None);
	};
	let Some(mut failure) = Failure::load(cache, policy)?.filter(|failure| !failure.reported) else {
		return Ok(None);
	};
	failure.reported = true;
	Failure::save(cache, policy, Some(&failure))?;
	Ok(Some(failure.message))
}

#[cfg(test)]
pub mod tests {
	use super::*;

	/// Answer one HTTP request with `body`, declaring its length only if `declared`, at the returned URL.
	pub async fn serve(body: Vec<u8>, declared: bool) -> String {
		use tokio::io::{AsyncReadExt, AsyncWriteExt};
		let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
		let address = listener.local_addr().unwrap();
		tokio::spawn(async move {
			let (mut stream, _) = listener.accept().await.unwrap();
			let mut request = Vec::new();
			while !request.ends_with(b"\r\n\r\n") {
				request.push(stream.read_u8().await.unwrap());
			}
			let length = match declared {
				true => format!("Content-Length: {}\r\n", body.len()),
				false => String::new(),
			};
			let head = format!("HTTP/1.1 200 OK\r\n{length}Connection: close\r\n\r\n");
			// The client hangs up once it has seen too much.
			let _ = stream.write_all(head.as_bytes()).await;
			let _ = stream.write_all(&body).await;
		});
		format!("http://{address}/file")
	}

	/// Answer each request with the next of `heads` (a status line and any headers) and an empty
	/// body, at the returned URL, counting the requests answered.
	pub async fn script(heads: Vec<&'static str>) -> (String, std::sync::Arc<std::sync::atomic::AtomicUsize>) {
		use std::sync::{Arc, atomic::AtomicUsize, atomic::Ordering};
		use tokio::io::{AsyncReadExt, AsyncWriteExt};
		let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
		let address = listener.local_addr().unwrap();
		let count = Arc::new(AtomicUsize::new(0));
		let answered = count.clone();
		tokio::spawn(async move {
			for head in heads {
				let (mut stream, _) = listener.accept().await.unwrap();
				let mut request = Vec::new();
				while !request.ends_with(b"\r\n\r\n") {
					request.push(stream.read_u8().await.unwrap());
				}
				answered.fetch_add(1, Ordering::SeqCst);
				let response = format!("HTTP/1.1 {head}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
				stream.write_all(response.as_bytes()).await.unwrap();
			}
		});
		(format!("http://{address}/file"), count)
	}

	#[test]
	fn sending_retries_transient_failures_but_returns_definitive_and_long_limited_answers() {
		use std::sync::atomic::Ordering;
		let client = Client::builder().no_proxy().build().unwrap();
		runtime().unwrap().block_on(async {
			let send = async |heads: Vec<&'static str>, definitive: &[StatusCode]| {
				let (url, count) = script(heads).await;
				let status = send(client.get(url), definitive).await.unwrap().status().as_u16();
				(status, count.load(Ordering::SeqCst))
			};
			assert_eq!(send(vec!["502 Bad Gateway", "200 OK"], &[]).await, (200, 2));
			// The last answer stands once the attempts run out.
			let failing = vec![
				"500 Internal Server Error",
				"503 Service Unavailable",
				"504 Gateway Timeout",
			];
			assert_eq!(send(failing, &[]).await, (504, 3));
			assert_eq!(send(vec!["404 Not Found"], &[]).await, (404, 1));
			// A short rate limit retries any status, unless the caller knows what it means.
			let limited = "404 Not Found\r\nx-ratelimit-remaining: 0\r\nx-ratelimit-reset: 0";
			assert_eq!(send(vec![limited, "200 OK"], &[]).await, (200, 2));
			assert_eq!(send(vec![limited], &[StatusCode::NOT_FOUND]).await, (404, 1));
			let modified = "304 Not Modified\r\nRetry-After: 0";
			assert_eq!(send(vec![modified], &[StatusCode::NOT_MODIFIED]).await, (304, 1));
			// A limit past the retries, or on a success, is not waited out.
			assert_eq!(
				send(vec!["503 Service Unavailable\r\nRetry-After: 121"], &[]).await,
				(503, 1)
			);
			assert_eq!(send(vec!["200 OK\r\nRetry-After: 0"], &[]).await, (200, 1));
		});
		// A refused connection is retried, then fails.
		let closed = std::net::TcpListener::bind("127.0.0.1:0")
			.unwrap()
			.local_addr()
			.unwrap();
		let error = runtime()
			.unwrap()
			.block_on(send(client.get(format!("http://{closed}/")), &[]))
			.unwrap_err();
		assert!(error.is_connect(), "{error}");
	}

	#[test]
	fn spooling_fails_past_its_limit_whether_or_not_the_length_is_declared() {
		let temp = tempfile::tempdir().unwrap();
		let client = Client::builder().no_proxy().build().unwrap();
		runtime().unwrap().block_on(async {
			for declared in [true, false] {
				let response = client.get(serve(vec![7; 1000], declared).await).send().await.unwrap();
				let error = spool(response, temp.path(), 999).await.unwrap_err().to_string();
				assert!(error.ends_with("is larger than 999 bytes"), "{error}");
				let response = client.get(serve(vec![7; 1000], declared).await).send().await.unwrap();
				let file = spool(response, temp.path(), 1000).await.unwrap();
				assert_eq!(fs::read(file.path()).unwrap(), [7; 1000]);
			}
		});
		// A refused response leaves nothing behind.
		assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 0);
	}

	#[test]
	fn github_api_rejects_cross_origin_redirects_even_if_they_return() {
		use tokio::{
			io::{AsyncReadExt, AsyncWriteExt},
			net::TcpListener,
		};
		runtime().unwrap().block_on(async {
			let api = TcpListener::bind("127.0.0.1:0").await.unwrap();
			let storage = TcpListener::bind("127.0.0.1:0").await.unwrap();
			let api_url = format!("http://{}", api.local_addr().unwrap());
			let storage_url = format!("http://{}", storage.local_addr().unwrap());
			let storage_redirect = format!("{storage_url}/bundle");
			let api_redirect = format!("{api_url}/end");
			for (listener, redirect) in [(api, storage_redirect), (storage, api_redirect)] {
				tokio::spawn(async move {
					loop {
						let (mut stream, _) = listener.accept().await.unwrap();
						let mut request = Vec::new();
						while !request.ends_with(b"\r\n\r\n") {
							request.push(stream.read_u8().await.unwrap());
						}
						let path = std::str::from_utf8(&request).unwrap().split(' ').nth(1).unwrap();
						let status = match path {
							"/end" => "200 OK".into(),
							"/same-origin" => "302 Found\r\nLocation: /end".into(),
							_ => format!("302 Found\r\nLocation: {redirect}"),
						};
						stream
							.write_all(
								format!("HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
									.as_bytes(),
							)
							.await
							.unwrap();
					}
				});
			}
			let api = github_api_client_builder()
				.https_only(false)
				.no_proxy()
				.build()
				.unwrap();
			let bundles = client_builder().https_only(false).no_proxy().build().unwrap();
			let bounce = format!("{api_url}/bounce");
			let response = bundles.get(&bounce).send().await.unwrap();
			assert_eq!(response.url().as_str(), format!("{api_url}/end"));
			let response = api.get(format!("{api_url}/same-origin")).send().await.unwrap();
			assert_eq!(response.url().as_str(), format!("{api_url}/end"));
			let error = api.get(bounce).send().await.unwrap_err();
			assert!(error.is_redirect(), "{error}");
		});
	}

	#[test]
	fn unpinned_runs_refresh_only_when_a_check_is_due_or_a_newer_release_qualifies() {
		use clap::Parser;
		let temp = tempfile::tempdir().unwrap();
		let cache = Cache::at(temp.path().to_owned());
		let entry = cache.version(&Version::new(1, 2, 3));
		fs::create_dir_all(entry.join("bin")).unwrap();
		fs::write(entry.join("bin/tool"), "fixture").unwrap();
		fs::write(
			entry.join("record.json"),
			r#"{"version":"1.2.3","bins":["tool"],"source":"fixture"}"#,
		)
		.unwrap();
		let checked = SystemTime::UNIX_EPOCH + Duration::from_secs(1_000_000_000);
		let hour = Duration::from_secs(3600);
		fs::write(
			cache.root.join("index.json"),
			serde_json::to_vec(&serde_json::json!({
				"etag": null,
				"checked": checked,
				"releases": [
					{ "version": "1.3.0", "published": checked - hour },
					{ "version": "1.2.3", "published": checked - hour * 48 },
				],
			}))
			.unwrap(),
		)
		.unwrap();
		let args = Args::parse_from(["crabx", "fixture"]);
		let run = |age: &str, now| {
			let run = unpinned(&cache, "fixture", &args, age.parse().unwrap(), now).unwrap();
			(run.record.unwrap().version.to_string(), run.refresh)
		};
		// Neither a check nor an install is due.
		assert_eq!(run("24h", checked), ("1.2.3".into(), false));
		assert_eq!(run("24h", checked + hour * 22), ("1.2.3".into(), false));
		// 1.3.0 qualifies before the next check: install it in the background.
		assert_eq!(run("24h", checked + hour * 23), ("1.2.3".into(), true));
		assert_eq!(run("0s", checked), ("1.2.3".into(), true));
		// The daily check is due, whatever is installed.
		assert_eq!(run("2d", checked + hour * 24), ("1.2.3".into(), true));
		// A run that cannot choose still starts the due check, which may be what it lacks.
		let failed = |now| {
			let run = unpinned(&cache, "fixture", &args, "1w".parse().unwrap(), now).unwrap();
			(run.record.unwrap_err().to_string(), run.refresh)
		};
		let (error, refresh) = failed(checked);
		assert!(error.starts_with("no release of fixture is 1w old yet"), "{error}");
		assert!(!refresh);
		assert!(failed(checked + hour * 24).1);
	}

	#[test]
	fn an_active_ratchet_runs_the_newest_attested_release_and_refreshes() {
		use clap::Parser;
		let temp = tempfile::tempdir().unwrap();
		let cache = Cache::at(temp.path().to_owned());
		let entry = |version: &str, source: &str| {
			let entry = cache.version(&Version::parse(version).unwrap());
			fs::create_dir_all(entry.join("bin")).unwrap();
			fs::write(entry.join("bin/tool"), "fixture").unwrap();
			let record = serde_json::json!({ "version": version, "bins": ["tool"], "source": source });
			fs::write(entry.join("record.json"), record.to_string()).unwrap();
		};
		entry("2.0.0", "author release (no published attestation)");
		let checked = SystemTime::UNIX_EPOCH + Duration::from_secs(1_000_000_000);
		let day = Duration::from_secs(24 * 3600);
		fs::write(
			cache.root.join("index.json"),
			serde_json::to_vec(&serde_json::json!({
				"etag": null,
				"checked": checked,
				"releases": [
					{ "version": "2.0.0", "published": checked - day * 2 },
					{ "version": "1.0.0", "published": checked - day * 3 },
				],
			}))
			.unwrap(),
		)
		.unwrap();
		let run = |args: &[&str]| {
			let args = Args::parse_from(["crabx"].iter().chain(args).chain(&["fixture"]));
			let run = unpinned(&cache, "fixture", &args, "24h".parse().unwrap(), checked).unwrap();
			let record = run.record.unwrap();
			let admitted = cache.ratchet.admit(&record, args.require_attestation).map(|_| ());
			(record.version.to_string(), run.refresh, admitted.is_ok())
		};
		assert_eq!(run(&[]), ("2.0.0".into(), false, true));
		assert_eq!(run(&["--require-attestation"]), ("2.0.0".into(), true, false));
		// Cached after the one-time scan, as by a crabx without the ratchet, so only the strict
		// policy prefers it, and its refresh retries the newest.
		entry("1.0.0", "GitHub attestations (1) sha256:00");
		assert_eq!(run(&["--require-attestation"]), ("1.0.0".into(), true, true));
		assert_eq!(run(&[]), ("2.0.0".into(), false, true));
		cache.ratchet.activate().unwrap();
		assert_eq!(run(&[]), ("1.0.0".into(), true, true));
		// With no attested release left, the newest is chosen and refused.
		fs::remove_dir_all(cache.version(&Version::new(1, 0, 0))).unwrap();
		assert_eq!(run(&[]), ("2.0.0".into(), true, false));
	}

	#[test]
	fn refreshes_carry_the_runs_policy() {
		use clap::Parser;
		let caller = cargo::Caller::current().unwrap();
		let args = |args: &[&str]| {
			let args = Args::parse_from(["crabx"].iter().chain(args).chain(&["fixture"]));
			let command =
				refresh_command(&Spec::parse("fixture").unwrap(), &args, "1h".parse().unwrap(), &caller).unwrap();
			command
				.get_args()
				.map(|arg| arg.to_str().unwrap().to_owned())
				.collect::<Vec<_>>()
		};
		assert_eq!(args(&[]), ["--minimum-release-age", "1h", "fixture"]);
		assert_eq!(
			args(&["--require-attestation"]),
			["--minimum-release-age", "1h", "--require-attestation", "fixture"]
		);
		assert_eq!(
			args(&["--allow-quickinstall"]),
			["--minimum-release-age", "1h", "--allow-quickinstall", "fixture"]
		);
		assert_eq!(
			args(&["--no-build"]),
			["--minimum-release-age", "1h", "--no-build", "fixture"]
		);
	}

	#[test]
	fn no_build_runs_an_older_prebuilt_release_over_a_compiled_one_and_refreshes() {
		use clap::Parser;
		let temp = tempfile::tempdir().unwrap();
		let cache = Cache::at(temp.path().to_owned());
		for (version, source) in [("1.0.0", "fixture"), ("2.0.0", cache::FALLBACK)] {
			let entry = cache.version(&Version::parse(version).unwrap());
			fs::create_dir_all(entry.join("bin")).unwrap();
			fs::write(entry.join("bin/tool"), "fixture").unwrap();
			let record = serde_json::json!({ "version": version, "bins": ["tool"], "source": source });
			fs::write(entry.join("record.json"), record.to_string()).unwrap();
		}
		let checked = SystemTime::UNIX_EPOCH + Duration::from_secs(1_000_000_000);
		let day = Duration::from_secs(24 * 3600);
		fs::write(
			cache.root.join("index.json"),
			serde_json::to_vec(&serde_json::json!({
				"etag": null,
				"checked": checked,
				"releases": [
					{ "version": "2.0.0", "published": checked - day * 2 },
					{ "version": "1.0.0", "published": checked - day * 3 },
				],
			}))
			.unwrap(),
		)
		.unwrap();
		let run = |args: &[&str]| {
			let args = Args::parse_from(["crabx"].iter().chain(args).chain(&["fixture"]));
			let run = unpinned(&cache, "fixture", &args, "24h".parse().unwrap(), checked).unwrap();
			(run.record.unwrap().version.to_string(), run.refresh)
		};
		if std::env::var_os("CRABX_NO_BUILD").is_none() {
			assert_eq!(run(&[]), ("2.0.0".into(), false));
		}
		// The refresh downloads 2.0.0 again, in case a prebuilt binary has been published since.
		assert_eq!(run(&["--no-build"]), ("1.0.0".into(), true));
	}

	#[test]
	fn failures_back_off_and_each_diagnostic_has_one_claim() {
		let temp = tempfile::tempdir().unwrap();
		let cache = Cache::at(temp.path().to_owned());
		let now = SystemTime::UNIX_EPOCH + Duration::from_secs(1000);
		let error = anyhow::anyhow!("no release for host");
		let failure = Failure::next(None, Some(&error), None, now).unwrap();
		assert_eq!(failure.retry_at, now + Duration::from_secs(30));
		Failure::save(&cache, Policy::Default, Some(&failure)).unwrap();
		// A strict or --no-build caller never sees, or claims, a default refresh's failure.
		assert!(
			take_refresh_error(&cache, Policy::RequireAttestation)
				.unwrap()
				.is_none()
		);
		assert!(take_refresh_error(&cache, Policy::NoBuild).unwrap().is_none());
		let lock = cache.try_refresh_lock().unwrap().unwrap();
		assert!(take_refresh_error(&cache, Policy::Default).unwrap().is_none());
		drop(lock);
		assert_eq!(
			take_refresh_error(&cache, Policy::Default).unwrap().as_deref(),
			Some("no release for host")
		);
		assert!(take_refresh_error(&cache, Policy::Default).unwrap().is_none());
		// A repeat keeps its report and doubles its delay.
		let later = now + Duration::from_secs(30);
		let failure = Failure::next(
			Failure::load(&cache, Policy::Default).unwrap(),
			Some(&error),
			None,
			later,
		)
		.unwrap();
		assert_eq!(failure.retry_at, later + Duration::from_secs(60));
		Failure::save(&cache, Policy::Default, Some(&failure)).unwrap();
		assert!(take_refresh_error(&cache, Policy::Default).unwrap().is_none());
		let mut failure = Some(failure);
		for _ in 0..20 {
			failure = Failure::next(failure, Some(&error), None, now);
		}
		assert_eq!(failure.as_ref().unwrap().delay, Duration::from_secs(1800));
		// A newly chosen release, or a different error, starts over and reports again.
		let failure = Failure::next(failure, Some(&error), Some(Version::new(2, 0, 0)), now).unwrap();
		assert_eq!(failure.delay, Duration::from_secs(30));
		assert!(!failure.reported);
		Failure::save(&cache, Policy::Default, Some(&failure)).unwrap();
		assert!(take_refresh_error(&cache, Policy::Default).unwrap().is_some());
		assert!(Failure::next(Some(failure), None, None, now).is_none());
		Failure::save(&cache, Policy::Default, None).unwrap();
		assert!(Failure::load(&cache, Policy::Default).unwrap().is_none());
		Failure::save(&cache, Policy::Default, None).unwrap();
	}
}
