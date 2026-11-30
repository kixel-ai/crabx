//! Differential tests of `verify_bundle` against `gh attestation verify`, run offline under a
//! custom trusted root: crabx must never accept a bundle gh rejects under the matching repository,
//! signer, and runner policy, and each case where crabx is stricter is listed with its reason.
//!
//! Real bundles cannot vary a certificate's claims without breaking its signature, so most cases
//! come from a throwaway Sigstore instance the test mints itself: a CA named like GitHub's, so gh
//! applies its timestamp-only GitHub policy, and an RFC 3161 timestamp authority. The real
//! public-good fixture covers the transparency log.

use super::*;
use aws_lc_rs::{
	rand::SystemRandom,
	signature::{ECDSA_P256_SHA256_ASN1_SIGNING, EcdsaKeyPair, KeyPair},
};
use base64::{Engine, engine::general_purpose::STANDARD as BASE64};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{path::PathBuf, process::Command};

/// Minimal DER encoding, enough for certificates and RFC 3161 tokens.
mod der {
	pub fn tlv(tag: u8, content: &[u8]) -> Vec<u8> {
		let mut out = vec![tag];
		if content.len() < 0x80 {
			out.push(content.len() as u8);
		} else {
			let length: Vec<u8> = content
				.len()
				.to_be_bytes()
				.into_iter()
				.skip_while(|&b| b == 0)
				.collect();
			out.push(0x80 | length.len() as u8);
			out.extend(length);
		}
		out.extend_from_slice(content);
		out
	}

	pub fn seq(parts: &[Vec<u8>]) -> Vec<u8> {
		tlv(0x30, &parts.concat())
	}

	/// A DER `SET OF`, whose members sort by their encoding.
	pub fn set(parts: &[Vec<u8>]) -> Vec<u8> {
		let mut parts = parts.to_vec();
		parts.sort();
		tlv(0x31, &parts.concat())
	}

	pub fn oid(dotted: &str) -> Vec<u8> {
		let arcs: Vec<u64> = dotted.split('.').map(|arc| arc.parse().unwrap()).collect();
		let mut content = Vec::new();
		for arc in std::iter::once(arcs[0] * 40 + arcs[1]).chain(arcs[2..].iter().copied()) {
			let mut groups = vec![(arc & 0x7f) as u8];
			let mut rest = arc >> 7;
			while rest > 0 {
				groups.push(0x80 | (rest & 0x7f) as u8);
				rest >>= 7;
			}
			content.extend(groups.iter().rev());
		}
		tlv(0x06, &content)
	}

	pub fn int(value: u64) -> Vec<u8> {
		let mut bytes: Vec<u8> = value.to_be_bytes().into_iter().skip_while(|&b| b == 0).collect();
		if bytes.first().is_none_or(|&b| b & 0x80 != 0) {
			bytes.insert(0, 0);
		}
		tlv(0x02, &bytes)
	}

	pub fn utf8(value: &str) -> Vec<u8> {
		tlv(0x0c, value.as_bytes())
	}

	pub fn octets(value: &[u8]) -> Vec<u8> {
		tlv(0x04, value)
	}

	pub fn bits(value: &[u8]) -> Vec<u8> {
		tlv(0x03, &[&[0], value].concat())
	}

	pub fn utc_time(value: &str) -> Vec<u8> {
		tlv(0x17, value.as_bytes())
	}

	pub fn generalized_time(value: &str) -> Vec<u8> {
		tlv(0x18, value.as_bytes())
	}

	pub fn explicit(tag: u8, content: &[u8]) -> Vec<u8> {
		tlv(0xa0 | tag, content)
	}

	pub fn extension(oid: &str, critical: bool, value: &[u8]) -> Vec<u8> {
		let mut parts = vec![self::oid(oid)];
		if critical {
			parts.push(tlv(0x01, &[0xff]));
		}
		parts.push(octets(value));
		seq(&parts)
	}

