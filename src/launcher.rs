use crate::{cache, cli, index, install, network};
use anyhow::{Context, Result, bail, ensure};
use binstalk_bins as bins;
use clap::{CommandFactory, FromArgMatches, Parser};
use serde::{Deserialize, Serialize};
use std::{
	ffi::OsString,
	fs,
	io::{self, Write},
	path::{Path, PathBuf},
};

/// Marks the background refresh crabx starts, which can start under a launcher's name: Windows
/// launchers are links to crabx.exe, and macOS reports a symlink's own path as the executable.
pub const REFRESH: &str = "CRABX_REFRESH";

const EXE: &str = std::env::consts::EXE_SUFFIX;

/// A launcher `crabx install` put on PATH, recorded under its name.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Launcher {
	/// The launcher's file.
	path: PathBuf,
	/// crabx's options, then the `CRATE[@VERSION]` the launcher runs.
	args: Vec<String>,
	/// On Windows, the SHA-256 of the crabx.exe the launcher links to, which tells it apart from a
	/// program installed over it later. While a relink is under way, the old and new ones.
	#[serde(default, skip_serializing_if = "Vec::is_empty")]
	sha256: Vec<String>,
}

/// What a launcher's path holds.
#[derive(PartialEq)]
enum Found {
	Missing,
	Launcher,
	Other,
}

/// The launcher crabx was started as, or None when it was started as crabx.
pub fn name() -> Result<Option<String>> {
	let Some(arg0) = std::env::args_os().next() else {
		return Ok(None);
	};
	let path = Path::new(&arg0);
	// Windows names are case-insensitive, so `CRABX.EXE` is crabx too.
	let name = match path.extension() {
		Some(extension) if cfg!(windows) && extension.eq_ignore_ascii_case("exe") => path.file_stem(),
		_ => path.file_name(),
	}
	.unwrap_or_default();
	if name.eq_ignore_ascii_case("crabx") {
		return Ok(None);
	}
	let name = name
		.to_str()
		.with_context(|| format!("crabx was started under the non-UTF-8 name {name:?}"))?;
	Ok(Some(name.to_ascii_lowercase()))
}

/// The crabx arguments that run the launcher `name`, passing `args` to its crate.
pub fn args(name: &str, args: impl Iterator<Item = OsString>) -> Result<cli::Args> {
	let launcher = if valid(name) { Launcher::load(name)? } else { None }.with_context(|| {
		format!(
			"crabx was started as {name:?}, which is no launcher `crabx install` recorded; run crabx as crabx, or install a crate's launcher with `crabx install CRATE`"
		)
	})?;
	let argv = std::iter::once("crabx".into())
		.chain(launcher.args.into_iter().map(OsString::from))
		.chain(args);
	Ok(cli::Args::try_parse_from(argv)?)
}

/// Run `crabx install [OPTIONS] [CRATE[@VERSION]]...`, given the arguments after `install`.
pub fn install(args: Vec<OsString>) -> Result<()> {
	let dir = directory()?;
	if args.is_empty() {
		return install_only_self(&dir);
	}
	let command = cli::Args::command()
		.override_usage("crabx install [OPTIONS] [CRATE[@VERSION]]...")
		.about("Put crabx on PATH, and with crates, a launcher for each that runs it through crabx.")
		.mut_arg("command", |arg| {
			arg.help("crates.io crates, each optionally pinned, installed in order until one fails.")
		});
	let parsed = cli::Args::from_arg_matches(
		&command.get_matches_from(std::iter::once(OsString::from("crabx install")).chain(args.iter().cloned())),
	)?;
	let args = args
		.into_iter()
		.map(|arg| {
			arg.into_string()
				.ok()
				.context("crabx install's arguments must be UTF-8")
		})
		.collect::<Result<Vec<_>>>()?;
	// The crates are the arguments' tail; every launcher records the options before them.
	let (options, crates) = args.split_at(args.len() - parsed.command.len());
	ensure!(
		parsed.bin.is_none() || crates.len() == 1,
		"--bin names one crate's binary; install a crate with --bin on its own"
	);
	// Every crate is checked before any installs, so a typo or a misplaced option installs nothing.
	let specs = crates
		.iter()
		.map(|krate| {
			ensure!(
				!krate.starts_with('-'),
				"crabx install takes its options before the crates, so {krate:?} can't follow one; the launcher passes the arguments it is started with to the crate"
			);
			let spec = cli::Spec::parse(krate)?;
			// crabx as a crate is the crabx that runs, which takes no version or options.
			let own = spec.name.eq_ignore_ascii_case("crabx");
			ensure!(
				!own || (spec.version.is_none() && options.is_empty()),
				"crabx as a crate to install takes no version or options: it puts this crabx on PATH, so install crabx apart from other crates, install another version with `npx @kixel/crabx@VERSION install`, or run one with `crabx crabx@VERSION`"
			);
			Ok((!own).then_some(spec))
		})
		.collect::<Result<Vec<_>>>()?;
	for (index, (krate, spec)) in crates.iter().zip(&specs).enumerate() {
		match spec {
			Some(spec) => install_crate(&dir, &parsed, options, krate, spec)?,
			None => install_only_self(&dir)?,
		}
		// Once the first launcher exists, so an interrupted or failed later crate still leaves it usable.
		if index == 0 && spec.is_some() {
			on_path(&dir)?;
		}
	}
	Ok(())
}

