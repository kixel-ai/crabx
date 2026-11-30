# [S] Add --no-build and CRABX_NO_BUILD fail-fast mode

## Goal

Add a `--no-build` flag and `CRABX_NO_BUILD` environment variable that refuse falling back to `cargo install --locked` when no usable prebuilt release exists for the host, while still allowing unattested author releases (unlike `--require-attestation`), so agents and CI can fail fast instead of spending minutes compiling from source.

## Plan

Found 2026-11-29 in a pre-release audit.

Decided 2026-11-29 (maintainer, /quest-plan):

- ✅ Add both `--no-build` CLI flag and `CRABX_NO_BUILD` environment variable, conflicting with `--build` and persisted by `crabx install` (rejected: CLI flag only without env var; dropping `--no-build`).
- ✅ Land in `m1` after `m0` (rejected: `m0`).

Implementation notes:

- **Update `AGENTS.md`** (mandatory): amend the `Required` rule (`AGENTS.md:6`), which currently says only a trust failure or `--require-attestation` may refuse the compile fallback, to name `--no-build` / `CRABX_NO_BUILD` as the third allowed refusal.
- In `src/cli.rs`:
  - Add `--no-build` (`conflicts_with = "build"`).
  - Resolve `no_build()` from the flag or `CRABX_NO_BUILD` (strictly parse accepted values such as `1`/`true` vs `0`/`false`/unset, failing loud on malformed or non-UTF-8 values, matching `minimum_release_age()`'s strictness; fail loud if `--build` is combined with `CRABX_NO_BUILD=1`).
- In `src/install.rs`, `src/cache.rs`, `src/network.rs`:
  - When `no_build` is active and `fetch(...)` returns `Ok(None)` (or on musl Linux), return an explicit error naming the crate, version, target, and a working recovery command: when `CRABX_NO_BUILD` enabled it, tell callers to unset `CRABX_NO_BUILD` (or set `CRABX_NO_BUILD=0`) before retrying with `--build` (since `--build` conflicts with `CRABX_NO_BUILD=1`); when `--no-build` enabled it, tell callers to pass `--build` without `--no-build`.
  - Refuse running a cached `cache::FALLBACK` source build when `no_build` is active (mirroring how `--require-attestation` refuses cached fallback builds, and letting an unpinned run choose an older prebuilt release if one exists and refresh the newest in the background).
  - Carry `--no-build` in `network::refresh_command` and keep its background refresh failure separate (or scoped appropriately) so a `--no-build` refresh failure does not hide or collide with a default refresh.
- In `src/launcher.rs`:
  - Persist `--no-build` in launcher args when passed to `crabx install --no-build ...` (just like `--require-attestation`), and reject installing a crate with no usable prebuilt binary under `--no-build` / `CRABX_NO_BUILD=1`.
- Update `README.md` and add offline unit/integration tests in `src/cli.rs`, `tests/execute.rs`, and `tests/launcher.rs`.

## Required

- [binary-named-launchers](/quest/m0/binary-named-launchers.md) - touches `src/launcher.rs` install flow
