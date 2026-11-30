# [S] Add zizmor and cargo-deny supply-chain checks to CI

## Goal

Run `zizmor` on `.github/workflows/` and `.github/actions/` and `cargo-deny` on the Cargo dependency tree as automated checks, fixing any real findings so workflow security and dependency hygiene are continuously verified.

## Plan

Found 2026-11-29 in a pre-release audit.

Decided 2026-11-29 (maintainer, /quest-plan):

- ✅ Add `zizmor` and `cargo-deny` in `m1` after `m0` (rejected: `m0`; dropping).

Implementation notes:

- **`zizmor`**:
  - Add `zizmor` to `flake.nix`'s `devShells.default` and run it in `just check` (offline mode so local pre-push and `check.yml` stay offline and fast).
  - Fix any genuine findings in `.github/workflows/` and `.github/actions/` (note: if any change touches `crabx*.yml`, `crabx-archives/`, or `e2e.yml`, dispatch `crabx-test.yml` / `e2e.yml` before queueing per `CONTRIBUTING.md`). Document any justified suppressions narrowly with comments.
- **`cargo-deny`**:
  - Add `cargo-deny` to `flake.nix` and add a concise `deny.toml` covering licenses (`GPL-3.0-only` compatibility), sources (crates.io only, no git/unknown registries), bans, and advisories.
  - Run offline checks (`cargo deny check --offline licenses bans sources`) in `just check`, and run online advisory checks (`cargo deny check advisories`) in nightly `.github/workflows/e2e.yml` so the local/merge gate stays offline while new RustSec advisories are still caught daily.
- Note any merge-queue runtime impact in the PR's `## Validation`.