/// Put this crabx in `dir`, as bare `crabx install` does.
fn install_only_self(dir: &Path) -> Result<()> {
	let _lock = Launcher::lock()?;
	install_self(dir)?;
	on_path(dir)
}

/// Put a launcher in `dir` that runs `krate`, parsed as `spec`, with crabx's `options`.
fn install_crate(dir: &Path, parsed: &cli::Args, options: &[String], krate: &str, spec: &cli::Spec) -> Result<()> {
	// With --bin the launcher's name is known now, so a conflict fails before a long --build. Checked
	// under the lock, so a concurrent relink can't pair a new link with its old digest; released
	// before resolving.
	if let Some(bin) = &parsed.bin {
		let name = launcher_name(bin)?;
		let path = dir.join(format!("{name}{EXE}"));
		Launcher::lock().and_then(|_lock| check(dir, &name, &path, &spec.name, bin))?;
	}
	// A typo, a crate with no usable release, or an ambiguous binary fails now, not on the first run.
	let age = parsed.minimum_release_age()?;
	parsed.no_build()?;
	let cache = cache::Cache::new(spec, parsed.mode())?;
	// Whether CRABX_MINIMUM_RELEASE_AGE, which the launcher won't keep, allowed a release younger than
	// the default, as the index that chose it records.
	let mut young = false;
	let record = match &spec.version {
		Some(version) => network::runtime()?.block_on(install::resolve(&cache, &spec.name, version, parsed))?,
		None => {
			let now = std::time::SystemTime::now();
			let run = network::unpinned(&cache, &spec.name, parsed, age, now)?;
			// Read before the refresh starts, which can rewrite the index.
			if let Ok(record) = &run.record
				&& parsed.minimum_release_age.is_none()
				&& age != index::MinimumAge::DEFAULT
				&& let Some(index) = index::Index::load(&cache)?
			{
				young = index.younger(&record.version, index::MinimumAge::DEFAULT, now);
			}
			// As an unpinned run does, so a stale cached index recovers instead of failing every install.
			if run.refresh
				&& let Err(error) = network::spawn_refresh(spec, parsed, age)
			{
				eprintln!("crabx: could not start background update: {error:#}");
			}
			run.record?
		}
	};
	let resolved = record.binary(parsed.bin.as_deref(), &spec.name)?;
	let bin = resolved
		.strip_suffix(EXE)
		.with_context(|| format!("binary {resolved:?} lacks the {EXE:?} suffix"))?;
	// Named after the binary, so `rg` runs ripgrep's `rg` and a crate's other binaries get their own.
	let name = launcher_name(bin)?;
	let path = dir.join(format!("{name}{EXE}"));
	cache.ratchet.admit(&record, parsed.require_attestation)?;
	{
		// One install at a time, so each record names the file its launcher holds. Taken only after
		// resolving, so a build script that runs `crabx install` can't wait on its own parent.
		let _lock = Launcher::lock()?;
		check(dir, &name, &path, &spec.name, bin)?;
		install_self(dir)?;
		// Read after install_self, whose relink changes a Windows launcher's digest.
		let sha256 = Launcher::load(&name)?
			.filter(|recorded| same_file(&recorded.path, &path))
			.map(|recorded| recorded.sha256)
			.unwrap_or_default();
		let mut args = options.to_vec();
		if parsed.bin.is_none() {
			// Pinned to the binary resolved now, so a later release adding or renaming a binary can't
			// change what this launcher runs. First, as options precede the crate.
			// One token, so a name that starts with hyphens stays the option's value.
			args.insert(0, format!("--bin={bin}"));
		}
		args.push(krate.to_owned());
		let mut launcher = Launcher {
			// Resolved, so a later install finds it through any alias, even once this one is gone.
			path: fs::canonicalize(dir)?.join(path.file_name().context("a launcher has no name")?),
			args,
			sha256,
		};
		link(dir, &name, &mut launcher)?;
		eprintln!(
			"crabx install: installed {}, which runs {bin} from {krate} through crabx",
			launcher.path.display()
		);
	}
	if young {
		let (name, version, default) = (&spec.name, &record.version, index::MinimumAge::DEFAULT);
		// In words, not a command to paste, since no one quoting suits every shell.
		eprintln!(
			"crabx install: CRABX_MINIMUM_RELEASE_AGE={age} chose {name}@{version}, which is younger than the default \
			 {default}; the launcher keeps no environment variables, so a run without it skips releases that young. To \
			 keep it, repeat this install with {name}@{version} as the crate, or add --minimum-release-age {age}."
		);
	}
	Ok(())
}