	pub fn name(organization: &str, common_name: &str) -> Vec<u8> {
		seq(&[
			set(&[seq(&[oid("2.5.4.10"), utf8(organization)])]),
			set(&[seq(&[oid("2.5.4.3"), utf8(common_name)])]),
		])
	}
}

const ECDSA_SHA256: &str = "1.2.840.10045.4.3.2";
const SHA256: &str = "2.16.840.1.101.3.4.2.1";
const TST_INFO: &str = "1.2.840.113549.1.9.16.1.4";
/// gh picks its timestamp-only GitHub policy for a certificate issued by this organization.
const ORGANIZATION: &str = "GitHub, Inc.";
const GITHUB_ISSUER: &str = "https://token.actions.githubusercontent.com";
const PIPELINE: &str = "https://github.com/kixel-ai/crabx/.github/workflows/crabx.yml@refs/tags/pipeline-v1.3.0";
/// When the signing certificate is valid, and when the timestamp authority saw the signature.
const NOT_BEFORE: &str = "260101000000Z";
const NOT_AFTER: &str = "260101001000Z";
const SIGNED_AT: &str = "20260101000500Z";

fn sha256(data: &[u8]) -> Vec<u8> {
	Sha256::digest(data).to_vec()
}

struct Key(EcdsaKeyPair);

impl Key {
	fn new() -> Self {
		Self(EcdsaKeyPair::generate(&ECDSA_P256_SHA256_ASN1_SIGNING).unwrap())
	}

	fn sign(&self, message: &[u8]) -> Vec<u8> {
		self.0.sign(&SystemRandom::new(), message).unwrap().as_ref().to_vec()
	}

	fn spki(&self) -> Vec<u8> {
		der::seq(&[
			der::seq(&[der::oid("1.2.840.10045.2.1"), der::oid("1.2.840.10045.3.1.7")]),
			der::bits(self.0.public_key().as_ref()),
		])
	}
}

/// What a certificate asserts about itself, signed by `issuer`.
struct Certificate<'a> {
	serial: u64,
	subject: Vec<u8>,
	key: &'a Key,
	not_before: &'a str,
	not_after: &'a str,
	extensions: Vec<Vec<u8>>,
}

impl Certificate<'_> {
	fn sign(self, issuer: &[u8], issuer_key: &Key) -> Vec<u8> {
		let algorithm = der::seq(&[der::oid(ECDSA_SHA256)]);
		let tbs = der::seq(&[
			der::explicit(0, &der::int(2)),
			der::int(self.serial),
			algorithm.clone(),
			issuer.to_vec(),
			der::seq(&[der::utc_time(self.not_before), der::utc_time(self.not_after)]),
			self.subject,
			self.key.spki(),
			der::explicit(3, &der::seq(&self.extensions)),
		]);
		let signature = issuer_key.sign(&tbs);
		der::seq(&[tbs, algorithm, der::bits(&signature)])
	}
}

/// A Sigstore instance: one root that issues signing certificates and the timestamp authority's.
struct Instance {
	root: Key,
	root_name: Vec<u8>,
	root_cert: Vec<u8>,
	tsa: Key,
	tsa_cert: Vec<u8>,
}

const TSA_SERIAL: u64 = 2;

impl Instance {
	fn new() -> Self {
		let root = Key::new();
		let root_name = der::name(ORGANIZATION, "crabx test root");
		let root_cert = Certificate {
			serial: 1,
			subject: root_name.clone(),
			key: &root,
			not_before: "250101000000Z",
			not_after: "491231000000Z",
			extensions: vec![
				der::extension("2.5.29.19", true, &der::seq(&[der::tlv(0x01, &[0xff])])),
				// keyCertSign and cRLSign.
				der::extension("2.5.29.15", true, &der::tlv(0x03, &[1, 0x06])),
			],
		}
		.sign(&root_name, &root);
		let tsa = Key::new();
		let tsa_cert = Certificate {
			serial: TSA_SERIAL,
			subject: der::name(ORGANIZATION, "crabx test timestamps"),
			key: &tsa,
			not_before: "250101000000Z",
			not_after: "491231000000Z",
			extensions: vec![
				// digitalSignature.
				der::extension("2.5.29.15", true, &der::tlv(0x03, &[7, 0x80])),
				// RFC 3161 requires a critical, timestamping-only EKU.
				der::extension("2.5.29.37", true, &der::seq(&[der::oid("1.3.6.1.5.5.7.3.8")])),
			],
		}
		.sign(&root_name, &root);
		Self {
			root,
			root_name,
			root_cert,
			tsa,
			tsa_cert,
		}
	}

