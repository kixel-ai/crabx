use super::*;
use crate::archive::tests::{gzip, tarball};
use sigstore_verify::types::Sha256Hash;

#[test]
fn the_index_checksum_is_checked_before_decompression() {
	let toml = b"[package]\nname = 'fixture'\nversion = '1.0.0'\n";
	let bytes = gzip(&tarball(&[("fixture-1.0.0/Cargo.toml", toml)]));
	let release = Release {
		name: "fixture".into(),
		vers: "1.0.0".into(),
		cksum: Sha256Hash::new(Sha256::digest(&bytes).into()).to_hex(),
		yanked: false,
	};
	let file = tempfile::NamedTempFile::new().unwrap();
	let check = || read_verified(file.path(), &release, "fixture", &Version::new(1, 0, 0));
	std::fs::write(file.path(), &bytes).unwrap();
	check().unwrap();
	// A broken gzip header would fail differently if the decoder ran first.
	std::fs::write(file.path(), b"invalid gzip").unwrap();
	let error = check().unwrap_err();
	assert_eq!(
		error.to_string(),
		"fixture@1.0.0's .crate does not match crates.io's index"
	);
}