/// Print every launcher `crabx install` recorded, by name, with its file and the crabx arguments it
/// runs, noting one whose file is gone or holds something else.
pub fn list() -> Result<()> {
	// Held so a concurrent install or uninstall can't change a record mid-read.
	let _lock = Launcher::lock()?;
	let mut launchers = Launcher::all()?;
	launchers.sort_by(|(a, _), (b, _)| a.cmp(b));
	let mut out = io::stdout().lock();
	for (name, launcher) in launchers {
		let status = match launcher.found()? {
			Found::Launcher => "",
			Found::Missing => "  (missing; uninstall it to forget it)",
			Found::Other => "  (replaced by another file; uninstall it to forget it)",
		};
		writeln!(
			out,
			"{name}  {}  crabx {}{status}",
			launcher.path.display(),
			launcher.args.iter().map(|arg| quote(arg)).collect::<Vec<_>>().join(" ")
		)?;
	}
	Ok(())
}

/// Delete each named launcher and its record, leaving any file at its path that isn't crabx's.
pub fn uninstall(names: Vec<String>) -> Result<()> {
	let _lock = Launcher::lock()?;
	// Every name is checked before any is removed, so a typo uninstalls nothing.
	let launchers = names
		.iter()
		.map(|name| {
			let lower = name.to_ascii_lowercase();
			// The recorded name, else the Windows file name `crabx list` shows, `.exe` and all.
			for name in [
				Some(lower.as_str()),
				lower.strip_suffix(EXE).filter(|_| !EXE.is_empty()),
			]
			.into_iter()
			.flatten()
			{
				if valid(name)
					&& let Some(launcher) = Launcher::load(name)?
				{
					return Ok((name.to_owned(), launcher));
				}
			}
			bail!("no launcher is named {name:?}; `crabx list` shows those crabx installed")
		})
		.collect::<Result<Vec<_>>>()?;
	for (name, launcher) in launchers {
		match launcher.found()? {
			Found::Launcher => {
				#[cfg(unix)]
				fs::remove_file(&launcher.path).with_context(|| format!("delete {}", launcher.path.display()))?;
				// A running launcher can't be deleted, but can move aside for the next install's sweep.
				#[cfg(windows)]
				drop(retire(&launcher.path)?);
				eprintln!("crabx uninstall: deleted {}", launcher.path.display());
			}
			Found::Missing => eprintln!(
				"crabx uninstall: {} was already deleted; forgetting it",
				launcher.path.display()
			),
			Found::Other => eprintln!(
				"crabx uninstall: {} is no longer crabx's launcher, so it stays; forgetting it",
				launcher.path.display()
			),
		}
		Launcher::forget(&name)?;
	}
	Ok(())
}

