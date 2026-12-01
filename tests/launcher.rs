#![cfg(unix)]

use std::{
	fs,
	io::{BufRead, BufReader},
	net::TcpListener,
	path::{Path, PathBuf},
	process::{Command, Output},
	time::Duration,
};

fn cache(temp: &Path) -> PathBuf {
	if cfg!(target_os = "macos") {
		temp.join("Library/Caches")
	} else {
		temp.join("cache")
	}
}

fn records(temp: &Path) -> PathBuf {
	if cfg!(target_os = "macos") {
		temp.join("Library/Application Support/crabx/launchers")
	} else {
		temp.join("state/crabx/launchers")
	}
}

/// Run `program`, crabx or a launcher, offline, with every directory under `temp`.
fn run(temp: &Path, program: &Path, args: &[&str]) -> Output {
	Command::new(program)
		.args(args)
		.env("HOME", temp)
		.env("XDG_CACHE_HOME", cache(temp))
		.env("XDG_STATE_HOME", temp.join("state"))
		.env("CRABX_INSTALL_DIR", temp.join("bin"))
		.env("PATH", "")
		.env("HTTPS_PROXY", "http://127.0.0.1:1")
		.env_remove("CRABX_REFRESH")
		.env_remove("CRABX_MINIMUM_RELEASE_AGE")
		.env_remove("CRABX_NO_BUILD")
		.output()
		.unwrap()
}

fn stderr(output: &Output) -> String {
	String::from_utf8_lossy(&output.stderr).into_owned()
}

/// Cache `fixture@1.2.3` and an index naming it, a program that prints its arguments and exits 37.
fn setup(temp: &Path) -> PathBuf {
	let source = temp.join("fixture.rs");
	fs::write(
		&source,
		r#"fn main() { println!("{:?}", std::env::args().skip(1).collect::<Vec<_>>()); std::process::exit(37); }"#,
	)
	.unwrap();
	let root = cache(temp).join("crabx/v2").join(env!("TARGET")).join("author/fixture");
	fs::create_dir_all(root.join("1.2.3/bin")).unwrap();
	let status = Command::new("rustc")
		.arg(&source)
		.arg("-o")
		.arg(root.join("1.2.3/bin/fixture"))
		.status()
		.unwrap();
	assert!(status.success());
	fs::write(
		root.join("1.2.3/record.json"),
		r#"{"version":"1.2.3","bins":["fixture"],"source":"fixture"}"#,
	)
	.unwrap();
	// An index, due for its daily check, whose only release is past the default age.
	let day = Duration::from_secs(24 * 3600);
	let now = std::time::SystemTime::now();
	fs::write(
		root.join("index.json"),
		serde_json::to_vec(&serde_json::json!({
			"etag": null,
			"checked": now - 2 * day,
			"releases": [{ "version": "1.2.3", "published": now - 3 * day }],
		}))
		.unwrap(),
	)
	.unwrap();
	root
}

