use crate::index::MinimumAge;
use anyhow::{Context, Result, bail, ensure};
use clap::Parser;
use semver::Version;
use std::ffi::OsString;

/// Run a Rust CLI from a prebuilt release.
#[derive(Debug, Parser)]
#[command(
	version,
	trailing_var_arg = true,
	override_usage = "crabx [OPTIONS] <CRATE[@VERSION]> [ARGS]...",
	after_help = "Commands:\n  crabx install [OPTIONS] [CRATE[@VERSION]]...  Put crabx, and a launcher for each CRATE, on PATH\n  crabx list                                    List the launchers crabx install recorded\n  crabx uninstall <NAME>...                     Delete launchers crabx install put on PATH\n  crabx init                                    Write the release pipeline's caller workflow\n\nEnvironment:\n  GH_TOKEN, GITHUB_TOKEN  Raise GitHub's API rate limit; crabx sends them only to api.github.com,\n                          but the program it runs inherits them\n  CRABX_INSTALL_DIR       Where crabx install puts crabx and launchers [default: ~/.local/bin]\n  CRABX_NO_BUILD          1 or true acts as --no-build; 0, false, or empty doesn't\n\nReference: https://github.com/kixel-ai/crabx#readme"
)]
pub struct Args {
	/// Compile with cargo install instead of downloading a binary.
	#[arg(long)]
	pub build: bool,
	/// Allow cargo-quickinstall's third-party builds.
	#[arg(long, conflicts_with = "build")]
	pub allow_quickinstall: bool,
	/// Refuse any author release without a verified GitHub attestation, even on a crate's first run.
	#[arg(long, conflicts_with_all = ["build", "allow_quickinstall"])]
	pub require_attestation: bool,
	/// Fail instead of compiling a release with no usable prebuilt binary [env: CRABX_NO_BUILD=1].
	#[arg(long, conflicts_with = "build")]
	pub no_build: bool,
	/// Run this binary when the crate ships several.
	#[arg(long, value_name = "NAME")]
	pub bin: Option<String>,
	/// Skip an unpinned crate's releases younger than this, such as 7d, or 0s for none [env:
	/// CRABX_MINIMUM_RELEASE_AGE] [default: 24h]
	#[arg(long, value_name = "DURATION")]
	pub minimum_release_age: Option<MinimumAge>,
	/// A crates.io crate, optionally pinned, followed by its arguments.
	#[arg(value_name = "CRATE[@VERSION]", required = true, num_args = 1.., allow_hyphen_values = true)]
	pub command: Vec<OsString>,
}

impl Args {
	pub fn mode(&self) -> &'static str {
		if self.build {
			"build"
		} else if self.allow_quickinstall {
			"quickinstall"
		} else {
			"author"
		}
	}

	/// The release-age delay: the flag, else `CRABX_MINIMUM_RELEASE_AGE`, else 24 hours.
	pub fn minimum_release_age(&self) -> Result<MinimumAge> {
		if let Some(age) = self.minimum_release_age {
			return Ok(age);
		}
		match std::env::var("CRABX_MINIMUM_RELEASE_AGE") {
			Ok(value) => value.parse().context("invalid CRABX_MINIMUM_RELEASE_AGE"),
			Err(std::env::VarError::NotPresent) => Ok(MinimumAge::DEFAULT),
			Err(_) => bail!("CRABX_MINIMUM_RELEASE_AGE is not UTF-8"),
		}
	}
}

/// What refuses compiling a release that has no usable prebuilt binary.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum NoBuild {
	Flag,
	Env,
}

impl NoBuild {
	pub fn name(self) -> &'static str {
		match self {
			Self::Flag => "--no-build",
			Self::Env => "CRABX_NO_BUILD",
		}
	}
}

/// How to compile a release that --no-build refused. One text for both sources, since a refresh's
/// saved error can reach a run that refuses through the other one, and --build conflicts with both.
pub const NO_BUILD_RECOVERY: &str =
	"to compile it, pass --build without --no-build, with CRABX_NO_BUILD unset or set to 0";

impl Args {
	/// Whether, and why, a release with no usable prebuilt binary fails instead of compiling:
	/// `CRABX_NO_BUILD`, else the flag.
	pub fn no_build(&self) -> Result<Option<NoBuild>> {
		self.no_build_from(std::env::var("CRABX_NO_BUILD"))
	}

	fn no_build_from(&self, env: Result<String, std::env::VarError>) -> Result<Option<NoBuild>> {
		let set = match env {
			Ok(value) => match value.as_str() {
				"1" | "true" => true,
				"" | "0" | "false" => false,
				_ => bail!(
					"invalid CRABX_NO_BUILD {value:?}; set it to 1 or true to refuse compiling, or 0, false, or unset to allow it"
				),
			},
			Err(std::env::VarError::NotPresent) => false,
			Err(_) => bail!("CRABX_NO_BUILD is not UTF-8; set it to 1 or 0"),
		};
		ensure!(
			!(set && self.build),
			"--build compiles, which CRABX_NO_BUILD refuses; unset CRABX_NO_BUILD (or set it to 0) to use --build"
		);
		Ok(if set {
			Some(NoBuild::Env)
		} else if self.no_build {
			Some(NoBuild::Flag)
		} else {
			None
		})
	}
}