/// `arg` as a shell word: unchanged when plain, else single-quoted.
fn quote(arg: &str) -> std::borrow::Cow<'_, str> {
	let plain = |c: char| c.is_ascii_alphanumeric() || "@%+=:,./_-".contains(c);
	if !arg.is_empty() && arg.chars().all(plain) {
		return arg.into();
	}
	// PowerShell doubles a single quote inside one; POSIX shells close, escape, and reopen.
	let escaped = if cfg!(windows) { "''" } else { r"'\''" };
	format!("'{}'", arg.replace('\'', escaped)).into()
}

/// Whether `name` can be a launcher's name: a binary's file name, which `args` can look up again.
fn valid(name: &str) -> bool {
	cache::valid_binary(name) && bins::is_valid_bin_name(name)
}

/// The launcher name for the binary `bin`, lowercase as `name` reports it.
fn launcher_name(bin: &str) -> Result<String> {
	ensure!(valid(bin), "{bin:?} is not a usable binary name for a launcher");
	let name = bin.to_ascii_lowercase();
	ensure!(
		name != "crabx",
		"crabx is the runner's own name; a launcher can't be named crabx, so a binary named {bin:?} can't be installed"
	);
	Ok(name)
}

/// Fail if installing the launcher `name` at `path`, to run `bin` from `krate`, would replace
/// another launcher, one that runs something else, or a file crabx doesn't own.
fn check(dir: &Path, name: &str, path: &Path, krate: &str, bin: &str) -> Result<()> {
	let existing = Launcher::load(name)?;
	if let Some(existing) = &existing
		&& !same_file(&existing.path, path)
		&& existing.found()? == Found::Launcher
	{
		bail!(
			"{name} already has a launcher at {}; delete it to install {name} into {}",
			existing.path.display(),
			dir.display()
		);
	}
	let recorded = existing.as_ref().filter(|existing| same_file(&existing.path, path));
	let found = found(path, recorded)?;
	ensure!(
		found != Found::Other,
		"{} exists and is not crabx's launcher; delete it, or set CRABX_INSTALL_DIR to install elsewhere",
		path.display()
	);
	if let Some(recorded) = recorded.filter(|_| found == Found::Launcher) {
		let runs = recorded.runs(name)?;
		ensure!(
			same_crate(&runs.krate, krate) && runs.bin.as_deref() == Some(bin),
			"{} already runs {}; delete it to install {bin} from {krate} there",
			recorded.path.display(),
			runs.describe()
		);
	}
	Ok(())
}

/// The cached release a run of `spec` with `args` executes: the pinned one, else the newest the
/// cached index allows at the delay, as `network::unpinned` chooses, and either way one the
/// attestation policy admits.
fn ran(cache: &cache::Cache, spec: &cli::Spec, args: &cli::Args) -> Result<Option<cache::Record>> {
	let eligible = |record: &cache::Record| install::usable(cache, record, args);
	if let Some(version) = &spec.version {
		return Ok(match cache.load(version) {
			Ok(Some(record)) if eligible(&record)? => Some(record),
			_ => None,
		});
	}
	let Some(index) = index::Index::load(cache)? else {
		return Ok(None);
	};
	let age = args.minimum_release_age()?;
	let mut installed = cache.installed()?;
	// An older attested release beats a newer one the ratchet refuses, as in a run.
	while let Some(version) = index.choose(&installed, age, std::time::SystemTime::now())?.installed {
		match cache.load(&version) {
			Ok(Some(record)) if eligible(&record)? => return Ok(Some(record)),
			_ => installed.remove(&version),
		};
	}
	Ok(None)
}