#[test]
fn launchers_pass_every_argument_and_refuse_other_files() {
	let dir = tempfile::tempdir().unwrap();
	// Records store the resolved install directory, so messages name it (macOS's /var is /private/var).
	let temp = &fs::canonicalize(dir.path()).unwrap();
	setup(temp);
	let crabx = Path::new(env!("CARGO_BIN_EXE_crabx"));
	let bin = temp.join("bin");
	let output = run(temp, crabx, &["install", "fixture@1.2.3"]);
	assert!(output.status.success(), "{}", stderr(&output));
	let installed = bin.join("crabx");
	assert!(stderr(&output).contains(&format!("installed {}\n", installed.display())));
	assert!(stderr(&output).contains(&format!("add {} to PATH", bin.display())));
	assert_eq!(fs::read(&installed).unwrap(), fs::read(crabx).unwrap());
	assert_eq!(fs::read_link(bin.join("fixture")).unwrap(), Path::new("crabx"));

	// `--refresh` and crabx's options reach the crate, pinned without a network.
	let output = run(temp, &bin.join("fixture"), &["--refresh", "--bin", "x"]);
	assert_eq!(output.status.code(), Some(37), "{}", stderr(&output));
	assert_eq!(
		String::from_utf8_lossy(&output.stdout),
		"[\"--refresh\", \"--bin\", \"x\"]\n"
	);

	// The installed crabx doesn't copy itself over itself.
	let output = run(temp, &installed, &["install", "fixture@1.2.3"]);
	assert!(output.status.success(), "{}", stderr(&output));
	assert!(!stderr(&output).contains(&format!("installed {}\n", installed.display())));

	// Unpinned and with no options, crabx as a crate is crabx itself, whatever its case.
	fs::remove_file(&installed).unwrap();
	for name in ["crabx", "CrabX"] {
		let output = run(temp, crabx, &["install", name]);
		assert!(output.status.success(), "{}", stderr(&output));
		assert_eq!(fs::read(&installed).unwrap(), fs::read(crabx).unwrap());
	}
	fs::remove_file(&installed).unwrap();
	let output = run(temp, crabx, &["install", "crabx", "fixture@1.2.3", "crabx"]);
	assert!(output.status.success(), "{}", stderr(&output));
	assert_eq!(fs::read(&installed).unwrap(), fs::read(crabx).unwrap());
	assert_eq!(recorded(temp, "fixture"), ["--bin=fixture", "fixture@1.2.3"]);
	assert!(!records(temp).join("crabx.json").exists());
	// In its turn, so a later crate's failure leaves crabx installed.
	fs::remove_file(&installed).unwrap();
	let output = run(temp, crabx, &["install", "crabx", "fixture@9.9.9"]);
	assert!(!output.status.success());
	assert_eq!(fs::read(&installed).unwrap(), fs::read(crabx).unwrap());
	for args in [
		&["crabx@1.0.0"][..],
		&["CrabX@1.0.0"],
		&["--bin", "x", "crabx"],
		&["--build", "crabx"],
		&["fixture@1.2.3", "crabx@1.0.0"],
		&["--build", "fixture@1.2.3", "crabx"],
	] {
		let output = run(temp, crabx, &[&["install"][..], args].concat());
		assert!(!output.status.success());
		assert!(
			stderr(&output).contains("crate to install takes no version or options"),
			"{}",
			stderr(&output)
		);
	}
	let output = run(temp, crabx, &["--bin", "x", "install", "fixture"]);
	assert!(
		stderr(&output).contains("can't come before install"),
		"{}",
		stderr(&output)
	);
	let output = run(temp, crabx, &["install", "fixture", "--build"]);
	assert!(
		stderr(&output).contains("options before the crates"),
		"{}",
		stderr(&output)
	);
	let output = run(temp, crabx, &["install", "--bin", "x", "fixture", "other"]);
	assert!(
		stderr(&output).contains("--bin names one crate's binary"),
		"{}",
		stderr(&output)
	);

	// A name with no record is an error, not some crate's run.
	std::os::unix::fs::symlink("crabx", bin.join("other")).unwrap();
	let output = run(temp, &bin.join("other"), &["--version"]);
	assert_eq!(output.status.code(), Some(1));
	assert!(
		stderr(&output).contains("\"other\", which is no launcher"),
		"{}",
		stderr(&output)
	);

	// One launcher per name, and never over another program's file.
	let elsewhere = temp.join("elsewhere");
	fs::create_dir(&elsewhere).unwrap();
	fs::write(elsewhere.join("fixture"), "another installer's program").unwrap();
	let install_elsewhere = || {
		Command::new(crabx)
			.args(["install", "fixture@1.2.3"])
			.env("HOME", temp)
			.env("XDG_CACHE_HOME", cache(temp))
			.env("XDG_STATE_HOME", temp.join("state"))
			.env("CRABX_INSTALL_DIR", &elsewhere)
			.output()
			.unwrap()
	};
	let output = install_elsewhere();
	assert!(
		stderr(&output).contains(&format!("already has a launcher at {}", bin.join("fixture").display())),
		"{}",
		stderr(&output)
	);
	// Deleting a launcher uninstalls it.
	fs::remove_file(bin.join("fixture")).unwrap();
	let output = install_elsewhere();
	assert!(
		stderr(&output).contains(&format!(
			"{} exists and is not crabx's launcher",
			elsewhere.join("fixture").display()
		)),
		"{}",
		stderr(&output)
	);
	assert!(records(temp).join("fixture.json").is_file());
	let output = run(temp, &installed, &["install"]);
	assert!(output.status.success(), "{}", stderr(&output));
	assert!(!records(temp).join("fixture.json").exists());
}

