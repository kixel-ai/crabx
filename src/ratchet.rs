//! The attestation ratchet: once crabx verifies a GitHub attestation for one of a crate's author
//! releases, it never again runs or caches an unattested author release of that crate. Without it,
//! an archive swapped for an unattested one would read as a release that was never attested, since
//! GitHub answers 404 for a digest it holds no attestation for.

use crate::cache::{self, Record};
use anyhow::{Context, Result};
use std::{
	fs::{self, File},
	path::{Path, PathBuf},
};

/// One crate's ratchet, shared by every install mode.
pub struct Ratchet {
	/// Where the crate's markers and lock live.
	pub dir: PathBuf,
	/// The crate's lowercase name.
	pub name: String,
}

impl Ratchet {
	/// Present once any author release of the crate was verified; never deleted by crabx.
	pub fn marker(&self) -> PathBuf {
		self.dir.join(format!("{}.attested", self.name))
	}

	fn lock(&self) -> Result<File> {
		fs::create_dir_all(&self.dir)?;
		let path = self.dir.join(format!("{}.lock", self.name));
		// Rust opens files close-on-exec, so an `exec` of the admitted binary releases the lock.
		File::options()
			.create(true)
			.truncate(false)
			.read(true)
			.write(true)
			.open(&path)
			.with_context(|| format!("open {}", path.display()))
	}

	/// Record that an author release of the crate was verified.
	pub fn activate(&self) -> Result<()> {
		if exists(&self.marker())? {
			return Ok(());
		}
		let lock = self.lock()?;
		// Waits for every admitted unattested release to finish publishing or launching.
		lock.lock()?;
		cache::atomic(&self.marker(), b"")
	}

	/// Whether the ratchet is active.
	pub fn active(&self) -> Result<bool> {
		exists(&self.marker())
	}

	/// Admit `record` to be published or run under `required`, refusing an unattested author
	/// release once the ratchet is active, and anything unattested, a cached source build included,
	/// under `required`. The returned lock, if any, must be held until the release is published or
	/// launched, so an activation in between cannot let it through.
	pub fn admit(&self, record: &Record, required: bool) -> Result<Option<File>> {
		if record.attested() || (!record.author() && !required) {
			return Ok(None);
		}
		let refuse = || self.refuse(record, required);
		if required || self.active()? {
			return Err(refuse());
		}
		let lock = self.lock()?;
		lock.lock_shared()?;
		if exists(&self.marker())? {
			return Err(refuse());
		}
		Ok(Some(lock))
	}

	/// Whether an unpinned run may choose `record` under `required`.
	pub fn eligible(&self, record: &Record, required: bool) -> Result<bool> {
		Ok(record.attested() || (!required && (!record.author() || !self.active()?)))
	}

	fn refuse(&self, record: &Record, required: bool) -> anyhow::Error {
		let release = format!("{}@{}", self.name, record.version);
		if required {
			return anyhow::anyhow!(
				"{release} has no verified GitHub attestation, which --require-attestation requires; run it without --require-attestation, or use --build to compile it"
			);
		}
		anyhow::anyhow!(
			"{release} has no verified GitHub attestation, though crabx verified one for an earlier {} release, so its archive may have been swapped; if the author stopped attesting on purpose, delete {} to accept unattested releases again, or use --build to compile it",
			self.name,
			self.marker().display()
		)
	}
}

/// Whether a record's `source` says crabx verified a GitHub attestation for it.
pub fn attested(source: &str) -> bool {
	source.starts_with("GitHub attestations")
}

fn exists(path: &Path) -> Result<bool> {
	path.try_exists().with_context(|| format!("inspect {}", path.display()))
}

#[cfg(test)]
mod tests {
	use super::*;
	use semver::Version;

	const ATTESTED: &str = "GitHub attestations (1) sha256:00";

	fn record(version: &str, source: &str) -> Record {
		Record {
			version: Version::parse(version).unwrap(),
			bins: vec!["tool".into()],
			source: source.into(),
		}
	}

	fn ratchet(temp: &Path) -> Ratchet {
		Ratchet {
			dir: temp.join("attested"),
			name: "tool".into(),
		}
	}

	#[test]
	fn deleting_the_marker_resets_a_live_activation() {
		let temp = tempfile::tempdir().unwrap();
		let ratchet = ratchet(temp.path());
		ratchet.activate().unwrap();
		fs::remove_file(ratchet.marker()).unwrap();
		assert!(!ratchet.active().unwrap());
	}

	#[test]
	fn an_active_ratchet_refuses_only_unattested_author_releases() {
		let temp = tempfile::tempdir().unwrap();
		let ratchet = ratchet(temp.path());
		let unattested = record("2.0.0", "author release (no published attestation)");
		let elsewhere = record(
			"2.0.0",
			"author release (repository does not support GitHub attestations)",
		);
		let attested = record("1.0.0", ATTESTED);
		let others = [
			record("2.0.0", "quickinstall"),
			record("2.0.0", "cargo install --locked"),
			record("2.0.0", crate::cache::FALLBACK),
		];
		// --require-attestation refuses before anything was verified.
		for record in [&unattested, &elsewhere] {
			let error = ratchet.admit(record, true).unwrap_err().to_string();
			assert!(
				error.contains("tool@2.0.0") && error.contains("--require-attestation"),
				"{error}"
			);
			assert!(!ratchet.eligible(record, true).unwrap());
			assert!(ratchet.admit(record, false).unwrap().is_some());
			assert!(ratchet.eligible(record, false).unwrap());
		}
		ratchet.activate().unwrap();
		for record in [&unattested, &elsewhere] {
			let error = ratchet.admit(record, false).unwrap_err().to_string();
			assert!(error.contains(&ratchet.marker().display().to_string()), "{error}");
			assert!(!ratchet.eligible(record, false).unwrap());
		}
		for required in [false, true] {
			assert!(ratchet.admit(&attested, required).unwrap().is_none());
			assert!(ratchet.eligible(&attested, required).unwrap());
		}
		// A source build, which a default run caches beside author releases, never satisfies
		// --require-attestation.
		for record in &others {
			assert!(ratchet.admit(record, false).unwrap().is_none());
			assert!(ratchet.eligible(record, false).unwrap());
			assert!(ratchet.admit(record, true).is_err());
			assert!(!ratchet.eligible(record, true).unwrap());
		}
	}

	#[test]
	fn activation_waits_for_admitted_releases() {
		let temp = tempfile::tempdir().unwrap();
		let ratchet = ratchet(temp.path());
		let unattested = record("2.0.0", "author release (no published attestation)");
		let admitted = ratchet.admit(&unattested, false).unwrap().unwrap();
		// Another admission shares the lock; an activation would wait for both.
		let second = ratchet.admit(&unattested, false).unwrap().unwrap();
		let probe = ratchet.lock().unwrap();
		assert!(matches!(probe.try_lock(), Err(fs::TryLockError::WouldBlock)));
		drop((admitted, second));
		probe.try_lock().unwrap();
		drop(probe);
		ratchet.activate().unwrap();
		assert!(ratchet.admit(&unattested, false).is_err());
	}
}