/// Whether two names are one crate, as crates.io sees them: case and `-` against `_` don't matter.
fn same_crate(a: &str, b: &str) -> bool {
	let normal = |name: &str| name.to_ascii_lowercase().replace('_', "-");
	normal(a) == normal(b)
}

/// What a recorded launcher runs.
struct Runs {
	krate: String,
	/// The binary, or None when the record names none and no cached release says which it ran.
	bin: Option<String>,
}

impl Runs {
	fn describe(&self) -> String {
		match &self.bin {
			Some(bin) => format!("{bin} from {}", self.krate),
			None => format!("a binary of {} that crabx can't tell", self.krate),
		}
	}
}

/// Whether two paths name the same directory, such as through a different case on NTFS or a symlink.
fn same_dir(a: &Path, b: &Path) -> bool {
	a == b || fs::canonicalize(a).is_ok_and(|a| fs::canonicalize(b).is_ok_and(|b| a == b))
}

/// Whether two paths name the same file in the same directory, even when the file is missing.
fn same_file(a: &Path, b: &Path) -> bool {
	a.file_name() == b.file_name() && a.parent().zip(b.parent()).is_some_and(|(a, b)| same_dir(a, b))
}

/// `CRABX_INSTALL_DIR`, else `~/.local/bin`, as install.sh and install.ps1 use.
fn directory() -> Result<PathBuf> {
	let dir = match std::env::var_os("CRABX_INSTALL_DIR").filter(|dir| !dir.is_empty()) {
		Some(dir) => PathBuf::from(dir),
		None => directories::BaseDirs::new()
			.context("cannot find the user's home directory; set CRABX_INSTALL_DIR")?
			.home_dir()
			.join(".local")
			.join("bin"),
	};
	// Launchers are recorded by path, so a relative directory must not depend on the working directory.
	Ok(std::path::absolute(dir)?)
}

/// Where launcher records live: the state directory on Linux, local data elsewhere.
fn records() -> Result<PathBuf> {
	let base = directories::BaseDirs::new().context("cannot find the user's home directory")?;
	Ok(base
		.state_dir()
		.unwrap_or(base.data_local_dir())
		.join("crabx")
		.join("launchers"))
}

impl Launcher {
	fn record(name: &str) -> Result<PathBuf> {
		Ok(records()?.join(format!("{name}.json")))
	}

	fn load(name: &str) -> Result<Option<Self>> {
		let path = Self::record(name)?;
		let file = match fs::File::open(&path) {
			Ok(file) => file,
			Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
			Err(error) => return Err(error).with_context(|| format!("read {}", path.display())),
		};
		let launcher: Self = serde_json::from_reader(file)
			.with_context(|| format!("corrupt launcher record {}; delete it and reinstall", path.display()))?;
		Ok(Some(launcher))
	}