	fn trusted_root(&self) -> String {
		let raw = |cert: &[u8]| json!({ "rawBytes": BASE64.encode(cert) });
		let authority = |uri: &str, chain: Vec<Value>| {
			json!({
				"subject": { "organization": ORGANIZATION, "commonName": "crabx test" },
				"uri": uri,
				"certChain": { "certificates": chain },
				"validFor": { "start": "2025-01-01T00:00:00Z" },
			})
		};
		json!({
			"mediaType": "application/vnd.dev.sigstore.trustedroot+json;version=0.1",
			"tlogs": [],
			"ctlogs": [],
			"certificateAuthorities": [authority("https://fulcio.test", vec![raw(&self.root_cert)])],
			"timestampAuthorities": [
				authority("https://tsa.test", vec![raw(&self.tsa_cert), raw(&self.root_cert)])
			],
		})
		.to_string()
	}

	/// A DSSE bundle for `build`, signed by a fresh certificate and timestamped.
	fn attest(&self, build: &Build, digest: &str) -> Value {
		let key = Key::new();
		let claim =
			|arc: u32, value: &str| der::extension(&format!("1.3.6.1.4.1.57264.1.{arc}"), false, &der::utf8(value));
		let repository = format!("https://github.com/{}", build.repo);
		let owner = build.repo.split('/').next().unwrap();
		let cert = Certificate {
			serial: 3,
			subject: der::seq(&[]),
			key: &key,
			not_before: NOT_BEFORE,
			not_after: NOT_AFTER,
			extensions: vec![
				der::extension("2.5.29.15", true, &der::tlv(0x03, &[7, 0x80])),
				der::extension("2.5.29.37", false, &der::seq(&[der::oid("1.3.6.1.5.5.7.3.3")])),
				// A URI subject alternative name, as Fulcio issues to a workflow.
				der::extension("2.5.29.17", true, &der::seq(&[der::tlv(0x86, build.signer.as_bytes())])),
				claim(8, build.issuer),
				claim(9, &build.signer),
				claim(11, build.runner),
				claim(12, &repository),
				claim(14, build.reference),
				claim(16, &format!("https://github.com/{owner}")),
			],
		}
		.sign(&self.root_name, &self.root);
		let statement = json!({
			"_type": "https://in-toto.io/Statement/v1",
			"subject": [{ "name": "tool.tgz", "digest": { "sha256": digest } }],
			"predicateType": "https://slsa.dev/provenance/v1",
			"predicate": {
				"buildDefinition": {
					"buildType": "https://actions.github.io/buildtypes/workflow/v1",
					"externalParameters": { "crate": build.name, "version": build.version },
					"internalParameters": { "github": { "runner_environment": build.built_on } },
				},
				"runDetails": { "builder": { "id": build.signer } },
			},
		})
		.to_string();
		let kind = "application/vnd.in-toto+json";
		let pae = format!("DSSEv1 {} {kind} {} {statement}", kind.len(), statement.len());
		let signature = key.sign(pae.as_bytes());
		json!({
			"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json",
			"verificationMaterial": {
				"certificate": { "rawBytes": BASE64.encode(cert) },
				"timestampVerificationData": {
					"rfc3161Timestamps": [{ "signedTimestamp": BASE64.encode(self.timestamp(&signature, build.signed_at)) }],
				},
			},
			"dsseEnvelope": {
				"payload": BASE64.encode(&statement),
				"payloadType": kind,
				"signatures": [{ "sig": BASE64.encode(&signature) }],
			},
		})
	}