#[test]
fn launchers_replay_require_attestation() {
	let temp = tempfile::tempdir().unwrap();
	let temp = temp.path();
	let root = setup(temp);
	let crabx = Path::new(env!("CARGO_BIN_EXE_crabx"));
	let args = ["install", "--require-attestation", "fixture@1.2.3"];
	// The install refuses what the launcher would.
	let output = run(temp, crabx, &args);
	assert_eq!(output.status.code(), Some(1));
	assert!(
		stderr(&output).contains("which --require-attestation requires"),
		"{}",
		stderr(&output)
	);
	assert!(!temp.join("bin/fixture").exists());
	let record = |source: &str| {
		let record = serde_json::json!({ "version": "1.2.3", "bins": ["fixture"], "source": source });
		fs::write(root.join("1.2.3/record.json"), record.to_string()).unwrap();
	};
	record("GitHub attestations (1) sha256:00");
	let output = run(temp, crabx, &args);
	assert!(output.status.success(), "{}", stderr(&output));
	assert_eq!(run(temp, &temp.join("bin/fixture"), &[]).status.code(), Some(37));
	// Had the launcher dropped the flag, the inactive ratchet would admit this.
	record("author release (no published attestation)");
	let output = run(temp, &temp.join("bin/fixture"), &[]);
	assert_eq!(output.status.code(), Some(1));
	assert!(
		stderr(&output).contains("which --require-attestation requires"),
		"{}",
		stderr(&output)
	);
}

#[test]
fn launchers_replay_no_build() {
	let temp = tempfile::tempdir().unwrap();
	let temp = temp.path();
	let root = setup(temp);
	let crabx = Path::new(env!("CARGO_BIN_EXE_crabx"));
	let output = run(temp, crabx, &["install", "--no-build", "fixture@1.2.3"]);
	assert!(output.status.success(), "{}", stderr(&output));
	assert_eq!(
		recorded(temp, "fixture"),
		["--bin=fixture", "--no-build", "fixture@1.2.3"]
	);
	assert_eq!(run(temp, &temp.join("bin/fixture"), &[]).status.code(), Some(37));
	// Had the launcher dropped the flag, it would run this compiled fallback.
	let fallback =
		r#"{"version":"1.2.3","bins":["fixture"],"source":"cargo install --locked (no usable prebuilt release)"}"#;
	fs::write(root.join("1.2.3/record.json"), fallback).unwrap();
	assert_eq!(run(temp, &temp.join("bin/fixture"), &[]).status.code(), Some(1));
	// And an install under --no-build refuses one too, rather than linking it.
	fs::remove_file(temp.join("bin/fixture")).unwrap();
	let output = run(temp, crabx, &["install", "--no-build", "fixture@1.2.3"]);
	assert_eq!(output.status.code(), Some(1));
	assert!(!temp.join("bin/fixture").exists());
}