	/// Every recorded launcher, by name.
	fn all() -> Result<Vec<(String, Self)>> {
		let dir = records()?;
		let entries = match fs::read_dir(&dir) {
			Ok(entries) => entries,
			Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Vec::new()),
			Err(error) => return Err(error).with_context(|| format!("read {}", dir.display())),
		};
		let mut launchers = Vec::new();
		for entry in entries {
			let file = entry?.file_name();
			// Skips an interrupted write's temporary file.
			if let Some(name) = file.to_str().and_then(|file| file.strip_suffix(".json")) {
				let launcher = Self::load(name)?.with_context(|| format!("{name}'s launcher record vanished"))?;
				launchers.push((name.to_owned(), launcher));
			}
		}
		Ok(launchers)
	}

	fn save(&self, name: &str) -> Result<()> {
		cache::atomic(&Self::record(name)?, &serde_json::to_vec_pretty(self)?)
	}

	fn forget(name: &str) -> Result<()> {
		let path = Self::record(name)?;
		match fs::remove_file(&path) {
			Err(error) if error.kind() != io::ErrorKind::NotFound => {
				Err(error).with_context(|| format!("delete {}", path.display()))
			}
			_ => Ok(()),
		}
	}

	fn found(&self) -> Result<Found> {
		found(&self.path, Some(self))
	}

	/// The crate and binary this launcher runs, as a run of it resolves them. A launcher an earlier
	/// crabx recorded may name no binary, so then the release it runs, if cached, decides.
	fn runs(&self, name: &str) -> Result<Runs> {
		let record = Self::record(name)?;
		let args = cli::Args::try_parse_from(std::iter::once("crabx").chain(self.args.iter().map(String::as_str)))
			.with_context(|| {
				format!(
					"corrupt launcher record {}; delete it and the launcher, and reinstall",
					record.display()
				)
			})?;
		let spec = args
			.command
			.first()
			.and_then(|arg| arg.to_str())
			.context("a launcher record names no crate")
			.and_then(cli::Spec::parse)
			.with_context(|| {
				format!(
					"corrupt launcher record {}; delete it and the launcher, and reinstall",
					record.display()
				)
			})?;
		let bin = match &args.bin {
			Some(bin) => Some(bin.clone()),
			None => {
				let cache = cache::Cache::new(&spec, args.mode())?;
				// The release a run executes, else nothing says what it ran. An unusable cache entry
				// counts as nothing too.
				ran(&cache, &spec, &args)?.and_then(|record| {
					let bin = record.binary(None, &spec.name).ok()?;
					bin.strip_suffix(EXE).map(str::to_owned)
				})
			}
		};
		Ok(Runs { krate: spec.name, bin })
	}

	/// The lock every install holds while it changes launchers and their records.
	fn lock() -> Result<fs::File> {
		let dir = records()?;
		fs::create_dir_all(&dir).with_context(|| format!("create {}", dir.display()))?;
		let file = fs::File::options()
			.create(true)
			.truncate(false)
			.write(true)
			.open(dir.join("lock"))?;
		file.lock()?;
		Ok(file)
	}
}

/// What `path` holds, given the record naming it. A Unix launcher is a symlink to `crabx` beside
/// it. A Windows one is a hard link that a replaced crabx.exe no longer shares, so it is the file
/// whose SHA-256 its record holds.
fn found(path: &Path, record: Option<&Launcher>) -> Result<Found> {
	let metadata = match fs::symlink_metadata(path) {
		Ok(metadata) => metadata,
		Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Found::Missing),
		Err(error) => return Err(error).with_context(|| format!("inspect {}", path.display())),
	};
	let launcher = if cfg!(unix) {
		metadata.is_symlink() && fs::read_link(path)? == Path::new("crabx")
	} else {
		match record.filter(|record| !record.sha256.is_empty()) {
			Some(record) => metadata.is_file() && record.sha256.contains(&sha256(path)?),
			None => false,
		}
	};
	Ok(if launcher { Found::Launcher } else { Found::Other })
}

fn sha256(path: &Path) -> Result<String> {
	use sha2::Digest;
	use std::io::Read;
	let mut file = fs::File::open(path).with_context(|| format!("read {}", path.display()))?;
	let mut hasher = sha2::Sha256::new();
	let mut buffer = vec![0; 1 << 16];
	loop {
		match file.read(&mut buffer)? {
			0 => break,
			read => hasher.update(&buffer[..read]),
		}
	}
	Ok(hasher.finalize().iter().map(|byte| format!("{byte:02x}")).collect())
}

/// Put this crabx in `dir`, then bring every launcher there up to date with it.
fn install_self(dir: &Path) -> Result<()> {
	fs::create_dir_all(dir).with_context(|| format!("create {}", dir.display()))?;
	#[cfg(windows)]
	sweep(dir)?;
	let target = dir.join(format!("crabx{EXE}"));
	let exe = std::env::current_exe()?;
	if fs::canonicalize(&exe)? != fs::canonicalize(&target).unwrap_or_default() {
		// npx's copy is temporary, so a launcher can't link to it.
		let copy = tempfile::Builder::new()
			.prefix(".crabx-")
			.make_in(dir, |path| fs::copy(&exe, path))
			.with_context(|| format!("copy crabx into {}", dir.display()))?;
		replace(copy, &target)?;
		eprintln!("crabx install: installed {}", target.display());
	}
	for (name, mut launcher) in Launcher::all()? {
		if !launcher.path.parent().is_some_and(|parent| same_dir(parent, dir)) {
			continue;
		}
		match launcher.found()? {
			// Deleting a launcher uninstalls it.
			Found::Missing => Launcher::forget(&name)?,
			// A Windows launcher is a link to the crabx.exe it was made from.
			Found::Launcher if cfg!(windows) => link(dir, &name, &mut launcher)?,
			Found::Launcher => {}
			Found::Other => {
				eprintln!(
					"crabx install: {} is no longer crabx's launcher; forgetting it",
					launcher.path.display()
				);
				Launcher::forget(&name)?;
			}
		}
	}
	Ok(())
}