	/// An RFC 3161 `TimeStampResp` for `signature` at `time`.
	fn timestamp(&self, signature: &[u8], time: &str) -> Vec<u8> {
		let sha256_algorithm = der::seq(&[der::oid(SHA256)]);
		let info = der::seq(&[
			der::int(1),
			der::oid("1.2.3.4"),
			der::seq(&[sha256_algorithm.clone(), der::octets(&sha256(signature))]),
			der::int(4),
			der::generalized_time(time),
		]);
		let attributes = [
			der::seq(&[der::oid("1.2.840.113549.1.9.3"), der::set(&[der::oid(TST_INFO)])]),
			der::seq(&[
				der::oid("1.2.840.113549.1.9.4"),
				der::set(&[der::octets(&sha256(&info))]),
			]),
		];
		// The signature covers the attributes as a SET OF, then carries them tagged [0].
		let signed = der::set(&attributes);
		let tagged = [&[0xa0], &signed[1..]].concat();
		let signer = der::seq(&[
			der::int(1),
			der::seq(&[self.root_name.clone(), der::int(TSA_SERIAL)]),
			sha256_algorithm.clone(),
			tagged,
			der::seq(&[der::oid(ECDSA_SHA256)]),
			der::octets(&self.tsa.sign(&signed)),
		]);
		let signed_data = der::seq(&[
			der::int(3),
			der::set(&[sha256_algorithm]),
			der::seq(&[der::oid(TST_INFO), der::explicit(0, &der::octets(&info))]),
			der::explicit(0, &self.tsa_cert),
			der::set(&[signer]),
		]);
		let token = der::seq(&[der::oid("1.2.840.113549.1.7.2"), der::explicit(0, &signed_data)]);
		der::seq(&[der::seq(&[der::int(0)]), token])
	}
}

/// The claims a build's signing certificate and signed statement make.
struct Build {
	/// The workflow that signed, which is the certificate's identity.
	signer: String,
	/// The repository the build came from.
	repo: &'static str,
	reference: &'static str,
	/// The runner the certificate names.
	runner: &'static str,
	issuer: &'static str,
	/// The crate, version, and runner the signed statement names.
	name: &'static str,
	version: &'static str,
	built_on: &'static str,
	signed_at: &'static str,
}

fn author(reference: &'static str) -> Build {
	Build {
		signer: format!("https://github.com/a/b/.github/workflows/release.yml@{reference}"),
		repo: "a/b",
		reference,
		runner: "github-hosted",
		issuer: GITHUB_ISSUER,
		name: "tool",
		version: "1.2.3",
		built_on: "github-hosted",
		signed_at: SIGNED_AT,
	}
}

fn pipeline(reference: &'static str) -> Build {
	Build {
		signer: PIPELINE.into(),
		..author(reference)
	}
}

/// Re-encode the base64 string at `pointer` with its last byte flipped: a signature or
/// token that still parses but no longer verifies.
fn flip(bundle: &mut Value, pointer: &str) {
	let field = bundle.pointer_mut(pointer).unwrap_or_else(|| panic!("{pointer}"));
	let mut bytes = BASE64.decode(field.as_str().unwrap()).unwrap();
	*bytes.last_mut().unwrap() ^= 1;
	*field = BASE64.encode(bytes).into();
}

/// One verdict per verifier, on the same bundle, artifact, and expected release.
struct Verdict {
	crabx: Result<()>,
	gh: bool,
}

