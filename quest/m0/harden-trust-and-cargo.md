# [S] Harden trust, origin, and pipeline publish checks

## Goal

Close the five security and correctness sharpenings found in the 2026-11-29 pre-release audit across `src/trust.rs`, `src/origin.rs`, and `pipeline/pipeline.py`, with offline regression tests for each.

## Plan

Found 2026-11-29 in a pre-release security audit.

Decided 2026-11-29 (maintainer, /quest-plan):

- ✅ Land in `m0` before site promotion (rejected: deferring to `m1`; dropping).
- ✅ Keep `cache::Record.source` in its existing `v2` JSON string format (rejected: changing `Record.source` to a tagged enum, which would break `0.2.0` cache compatibility and `e2e.sh` for minimal gain since unknown strings already fail closed as unattested author releases).

Changes to make:

1. **Fulcio X.509 `runner_environment` check** (`src/trust.rs`; caused by `173ef25` `fix(trust): bind branch attestations to the crate, version, and runner`):
   - In `Artifact::authorize` (or `verify_bundle` when `signer == Signer::Pipeline`), require `cert.ci_claims.runner_environment.as_deref() == Some("github-hosted")` directly from the Fulcio certificate's OIDC extension (OID `1.3.6.1.4.1.57264.1.11`), in addition to the existing SLSA `internalParameters.github.runner_environment` check.
2. **Strict `asset_tag` matching for author and release attestations** (`src/trust.rs`; caused by `kixel-ai/rust2#758` / `8bec459`):
   - In `Artifact::tag`, when the archive URL is a GitHub release asset URL (`asset_tag` is `Some(expected)`), require `tag == expected` for `Signer::Author` and GitHub release attestations (`release/v0.2`), so an attestation signed on `v1.0.0` cannot verify an archive downloaded from a different release tag such as `crateA-v1.0.0` in the same repository. Fall back to `tag == version || tag == v{version}` only when `asset_tag` is `None` (non-GitHub asset URL).
   - For `Signer::Pipeline`, do not enforce `tag == asset_tag` on `refs/tags/*` pushes: `pipeline.py`'s `tag()` publishes to `tool-v1.0.0` whenever that tag points to the commit, even when the run was triggered by a `v1.0.0` tag push. Rely on `check_build`'s signed `crate` and `version` binding instead, as `authorize` already does for pipeline branch refs.
3. **Exact `/releases/download/` path matching** (`src/origin.rs`, `src/trust.rs`; caused by `9e77ccc` and `kixel-ai/rust2#758` / `8bec459`):
   - Replace `.path().split("/releases/download/").nth(1)` in both files with one shared helper in `src/origin.rs` that checks exact path segments (`[owner, repo, "releases", "download", tag, asset, ..]`, rejecting empty tag or missing asset), so a repo file URL such as `/<owner>/<repo>/raw/main/releases/download/v1.0.0/tool.tgz` is never parsed as a release asset.
4. **Same-origin redirects for `api.github.com` attestations** (`src/trust.rs`, `src/network.rs`):
   - Factor a shared same-origin redirect policy helper in `src/network.rs` (reused by `github_discovery_client()` and `src/trust.rs`), and use it only for `api.github.com` attestation page requests so redirects cannot bounce off `api.github.com` and back. Keep a separate default-redirect HTTPS client for external `bundle_url` downloads so cross-origin redirects from bundle storage continue working.
5. **Empty `publish = []` list in `pipeline.py`** (`pipeline/pipeline.py`; caused by `0ea2324`):
   - In `releasable(package)` (which reads raw TOML before workspace resolution), treat only `publish is False` or `isinstance(publish, list) and "crates-io" not in publish` as non-releasable. Keep workspace-inherited tables (`publish = { workspace = true }`) releasable so workspace members inheriting `publish` are never dropped from discovery.

Add offline unit tests covering each fix (`src/trust.rs`, `src/origin.rs`, `pipeline/test_pipeline.py`).
Note: `pipeline/pipeline.py` changes require dispatching `crabx-test.yml` and `e2e.yml` on the PR branch before queueing (per `CONTRIBUTING.md`).