/// Point `launcher` at the crabx in `dir`, recording it as `name` first: a record whose launcher
/// is missing counts as uninstalled.
fn link(dir: &Path, name: &str, launcher: &mut Launcher) -> Result<()> {
	#[cfg(unix)]
	let link = |temp: &Path| std::os::unix::fs::symlink("crabx", temp);
	// A hard link starts no shell, as a script would, so Ctrl-C asks nothing.
	#[cfg(windows)]
	let link = |temp: &Path| fs::hard_link(dir.join("crabx.exe"), temp);
	let temp = tempfile::Builder::new()
		.prefix(".crabx-")
		.make_in(dir, link)
		.with_context(|| format!("link {} to crabx", launcher.path.display()))?;
	if cfg!(unix) {
		launcher.save(name)?;
		return replace(temp, &launcher.path);
	}
	// The link's own digest, whichever crabx.exe it caught. The record recognizes the old one
	// too until the link replaces it, so an interrupted relink leaves either file recognized.
	let digest = sha256(temp.path())?;
	if !launcher.sha256.contains(&digest) {
		launcher.sha256.push(digest.clone());
	}
	launcher.save(name)?;
	replace(temp, &launcher.path)?;
	launcher.sha256 = vec![digest];
	launcher.save(name)
}

/// Rename `file` over `target`, so a running crabx keeps its old file.
fn replace<F>(file: tempfile::NamedTempFile<F>, target: &Path) -> Result<()> {
	#[cfg(windows)]
	if fs::symlink_metadata(target).is_ok() {
		// Windows can't replace a running program, but can rename it out of the way.
		let old = retire(target)?;
		if let Err(error) = file.persist(target) {
			old.persist(target).map_err(|error| error.error)?;
			return Err(error.error).with_context(|| format!("write {}", target.display()));
		}
		// Dropping deletes it; one still running stays for the next install's sweep.
		return Ok(());
	}
	file.persist(target)
		.map_err(|error| error.error)
		.with_context(|| format!("write {}", target.display()))?;
	Ok(())
}

/// Move `target` into `OLD`; dropping the result deletes it, unless it is still running.
#[cfg(windows)]
fn retire(target: &Path) -> Result<tempfile::TempPath> {
	let old = target.parent().context("a launcher has no directory")?.join(OLD);
	fs::create_dir_all(&old).with_context(|| format!("create {}", old.display()))?;
	Ok(tempfile::Builder::new()
		.prefix(RETIRED)
		.make_in(&old, |path| fs::rename(target, path))
		.with_context(|| format!("move {} aside", target.display()))?
		.into_temp_path())
}

/// The directory, inside the install directory so a rename stays on its volume, where Windows
/// installs move replaced programs aside.
#[cfg(windows)]
const OLD: &str = ".crabx-old";

/// The prefix of each program moved aside, so the sweep deletes only those and never a user's file.
#[cfg(windows)]
const RETIRED: &str = "crabx-retired-";

/// Delete the programs earlier installs moved aside, except those still running.
#[cfg(windows)]
fn sweep(dir: &Path) -> Result<()> {
	let old = dir.join(OLD);
	match fs::symlink_metadata(&old) {
		Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(()),
		Err(error) => return Err(error).with_context(|| format!("read {}", old.display())),
		// A link or junction could point at a user's files; only a plain directory is crabx's.
		Ok(meta) if !meta.is_dir() || meta.file_type().is_symlink() || is_reparse(&meta) => {
			anyhow::bail!("{} is not crabx's directory; move it out of the way", old.display())
		}
		Ok(_) => {}
	}
	let entries = fs::read_dir(&old).with_context(|| format!("read {}", old.display()))?;
	for entry in entries {
		let entry = entry?;
		if !entry.file_name().to_string_lossy().starts_with(RETIRED) {
			continue;
		}
		// A program still running can't be deleted; a later install retries.
		let _ = fs::remove_file(entry.path());
	}
	Ok(())
}

