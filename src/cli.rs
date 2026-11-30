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
	after_help = "Commands:\n  crabx install [OPTIONS] [CRATE[@VERSION]]...  Put crabx, and a launcher for each CRATE, on PATH\n  crabx list                                    List the launchers crabx install recorded\n  crabx uninstall <NAME>...                     Delete launchers crabx install put on PATH\n  crabx init                                    Write the release pipeline's caller workflow\n\nEnvironment:\n  GH_TOKEN, GITHUB_TOKEN  Raise GitHub's API rate limit; crabx sends them only to api.github.com,\n                          but the program it runs inherits them\n  CRABX_INSTALL_DIR       Where crabx install puts crabx and launchers [default: ~/.local/bin]\n\nReference: https://github.com/kixel-ai/crabx#readme"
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
}