/// The gh policies crabx's two signers map to. An author's own workflow signs for its
/// repository on any runner; crabx's pipeline signs for any repository that calls it, only on
/// GitHub's runners. Neither pins the source ref: that is crabx's stricter release binding.
fn policies(repo: &str) -> [Vec<String>; 2] {
	let repo = repo.to_owned();
	[
		vec!["--repo".into(), repo.clone()],
		vec![
			"--repo".into(),
			repo,
			"--signer-repo".into(),
			"kixel-ai/crabx".into(),
			"--deny-self-hosted-runners".into(),
		],
	]
}

/// Run both verifiers on `case`, for its artifact released as its repository's `name` v1.2.3.
fn verdict(dir: &Path, case: &Case, name: &str, gh_args: &[Vec<String>]) -> Verdict {
	let Case {
		root,
		bundle,
		artifact,
		repo,
		..
	} = case;
	std::fs::create_dir_all(dir).unwrap();
	let path = |file: &str| -> PathBuf { dir.join(file) };
	// gh reads a trusted root per line and skips a last line without a newline.
	std::fs::write(
		path("root.jsonl"),
		format!(
			"{}\n",
			serde_json::to_string(&serde_json::from_str::<Value>(root).unwrap()).unwrap()
		),
	)
	.unwrap();
	std::fs::write(path("bundle.json"), bundle.to_string()).unwrap();
	std::fs::write(path("artifact"), artifact).unwrap();
	let gh = gh_args.iter().any(|args| {
		let output = Command::new("gh")
			.args(["attestation", "verify"])
			.arg(path("artifact"))
			.arg("--bundle")
			.arg(path("bundle.json"))
			.arg("--custom-trusted-root")
			.arg(path("root.jsonl"))
			.args(args)
			// The text report needs claims verification does not, such as the build config.
			.args(["--format", "json"])
			// Offline and unauthenticated: the bundle and root are all gh may use.
			.env_remove("GH_TOKEN")
			.env_remove("GITHUB_TOKEN")
			.env_remove("GH_HOST")
			.env("GH_CONFIG_DIR", path("gh"))
			.env("GH_NO_UPDATE_NOTIFIER", "1")
			.output()
			.expect("`gh` runs; use the dev shell (`nix develop`)");
		match output.status.code() {
			Some(0) => true,
			Some(1) => false,
			_ => panic!("gh failed: {}", String::from_utf8_lossy(&output.stderr)),
		}
	});
	let version = Version::new(1, 2, 3);
	let asset = reqwest::Url::parse(&format!(
		"https://github.com/{repo}/releases/download/v1.2.3/{name}.tgz"
	))
	.unwrap();
	let digest = hex(artifact);
	let crabx = TrustedRoot::from_json(root).map_err(Into::into).and_then(|root| {
		let bundle = Bundle::from_json(&bundle.to_string())?;
		verify_bundle(
			&Verifier::new(&root)?,
			&bundle,
			Artifact {
				digest: &digest,
				repo,
				name,
				version: &version,
				asset: &asset,
			},
		)
	});
	Verdict { crabx, gh }
}

/// The hex SHA-256 digest crabx checks an archive's attestations for.
fn hex(artifact: &[u8]) -> String {
	Sha256Hash::new(Sha256::digest(artifact).into()).to_hex()
}