#[test]
fn a_launchers_refresh_runs_no_crate() {
	let temp = tempfile::tempdir().unwrap();
	let temp = temp.path();
	let root = setup(temp);
	// An unpinned install starts the due index check, as an unpinned run does.
	let (address, request) = proxy();
	let output = Command::new(env!("CARGO_BIN_EXE_crabx"))
		.args(["install", "fixture"])
		.env("HOME", temp)
		.env("XDG_CACHE_HOME", cache(temp))
		.env("XDG_STATE_HOME", temp.join("state"))
		.env("CRABX_INSTALL_DIR", temp.join("bin"))
		.env("PATH", "")
		.env("HTTPS_PROXY", format!("http://{address}"))
		.env_remove("CRABX_REFRESH")
		.env_remove("CRABX_MINIMUM_RELEASE_AGE")
		.env_remove("CRABX_NO_BUILD")
		.output()
		.unwrap();
	assert!(output.status.success(), "{}", stderr(&output));
	let request = request.recv_timeout(Duration::from_secs(120)).unwrap();
	assert!(request.starts_with("CONNECT index.crates.io:443 "), "{request}");
	// The refresh holds this lock from before it connects until it has recorded its failure.
	let lock = fs::File::open(root.join("refresh.lock")).unwrap();
	lock.lock().unwrap();
	drop(lock);
	fs::remove_file(root.join("failure.json")).unwrap();
	let launcher = temp.join("bin/fixture");

	// The marker wins over the launcher's name: this refreshes, failing offline, and runs nothing.
	let output = Command::new(&launcher)
		.arg("fixture")
		.env("HOME", temp)
		.env("XDG_CACHE_HOME", cache(temp))
		.env("XDG_STATE_HOME", temp.join("state"))
		.env("HTTPS_PROXY", "http://127.0.0.1:1")
		.env("CRABX_REFRESH", "1")
		.output()
		.unwrap();
	assert_eq!(output.status.code(), Some(1), "{}", stderr(&output));
	assert!(output.stdout.is_empty());
	assert!(root.join("failure.json").is_file());
	fs::remove_file(root.join("failure.json")).unwrap();

	// The refresh an unpinned run starts asks the index for a newer version rather than
	// running the crate again.
	let (address, receiver) = proxy();
	let output = Command::new(&launcher)
		.arg("argument")
		.env("HOME", temp)
		.env("XDG_CACHE_HOME", cache(temp))
		.env("XDG_STATE_HOME", temp.join("state"))
		.env("HTTPS_PROXY", format!("http://{address}"))
		.env_remove("CRABX_REFRESH")
		.env_remove("CRABX_MINIMUM_RELEASE_AGE")
		.env_remove("CRABX_NO_BUILD")
		.output()
		.unwrap();
	assert_eq!(output.status.code(), Some(37), "{}", stderr(&output));
	assert_eq!(String::from_utf8_lossy(&output.stdout), "[\"argument\"]\n");
	// Only a hang reaches this deadline; the refresh connects as soon as it starts.
	let request = receiver.recv_timeout(Duration::from_secs(120)).unwrap();
	assert!(request.starts_with("CONNECT index.crates.io:443 "), "{request}");
}

/// A proxy that reports the first request line it receives, then drops the connection.
fn proxy() -> (std::net::SocketAddr, std::sync::mpsc::Receiver<String>) {
	let proxy = TcpListener::bind("127.0.0.1:0").unwrap();
	let address = proxy.local_addr().unwrap();
	let (sender, receiver) = std::sync::mpsc::channel();
	std::thread::spawn(move || {
		let (stream, _) = proxy.accept().unwrap();
		let mut line = String::new();
		BufReader::new(stream).read_line(&mut line).unwrap();
		sender.send(line).unwrap();
	});
	(address, receiver)
}

/// Cache `krate@version` beside `root`'s crate, with `bins` as copies of the fixture program.
fn release(root: &Path, krate: &str, version: &str, bins: &[&str]) {
	// Compiled once by `setup`, and kept aside so rewriting its own release can't copy it onto itself.
	let program = root.join("fixture-program");
	if !program.exists() {
		fs::copy(root.join("1.2.3/bin/fixture"), &program).unwrap();
	}
	let dir = root.parent().unwrap().join(krate).join(version);
	fs::create_dir_all(dir.join("bin")).unwrap();
	for bin in bins {
		fs::copy(&program, dir.join("bin").join(bin)).unwrap();
	}
	let record = serde_json::json!({ "version": version, "bins": bins, "source": "fixture" });
	fs::write(dir.join("record.json"), record.to_string()).unwrap();
}

/// The crabx arguments `name`'s launcher record holds.
fn recorded(temp: &Path, name: &str) -> Vec<String> {
	let record = fs::read(records(temp).join(format!("{name}.json"))).unwrap();
	let record: serde_json::Value = serde_json::from_slice(&record).unwrap();
	serde_json::from_value(record["args"].clone()).unwrap()
}