/// Write the release pipeline's caller workflow, .github/workflows/binaries.yml, into this git
/// repository.
#[derive(Debug, Parser)]
#[command(name = "crabx init", after_help = "Run a crate named init as `crabx init@VERSION`.")]
pub struct Init {}

/// List the launchers `crabx install` recorded: each one's name, file, and the crabx arguments it runs.
#[derive(Debug, Parser)]
#[command(name = "crabx list", after_help = "Run a crate named list as `crabx list@VERSION`.")]
pub struct List {}

/// Delete launchers `crabx install` put on PATH, and their records.
#[derive(Debug, Parser)]
#[command(
	name = "crabx uninstall",
	after_help = "Run a crate named uninstall as `crabx uninstall@VERSION`."
)]
pub struct Uninstall {
	/// A launcher's name, as `crabx list` shows it.
	#[arg(value_name = "NAME", required = true)]
	pub names: Vec<String>,
}

pub struct Spec {
	pub name: String,
	pub version: Option<Version>,
}

impl Spec {
	pub fn parse(value: &str) -> Result<Self> {
		let (name, version) = match value.split_once('@') {
			Some((name, version)) => (name, Some(Version::parse(version)?)),
			None => (value, None),
		};
		ensure!(valid_name(name), "invalid crates.io crate name {name:?}");
		if version.as_ref().is_some_and(|v| !v.build.is_empty()) {
			bail!("version build metadata is not supported by crates.io");
		}
		Ok(Self {
			name: name.to_owned(),
			version,
		})
	}
}

fn valid_name(name: &str) -> bool {
	!name.is_empty()
		&& name.len() <= 64
		&& name.as_bytes()[0].is_ascii_alphabetic()
		&& name
			.bytes()
			.all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
}

#[cfg(test)]
mod tests {
	use super::*;

	#[test]
	fn exact_versions_and_opaque_arguments() {
		assert_eq!(Spec::parse("Moq-Relay@1.2.3").unwrap().name, "Moq-Relay");
		for invalid in ["../x", "x/y", "-x", "x@^1", "x@1", "x@1.2.3@4", "x@1.2.3+other"] {
			assert!(Spec::parse(invalid).is_err(), "{invalid}");
		}
		assert_eq!(
			Spec::parse("foo-bar@1.2.3-rc.1").unwrap().version.unwrap().to_string(),
			"1.2.3-rc.1"
		);
		let args = Args::try_parse_from(["crabx", "foo", "--build", "--bin", "x", "--", "a b"]).unwrap();
		assert!(!args.build);
		assert_eq!(args.command, ["foo", "--build", "--bin", "x", "--", "a b"]);
		let args = Args::try_parse_from(["crabx", "--build", "foo", "--build"]).unwrap();
		assert!(args.build);
		assert_eq!(args.command, ["foo", "--build"]);
	}

	#[test]
	fn no_build_comes_from_the_flag_or_a_strictly_parsed_variable() {
		use std::env::VarError;
		let parse = |args: &[&str]| Args::try_parse_from(["crabx"].iter().chain(args).chain(&["foo"]));
		assert!(parse(&["--build", "--no-build"]).is_err());
		let default = parse(&[]).unwrap();
		let flag = parse(&["--no-build"]).unwrap();
		let build = parse(&["--build"]).unwrap();
		let set = |value: &str| Ok(value.to_owned());
		assert_eq!(flag.no_build_from(set("0")).unwrap(), Some(NoBuild::Flag));
		assert_eq!(flag.no_build_from(set("1")).unwrap(), Some(NoBuild::Env));
		assert!(flag.no_build_from(set("junk")).is_err());
		assert_eq!(default.no_build_from(Err(VarError::NotPresent)).unwrap(), None);
		for on in ["1", "true"] {
			assert_eq!(default.no_build_from(set(on)).unwrap(), Some(NoBuild::Env));
			let error = build.no_build_from(set(on)).unwrap_err().to_string();
			assert!(error.contains("unset CRABX_NO_BUILD"), "{error}");
		}
		for off in ["", "0", "false"] {
			assert_eq!(default.no_build_from(set(off)).unwrap(), None);
			assert_eq!(build.no_build_from(set(off)).unwrap(), None);
		}
		for malformed in ["yes", "TRUE", " 1", "2"] {
			assert!(default.no_build_from(set(malformed)).is_err(), "{malformed}");
		}
		let not_utf8 = Err(VarError::NotUnicode(std::ffi::OsString::from("x")));
		assert!(default.no_build_from(not_utf8).is_err());
	}
}