/// Whether `meta` is a reparse point, such as a junction, which `is_symlink` doesn't report.
#[cfg(windows)]
fn is_reparse(meta: &fs::Metadata) -> bool {
	use std::os::windows::fs::MetadataExt;
	const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;
	meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0
}

/// Say how to put `dir` on PATH, or on Windows, add it to the user's `Path`, as the installers do.
fn on_path(dir: &Path) -> Result<()> {
	#[cfg(unix)]
	if !std::env::var_os("PATH").is_some_and(|path| std::env::split_paths(&path).any(|entry| entry == dir)) {
		eprintln!(
			"crabx install: add {} to PATH to run crabx and the crates it installs",
			dir.display()
		);
	}
	#[cfg(windows)]
	{
		// As install.ps1 does: the registry's raw value keeps entries such as %JAVA_HOME%\bin
		// expandable, and setting a user variable through .NET tells running programs, such as
		// Explorer, that the environment changed.
		const SCRIPT: &str = "$ErrorActionPreference = 'Stop'
$dir = $env:CRABX_PATH_DIR
$key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
$path = $key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
if (($path -split ';') -notcontains $dir) {
	$kind = if ($path) { $key.GetValueKind('Path') } else { [Microsoft.Win32.RegistryValueKind]::ExpandString }
	$key.SetValue('Path', ((@($path, $dir) | Where-Object { $_ }) -join ';'), $kind)
	[Environment]::SetEnvironmentVariable('CRABX_PATH_CHANGED', '1', 'User')
	[Environment]::SetEnvironmentVariable('CRABX_PATH_CHANGED', $null, 'User')
	'added'
}";
		let output = std::process::Command::new("powershell")
			.args(["-NoProfile", "-NonInteractive", "-Command", SCRIPT])
			.env("CRABX_PATH_DIR", dir)
			.stdin(std::process::Stdio::null())
			.stderr(std::process::Stdio::inherit())
			.output()
			.context("run PowerShell to add crabx's directory to your Path")?;
		ensure!(output.status.success(), "could not add {} to your Path", dir.display());
		if output.stdout.starts_with(b"added") {
			eprintln!(
				"crabx install: added {} to your Path; new terminals will find crabx and the crates it installs",
				dir.display()
			);
		}
	}
	Ok(())
}

#[cfg(test)]
mod tests {
	#[test]
	fn quote_keeps_plain_words_and_quotes_the_rest() {
		assert_eq!(super::quote("--bin=moq-relay"), "--bin=moq-relay");
		assert_eq!(super::quote("my tool"), "'my tool'");
		assert_eq!(super::quote(""), "''");
		#[cfg(unix)]
		assert_eq!(super::quote("it's"), r"'it'\''s'");
	}

	#[test]
	fn sha256_is_lowercase_hex() {
		let temp = tempfile::tempdir().unwrap();
		let path = temp.path().join("abc");
		std::fs::write(&path, "abc").unwrap();
		assert_eq!(
			super::sha256(&path).unwrap(),
			"ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
		);
	}

	#[cfg(unix)]
	#[test]
	fn same_file_sees_through_directory_aliases() {
		let temp = tempfile::tempdir().unwrap();
		let real = temp.path().join("bin");
		std::fs::create_dir(&real).unwrap();
		let alias = temp.path().join("alias");
		std::os::unix::fs::symlink(&real, &alias).unwrap();
		// The file itself need not exist: a deleted launcher still has its record's path.
		assert!(super::same_file(&real.join("moq-cli"), &alias.join("moq-cli")));
		assert!(!super::same_file(&real.join("moq-cli"), &alias.join("moq-relay")));
		assert!(!super::same_file(&real.join("moq-cli"), &temp.path().join("moq-cli")));
	}
}