#[test]
fn launchers_are_named_after_their_binaries() {
	let dir = tempfile::tempdir().unwrap();
	let temp = &fs::canonicalize(dir.path()).unwrap();
	let root = setup(temp);
	release(&root, "fixture", "1.2.3", &["fixture", "7tool", "Mixed", "Crabx"]);
	release(&root, "hyphens", "1.0.0", &["--help"]);
	let crabx = Path::new(env!("CARGO_BIN_EXE_crabx"));
	let bin = temp.join("bin");

	// The binary the crate's name selects, which the record pins so a later release can't change it.
	let output = run(temp, crabx, &["install", "fixture@1.2.3"]);
	assert!(output.status.success(), "{}", stderr(&output));
	assert!(
		stderr(&output).contains(&format!(
			"installed {}, which runs fixture from fixture@1.2.3 through crabx",
			bin.join("fixture").display()
		)),
		"{}",
		stderr(&output)
	);
	assert_eq!(recorded(temp, "fixture"), ["--bin=fixture", "fixture@1.2.3"]);

	// Other binaries of one crate get their own launchers, whatever their names start with.
	for (name, launcher) in [("7tool", "7tool"), ("Mixed", "mixed")] {
		let output = run(temp, crabx, &["install", "--bin", name, "fixture@1.2.3"]);
		assert!(output.status.success(), "{}", stderr(&output));
		assert_eq!(recorded(temp, launcher), ["--bin", name, "fixture@1.2.3"]);
		let output = run(temp, &bin.join(launcher), &["x"]);
		assert_eq!(output.status.code(), Some(37), "{}", stderr(&output));
	}

	// A binary name of hyphens stays the option's value when the crate implies it.
	let output = run(temp, crabx, &["install", "hyphens@1.0.0"]);
	assert!(output.status.success(), "{}", stderr(&output));
	assert_eq!(run(temp, &bin.join("--help"), &["x"]).status.code(), Some(37));

	// Reinstalling the same binary is allowed.
	let output = run(temp, crabx, &["install", "--bin", "7tool", "fixture@1.2.3"]);
	assert!(output.status.success(), "{}", stderr(&output));

	// crabx never installs over itself, whatever the binary's case.
	let output = run(temp, crabx, &["install", "--bin", "Crabx", "fixture@1.2.3"]);
	assert!(stderr(&output).contains("can't be named crabx"), "{}", stderr(&output));
	assert_eq!(fs::read(bin.join("crabx")).unwrap(), fs::read(crabx).unwrap());
}

#[test]
fn launchers_never_replace_another_crates_or_binary() {
	let dir = tempfile::tempdir().unwrap();
	let temp = &fs::canonicalize(dir.path()).unwrap();
	let root = setup(temp);
	release(&root, "other", "1.0.0", &["fixture"]);
	let crabx = Path::new(env!("CARGO_BIN_EXE_crabx"));
	let output = run(temp, crabx, &["install", "fixture@1.2.3"]);
	assert!(output.status.success(), "{}", stderr(&output));

	// Another crate's binary of the same name, found after resolving or, with --bin, before.
	for args in [
		&["install", "other@1.0.0"][..],
		&["install", "--bin", "fixture", "other@1.0.0"],
	] {
		let output = run(temp, crabx, args);
		assert_eq!(output.status.code(), Some(1));
		assert!(
			stderr(&output).contains(&format!(
				"{} already runs fixture from fixture; delete it",
				temp.join("bin/fixture").display()
			)),
			"{}",
			stderr(&output)
		);
	}
	assert_eq!(recorded(temp, "fixture"), ["--bin=fixture", "fixture@1.2.3"]);
}

/// Record a launcher as 0.2.x did, which names no binary unless `--bin` was passed.
fn legacy(temp: &Path, args: &[&str]) {
	let bin = temp.join("bin");
	fs::create_dir_all(&bin).unwrap();
	let _ = fs::remove_file(bin.join("fixture"));
	std::os::unix::fs::symlink("crabx", bin.join("fixture")).unwrap();
	fs::create_dir_all(records(temp)).unwrap();
	let record = serde_json::json!({ "path": bin.join("fixture"), "args": args });
	fs::write(records(temp).join("fixture.json"), record.to_string()).unwrap();
}