/// How a case's verdicts must come out.
#[derive(Debug)]
enum Expect {
	/// Both verifiers accept.
	Accept,
	/// Both verifiers reject.
	Reject,
	/// gh accepts under its signer policy, and crabx refuses for the stated reason.
	Stricter(&'static str),
}

/// `masked` is crabx's refusal of the unmodified bundle, which must not explain a rejection,
/// or the case would never reach what it changes.
fn check(name: &str, verdict: Verdict, expect: &Expect, masked: Option<&str>) {
	let Verdict { crabx, gh } = verdict;
	// The property every case shares: crabx never accepts what gh rejects.
	assert!(gh || crabx.is_err(), "{name}: crabx accepts a bundle gh rejects");
	match (expect, &crabx) {
		(Expect::Accept, Ok(())) => assert!(gh, "{name}: gh rejects"),
		(Expect::Reject, Err(error)) => {
			assert!(!gh, "{name}: gh accepts");
			let error = format!("{error:#}");
			assert!(masked.is_none_or(|masked| !error.contains(masked)), "{name}: {error}");
		}
		(Expect::Stricter(reason), Err(error)) => {
			assert!(gh, "{name}: gh rejects, so crabx is not stricter");
			let error = format!("{error:#}");
			assert!(error.contains(reason), "{name}: {error}");
		}
		(_, result) => panic!("{name}: expected {expect:?}, crabx returned {result:?}"),
	}
}

#[test]
fn synthetic_bundles_never_pass_crabx_where_gh_rejects() {
	let instance = Instance::new();
	let root = instance.trusted_root();
	let other = Instance::new().trusted_root();
	let artifact = b"tool 1.2.3 for x86_64-unknown-linux-gnu".as_slice();
	let digest = hex(artifact);
	let signed = |build: Build| instance.attest(&build, &digest);
	let edited = |build: Build, edit: &dyn Fn(&mut Value)| {
		let mut bundle = signed(build);
		edit(&mut bundle);
		bundle
	};
	let tag = || author("refs/tags/v1.2.3");
	let main = || pipeline("refs/heads/main");
	use Expect::*;
	let cases: Vec<(&str, Value, Expect)> = vec![
		("author tag build", signed(tag()), Accept),
		(
			"author tag build on a self-hosted runner",
			signed(Build {
				runner: "self-hosted",
				..tag()
			}),
			Accept,
		),
		(
			"author signer named in another case",
			signed(Build {
				signer: "https://github.com/A/B/.github/workflows/release.yml@refs/tags/v1.2.3".into(),
				..tag()
			}),
			Accept,
		),
		// A branch names no release, and an author's own statement binds no crate or version.
		(
			"author branch build",
			signed(author("refs/heads/main")),
			Stricter("not signed by the crabx pipeline"),
		),
		(
			"author pull request build",
			signed(author("refs/pull/1/merge")),
			Stricter("untrusted ref"),
		),
		// The archive is v1.2.3's asset; v1.2.2's build is another release's.
		(
			"author build of another tag",
			signed(author("refs/tags/v1.2.2")),
			Stricter("another release tag"),
		),
		(
			"another repository's build",
			signed(Build {
				signer: "https://github.com/c/d/.github/workflows/release.yml@refs/tags/v1.2.3".into(),
				repo: "c/d",
				..tag()
			}),
			Reject,
		),
		(
			"a reusable workflow outside the repository and the pipeline",
			signed(Build {
				signer: "https://github.com/evil/x/.github/workflows/release.yml@refs/tags/v1.2.3".into(),
				..tag()
			}),
			Reject,
		),
		(
			"another OIDC issuer",
			signed(Build {
				issuer: "https://issuer.example",
				..tag()
			}),
			Reject,
		),
		("pipeline branch build", signed(main()), Accept),
		// The pipeline may publish one commit under a tag other than the one that triggered it.
		(
			"pipeline build of another tag",
			signed(pipeline("refs/tags/v9.9.9")),
			Accept,
		),
		(
			"pipeline build of another repository",
			signed(Build { repo: "c/d", ..main() }),
			Reject,
		),
		(
			"pipeline on a self-hosted runner",
			signed(Build {
				runner: "self-hosted",
				..main()
			}),
			Reject,
		),
		// One pipeline signature covers every archive of a run, so its statement names the build.
		(
			"pipeline statement for another crate",
			signed(Build {
				name: "other",
				..main()
			}),
			Stricter("for crate"),
		),
		(
			"pipeline statement for another version",
			signed(Build {
				version: "1.2.4",
				..main()
			}),
			Stricter("for version"),
		),
		(
			"pipeline statement built on a self-hosted runner",
			signed(Build {
				built_on: "self-hosted",
				..main()
			}),
			Stricter("not a GitHub-hosted one"),
		),
		(
			"pipeline pull request build",
			signed(pipeline("refs/pull/1/merge")),
			Stricter("untrusted ref"),
		),
		// Only crabx.yml is the pipeline; gh's policy trusts the whole crabx repository.
		(
			"another crabx workflow",
			signed(Build {
				signer: "https://github.com/kixel-ai/crabx/.github/workflows/release.yml@refs/heads/main".into(),
				..main()
			}),
			Stricter("neither the author's workflow nor the crabx pipeline"),
		),
		(
			"a lookalike of the pipeline's workflow",
			signed(Build {
				signer: "https://github.com/kixel-ai/crabx/.github/workflows/crabx.yml.evil@refs/heads/main".into(),
				..main()
			}),
			Stricter("neither the author's workflow nor the crabx pipeline"),
		),
		(
			"a lookalike of the pipeline's repository",
			signed(Build {
				signer: "https://github.com/kixel-ai/crabx-evil/.github/workflows/crabx.yml@refs/heads/main".into(),
				..main()
			}),
			Reject,
		),
		(
			"tampered DSSE signature",
			edited(tag(), &|b| flip(b, "/dsseEnvelope/signatures/0/sig")),
			Reject,
		),
		(
			"statement edited after signing",
			edited(tag(), &|b| {
				let payload = b.pointer_mut("/dsseEnvelope/payload").unwrap();
				let mut statement: Value =
					serde_json::from_slice(&BASE64.decode(payload.as_str().unwrap()).unwrap()).unwrap();
				statement["predicate"]["buildDefinition"]["externalParameters"]["version"] = "1.2.4".into();
				*payload = BASE64.encode(statement.to_string()).into();
			}),
			Reject,
		),
		(
			"tampered certificate",
			edited(tag(), &|b| flip(b, "/verificationMaterial/certificate/rawBytes")),
			Reject,
		),
		(
			"tampered RFC 3161 timestamp",
			edited(tag(), &|b| {
				flip(
					b,
					"/verificationMaterial/timestampVerificationData/rfc3161Timestamps/0/signedTimestamp",
				)
			}),
			Reject,
		),
		(
			"no timestamp",
			edited(tag(), &|b| {
				b["verificationMaterial"]["timestampVerificationData"]["rfc3161Timestamps"] = json!([])
			}),
			Reject,
		),
		(
			"timestamped after the certificate expired",
			signed(Build {
				signed_at: "20260101002000Z",
				..tag()
			}),
			Reject,
		),
		(
			"another instance's timestamp",
			edited(tag(), &|b| {
				let foreign = Instance::new().attest(&tag(), &digest);
				let pointer = "/verificationMaterial/timestampVerificationData";
				*b.pointer_mut(pointer).unwrap() = foreign.pointer(pointer).unwrap().clone();
			}),
			Reject,
		),
	];
	let valid = cases[0].1.clone();
	let mut cases: Vec<Case> = cases
		.into_iter()
		.map(|(name, bundle, expect)| Case {
			name,
			root: &root,
			bundle,
			artifact,
			repo: "a/b",
			expect,
		})
		.collect();
	// The same valid bundle, checked against what it does not attest.
	cases.extend([
		Case {
			name: "another artifact",
			root: &root,
			bundle: valid.clone(),
			artifact: b"other",
			repo: "a/b",
			expect: Reject,
		},
		Case {
			name: "another repository's release",
			root: &root,
			bundle: valid.clone(),
			artifact,
			repo: "a/c",
			expect: Reject,
		},
		Case {
			name: "another instance's trust root",
			root: &other,
			bundle: valid,
			artifact,
			repo: "a/b",
			expect: Reject,
		},
	]);
	run(&cases, "tool", &|repo| policies(repo).to_vec(), None);
}

/// A bundle, what it is checked against, and how both verifiers must decide.
struct Case<'a> {
	name: &'a str,
	root: &'a str,
	bundle: Value,
	artifact: &'a [u8],
	repo: &'a str,
	expect: Expect,
}

