# [S] Harden trust, origin, Cargo isolation, and pipeline publish checks

## Goal

Close the six security and correctness sharpenings found in the 2026-11-29 pre-release audit across `src/trust.rs`, `src/origin.rs`, `src/cargo.rs`, and `pipeline/pipeline.py`, with offline regression tests for each.

## Plan

Found 2026-11-29 in a pre-release security audit.

Decided 2026-11-29 (maintainer, /quest-plan):

- ✅ Land in `m0` before site promotion (rejected: deferring to `m1`; dropping).
- ✅ Keep `cache::Record.source` in its existing `v2` JSON string format (rejected: changing `Record.source` to a tagged enum, which would break `0.2.0` cache compatibility and `e2e.sh` for minimal gain since unknown strings already fail closed as unattested author releases).

Changes to make:

1. **Fulcio X.509 `runner_environment` check** (`src/trust.rs`; caused by `173ef25` `fix(trust): bind branch attestations to the crate, version, and runner`):
   - In `Artifact::authorize` (or `verify_bundle` when `signer == Signer::Pipeline`), require `cert.ci_claims.runner_environment.as_deref() == Some("github-hosted")` directly from the Fulcio certificate's OIDC extension (OID `1.3.6.1.4.1.57264.1.11`), in addition to the existing SLSA `internalParameters.github.runner_environment` check.
2. **Strict `asset_tag` matching** (`src/trust.rs`; caused by `kixel-ai/rust2#758` / `8bec459`):
   - In `Artifact::tag`, when the archive URL is a GitHub release asset URL (`asset_tag` is `Some(expected)`), require `tag == expected` so an attestation signed on `v1.0.0` cannot verify an archive downloaded from a different release tag such as `crateA-v1.0.0` in the same repository. Fall back to `tag == version || tag == v{version}` only when `asset_tag` is `None` (non-GitHub asset URL).
3. **Exact `/releases/download/` path matching** (`src/origin.rs`, `src/trust.rs`; caused by `9e77ccc` and `kixel-ai/rust2#758` / `8bec459`):
   - Replace `.path().split("/releases/download/").nth(1)` in both files with one shared helper in `src/origin.rs` that checks exact path segments (`[owner, repo, "releases", "download", tag, asset, ..]`, rejecting empty tag or missing asset), so a repo file URL such as `/<owner>/<repo>/raw/main/releases/download/v1.0.0/tool.tgz` is never parsed as a release asset.
4. **Same-origin redirects for `api.github.com` attestations** (`src/trust.rs`, `src/network.rs`):
   - Build the attestation client in `src/trust.rs` with the same same-origin redirect policy as `network::github_discovery_client()`, rather than reqwest's default cross-origin policy followed by a final-host check, so redirects cannot bounce off `api.github.com` and back.
5. **Empty `CARGO_TARGET_DIR` fallback** (`src/cargo.rs`; caused by [kixel-ai/crabx#91](https://github.com/kixel-ai/crabx/pull/91) / `90e083f`):
   - In `Caller::current`, filter out empty `OsString` values before `.or_else(|| std::env::var_os("CARGO_BUILD_TARGET_DIR"))` so `CARGO_TARGET_DIR=""` with `CARGO_BUILD_TARGET_DIR=target` does not skip the checkout-containment check.
6. **Empty `publish = []` list in `pipeline.py`** (`pipeline/pipeline.py`; caused by `0ea2324`):
   - In `releasable(package)`, treat `publish = []` or a publish registry list that omits `"crates-io"` as non-releasable (matching `unpublished()`), instead of checking only `package.get("publish") != False`.

Add offline unit tests covering each fix (`src/trust.rs`, `src/origin.rs`, `src/cargo.rs`, `pipeline/test_pipeline.py`).
Note: `pipeline/pipeline.py` changes require dispatching `crabx-test.yml` and `e2e.yml` on the PR branch before queueing (per `CONTRIBUTING.md`).