#[test]
fn legacy_launchers_are_replaced_only_when_they_run_the_same_binary() {
	let crabx = Path::new(env!("CARGO_BIN_EXE_crabx"));
	let refused = |temp: &Path, args: &[&str], runs: &str| {
		let output = run(temp, crabx, args);
		assert_eq!(output.status.code(), Some(1), "{}", stderr(&output));
		assert!(
			stderr(&output).contains(&format!("already runs {runs}; delete it")),
			"{}",
			stderr(&output)
		);
	};
	let fresh = || {
		let dir = tempfile::tempdir().unwrap();
		let temp = fs::canonicalize(dir.path()).unwrap();
		let root = setup(&temp);
		(dir, temp, root)
	};

	// `crabx install --bin a fixture` named its launcher fixture, and ran a.
	let (_dir, temp, root) = fresh();
	release(&root, "fixture", "1.2.3", &["fixture", "a"]);
	legacy(&temp, &["--bin", "a", "fixture@1.2.3"]);
	refused(&temp, &["install", "fixture@1.2.3"], "a from fixture");

	// Without --bin, the release's only binary was a; a later release also has fixture.
	let (_dir, temp, root) = fresh();
	release(&root, "fixture", "1.2.3", &["a"]);
	release(&root, "fixture", "1.3.0", &["fixture", "a"]);
	legacy(&temp, &["fixture@1.2.3"]);
	refused(&temp, &["install", "fixture@1.3.0"], "a from fixture");

	// An unpinned one ran the newest cached release its delay allows, not a younger one cached
	// since, whose binary happens to be fixture.
	let (_dir, temp, root) = fresh();
	release(&root, "fixture", "1.2.3", &["a"]);
	release(&root, "fixture", "1.4.0", &["fixture"]);
	let now = std::time::SystemTime::now();
	let day = Duration::from_secs(24 * 3600);
	fs::write(
		root.join("index.json"),
		serde_json::to_vec(&serde_json::json!({
			"etag": null,
			"checked": now,
			"releases": [
				{ "version": "1.4.0", "published": now - Duration::from_secs(3600) },
				{ "version": "1.2.3", "published": now - 3 * day },
			],
		}))
		.unwrap(),
	)
	.unwrap();
	legacy(&temp, &["fixture"]);
	refused(&temp, &["install", "fixture@1.4.0"], "a from fixture");

	// Nor one its own attestation policy refuses: it ran the older attested release.
	let (_dir, temp, root) = fresh();
	release(&root, "fixture", "1.2.3", &["a"]);
	release(&root, "fixture", "1.4.0", &["fixture"]);
	let attested =
		serde_json::json!({ "version": "1.2.3", "bins": ["a"], "source": "GitHub attestations (1) sha256:00" });
	fs::write(root.join("1.2.3/record.json"), attested.to_string()).unwrap();
	// A compiled fallback, which the ratchet admits but --require-attestation refuses.
	let built = serde_json::json!({ "version": "1.4.0", "bins": ["fixture"], "source": "cargo install --locked" });
	fs::write(root.join("1.4.0/record.json"), built.to_string()).unwrap();
	let index = serde_json::json!({
		"etag": null,
		"checked": now,
		"releases": [
			{ "version": "1.4.0", "published": now - 2 * day },
			{ "version": "1.2.3", "published": now - 3 * day },
		],
	});
	fs::write(root.join("index.json"), index.to_string()).unwrap();
	legacy(&temp, &["--require-attestation", "fixture"]);
	refused(&temp, &["install", "fixture@1.4.0"], "a from fixture");

	// Without an index, nothing says which release it ran.
	let (_dir, temp, root) = fresh();
	release(&root, "fixture", "1.4.0", &["fixture"]);
	legacy(&temp, &["fixture"]);
	fs::remove_file(root.join("index.json")).unwrap();
	refused(
		&temp,
		&["install", "fixture@1.4.0"],
		"a binary of fixture that crabx can't tell",
	);

	// One that nothing cached explains is unknown too.
	let (_dir, temp, _root) = fresh();
	legacy(&temp, &["--require-attestation", "fixture@9.9.9"]);
	refused(
		&temp,
		&["install", "fixture@1.2.3"],
		"a binary of fixture that crabx can't tell",
	);

	// One that runs the same binary is upgraded, and pinned to it, as is an unpinned one.
	let (_dir, temp, _root) = fresh();
	legacy(&temp, &["fixture@1.2.3"]);
	let output = run(&temp, crabx, &["install", "fixture@1.2.3"]);
	assert!(output.status.success(), "{}", stderr(&output));
	fs::remove_file(records(&temp).join("fixture.json")).unwrap();
	legacy(&temp, &["fixture"]);
	let output = run(&temp, crabx, &["install", "fixture@1.2.3"]);
	assert!(output.status.success(), "{}", stderr(&output));
	assert_eq!(recorded(&temp, "fixture"), ["--bin=fixture", "fixture@1.2.3"]);
}