/// Check every case concurrently, each gh run in its own directory.
fn run(cases: &[Case], name: &str, policies: &(dyn Fn(&str) -> Vec<Vec<String>> + Sync), masked: Option<&str>) {
	let dir = tempfile::tempdir().unwrap();
	std::thread::scope(|scope| {
		for (index, case) in cases.iter().enumerate() {
			let dir = dir.path().join(index.to_string());
			scope.spawn(move || {
				let verdict = verdict(&dir, case, name, &policies(case.repo));
				check(case.name, verdict, &case.expect, masked);
			});
		}
	});
}

/// The conda package Sigstore's public-good fixture attests, from the author's `main` branch.
#[test]
fn the_public_good_fixture_and_its_tampered_log_never_pass_crabx_where_gh_rejects() {
	let root = include_str!("../../tests/data/trusted-root.json");
	let artifact = include_bytes!("../../tests/data/signed-package-2.1.0-hb0f4dca_0.conda").as_slice();
	let real: Value = serde_json::from_str(include_str!("../../tests/data/attestation.json")).unwrap();
	let edited = |edit: &dyn Fn(&mut Value)| {
		let mut bundle = real.clone();
		edit(&mut bundle);
		bundle
	};
	let entry = "/verificationMaterial/tlogEntries/0";
	const BRANCH: &str = "not signed by the crabx pipeline";
	let synthetic = Instance::new().trusted_root();
	let case = |name, bundle, expect| Case {
		name,
		root,
		bundle,
		artifact,
		repo: "prefix-dev/sigstore-example",
		expect,
	};
	use Expect::*;
	let cases = [
		// The signature, log, and repository are valid; only the branch keeps crabx from running it.
		case("the real attestation", real.clone(), Stricter(BRANCH)),
		case(
			"tampered DSSE signature",
			edited(&|b| flip(b, "/dsseEnvelope/signatures/0/sig")),
			Reject,
		),
		case(
			"tampered certificate",
			edited(&|b| flip(b, "/verificationMaterial/certificate/rawBytes")),
			Reject,
		),
		case(
			"no transparency log entry",
			edited(&|b| b["verificationMaterial"]["tlogEntries"] = json!([])),
			Reject,
		),
		case(
			"log entry integrated at another time",
			edited(&|b| b.pointer_mut(entry).unwrap()["integratedTime"] = "1".into()),
			Reject,
		),
		case(
			"tampered log promise",
			edited(&|b| flip(b, &format!("{entry}/inclusionPromise/signedEntryTimestamp"))),
			Reject,
		),
		case(
			"tampered log inclusion proof",
			edited(&|b| flip(b, &format!("{entry}/inclusionProof/hashes/0"))),
			Reject,
		),
		case(
			"tampered log checkpoint",
			edited(&|b| {
				let checkpoint = b
					.pointer_mut(&format!("{entry}/inclusionProof/checkpoint/envelope"))
					.unwrap();
				*checkpoint = checkpoint
					.as_str()
					.unwrap()
					.replacen("rekor.sigstore.dev", "rekor.sigstore.dew", 1)
					.into();
			}),
			Reject,
		),
		case(
			"tampered log body",
			edited(&|b| flip(b, &format!("{entry}/canonicalizedBody"))),
			Reject,
		),
		Case {
			artifact: b"other",
			..case("another artifact", real.clone(), Reject)
		},
		Case {
			repo: "prefix-dev/other",
			..case("another repository", real.clone(), Reject)
		},
		Case {
			root: &synthetic,
			..case("another trust root", real.clone(), Reject)
		},
	];
	// The fixture attests a conda package, not SLSA provenance, so gh is told its predicate.
	let policies = |repo: &str| {
		vec![vec![
			"--repo".into(),
			repo.into(),
			"--predicate-type".into(),
			"https://schemas.conda.org/attestations-publish-1.schema.json".into(),
		]]
	};
	run(&cases, "sigstore-example", &policies, Some(BRANCH));
}