#[test]
fn install_several_then_list_and_uninstall() {
	let dir = tempfile::tempdir().unwrap();
	let temp = &fs::canonicalize(dir.path()).unwrap();
	let root = setup(temp);
	release(&root, "second", "1.0.0", &["second"]);
	let crabx = Path::new(env!("CARGO_BIN_EXE_crabx"));
	let bin = temp.join("bin");
	let list = || {
		let output = run(temp, crabx, &["list"]);
		assert!(output.status.success(), "{}", stderr(&output));
		String::from_utf8(output.stdout).unwrap()
	};

	// A malformed crate anywhere installs nothing.
	let output = run(temp, crabx, &["install", "fixture@1.2.3", "Bad!"]);
	assert_eq!(output.status.code(), Some(1));
	assert!(
		stderr(&output).contains("invalid crates.io crate name"),
		"{}",
		stderr(&output)
	);
	assert!(!bin.join("fixture").exists());

	// Each crate gets a launcher that records the options they share.
	let output = run(
		temp,
		crabx,
		&[
			"install",
			"--no-build",
			"--minimum-release-age",
			"0s",
			"second@1.0.0",
			"fixture@1.2.3",
		],
	);
	assert!(output.status.success(), "{}", stderr(&output));
	assert_eq!(
		recorded(temp, "fixture"),
		[
			"--bin=fixture",
			"--no-build",
			"--minimum-release-age",
			"0s",
			"fixture@1.2.3"
		]
	);
	assert_eq!(
		recorded(temp, "second"),
		[
			"--bin=second",
			"--no-build",
			"--minimum-release-age",
			"0s",
			"second@1.0.0"
		]
	);
	assert_eq!(run(temp, &bin.join("second"), &[]).status.code(), Some(37));
	assert_eq!(
		list(),
		format!(
			"fixture  {}  crabx --bin=fixture --no-build --minimum-release-age 0s fixture@1.2.3\n\
			 second  {}  crabx --bin=second --no-build --minimum-release-age 0s second@1.0.0\n",
			bin.join("fixture").display(),
			bin.join("second").display()
		)
	);

	// The first crate that fails stops the rest.
	fs::remove_file(bin.join("second")).unwrap();
	let output = run(temp, crabx, &["install", "fixture@9.9.9", "second@1.0.0"]);
	assert_eq!(output.status.code(), Some(1));
	assert!(!bin.join("second").exists());
	assert!(list().contains("second@1.0.0  (missing;"), "{}", list());
	// Launchers installed before a failure still get the PATH hint.
	let output = run(temp, crabx, &["install", "second@1.0.0", "fixture@9.9.9"]);
	assert_eq!(output.status.code(), Some(1));
	assert!(
		stderr(&output).contains(&format!("add {} to PATH", bin.display())),
		"{}",
		stderr(&output)
	);
	fs::remove_file(bin.join("second")).unwrap();

	// An unknown name uninstalls nothing.
	let output = run(temp, crabx, &["uninstall", "fixture", "unknown"]);
	assert_eq!(output.status.code(), Some(1));
	assert!(
		stderr(&output).contains("no launcher is named \"unknown\""),
		"{}",
		stderr(&output)
	);
	assert!(bin.join("fixture").exists());

	// A launcher's file goes, and a missing one's stale record.
	let output = run(temp, crabx, &["uninstall", "Fixture", "second"]);
	assert!(output.status.success(), "{}", stderr(&output));
	assert!(!bin.join("fixture").exists());
	assert!(bin.join("crabx").exists());
	assert_eq!(list(), "");

	// A file that replaced a launcher stays.
	let output = run(temp, crabx, &["install", "second@1.0.0"]);
	assert!(output.status.success(), "{}", stderr(&output));
	fs::remove_file(bin.join("second")).unwrap();
	fs::write(bin.join("second"), "another program").unwrap();
	assert!(list().contains("(replaced by another file;"), "{}", list());
	let output = run(temp, crabx, &["uninstall", "second"]);
	assert!(output.status.success(), "{}", stderr(&output));
	assert_eq!(fs::read(bin.join("second")).unwrap(), b"another program");
	assert_eq!(list(), "");

	// They are crabx's own commands, with help, unless named with a version.
	for command in ["list", "uninstall"] {
		let output = run(temp, crabx, &[command, "--help"]);
		assert!(output.status.success(), "{}", stderr(&output));
		assert!(
			String::from_utf8_lossy(&output.stdout).contains(&format!("{command}@VERSION")),
			"{output:?}"
		);
		let output = run(temp, crabx, &["--bin", "x", command]);
		assert!(
			stderr(&output).contains(&format!("can't come before {command}")),
			"{}",
			stderr(&output)
		);
	}
	assert!(!run(temp, crabx, &["uninstall"]).status.success());
	assert!(!run(temp, crabx, &["list", "extra"]).status.success());
}

#[test]
fn install_notes_an_age_the_launcher_wont_keep() {
	let dir = tempfile::tempdir().unwrap();
	let temp = &fs::canonicalize(dir.path()).unwrap();
	let root = setup(temp);
	let now = std::time::SystemTime::now();
	// Checked just now, so no background update starts.
	let index = serde_json::json!({
		"etag": null,
		"checked": now,
		"releases": [{ "version": "1.2.3", "published": now - Duration::from_secs(3600) }],
	});
	fs::write(root.join("index.json"), index.to_string()).unwrap();
	let install = |age: Option<&str>, args: &[&str]| {
		let mut command = Command::new(env!("CARGO_BIN_EXE_crabx"));
		command
			.arg("install")
			.args(args)
			.env("HOME", temp)
			.env("XDG_CACHE_HOME", cache(temp))
			.env("XDG_STATE_HOME", temp.join("state"))
			.env("CRABX_INSTALL_DIR", temp.join("bin"))
			.env("PATH", "")
			.env("HTTPS_PROXY", "http://127.0.0.1:1")
			.env_remove("CRABX_REFRESH")
			.env_remove("CRABX_MINIMUM_RELEASE_AGE");
		if let Some(age) = age {
			command.env("CRABX_MINIMUM_RELEASE_AGE", age);
		}
		let output = command.output().unwrap();
		assert!(output.status.success(), "{}", stderr(&output));
		stderr(&output)
	};
	let note = "the launcher keeps no environment variables";
	let output = install(Some("0s"), &["fixture"]);
	assert!(
		output.contains(&format!(
			"CRABX_MINIMUM_RELEASE_AGE=0s chose fixture@1.2.3, which is younger than the default 1d; {note}"
		)),
		"{output}"
	);
	assert!(
		output.contains("repeat this install with fixture@1.2.3 as the crate, or add --minimum-release-age 0s."),
		"{output}"
	);
	// The flag is recorded, and a pin ignores the delay.
	assert!(!install(None, &["--minimum-release-age", "0s", "fixture"]).contains(note));
	assert!(!install(Some("0s"), &["fixture@1.2.3"]).contains(note));
	// A release past the default delay runs either way.
	let index = serde_json::json!({
		"etag": null,
		"checked": now,
		"releases": [{ "version": "1.2.3", "published": now - Duration::from_secs(3 * 24 * 3600) }],
	});
	fs::write(root.join("index.json"), index.to_string()).unwrap();
	assert!(!install(Some("1h"), &["fixture"]).contains(note));
}
