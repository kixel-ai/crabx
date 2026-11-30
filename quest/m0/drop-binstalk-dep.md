# [S] Drop unused top-level binstalk and miette dependencies

## Goal

Remove the top-level `binstalk` and `miette` dependencies from `Cargo.toml` so crabx no longer compiles duplicate upstream `binstalk-fetchers`, `binstalk-registry`, or unused terminal-diagnostic crates.

## Plan

Found 2026-11-29 in a pre-release audit.

Decided 2026-11-29 (maintainer, /quest-plan):

- ✅ Drop `binstalk` and `miette` in `m0` before site promotion (rejected: deferring to `m1`; keeping `binstalk`).
- ✅ Keep `vendor/`'s upstream surface otherwise intact (such as quickinstall's unused `report()`), matching the exclusion in [audit-code](/quest/m2/audit-code.md).

Implementation notes:

- `crabx` uses top-level `binstalk` for only three items:
  1. `binstalk::TARGET`: replace with a minimal `build.rs` emitting `cargo:rustc-env=TARGET={}` (and include `/build.rs` in `Cargo.toml`'s `package.include` list so `cargo package` / `cargo install` work!). Update every usage across `src/` (`cache.rs`, `install.rs`, `network.rs`) and `tests/` (`tests/ctrl_c.rs:83`, `tests/execute.rs`, `tests/launcher.rs:58`) to `env!("TARGET")`.
  2. `binstalk::manifests::cargo_toml_binstall::{Meta, CompressionFmt, PkgFmt, PkgFmtDecomposed, TarBasedFmt}` (used in `src/registry.rs`, `src/archive.rs`, and `src/install.rs:925-926`): import directly from `binstalk_types::cargo_toml_binstall`, which is already a direct dependency.
  3. `binstalk::helpers::tasks::AutoAbortJoinHandle` (used in `src/install.rs:17`): use a small local helper or reuse the one already in `vendor/binstalk-fetchers/src/common.rs`.
- Remove `miette` from `Cargo.toml` and remove `miette::Diagnostic` derives/attributes from `vendor/binstalk-fetchers/src/lib.rs`, documenting the local change in `vendor/README.md` (`crabx` uses `anyhow` everywhere and never renders `miette` diagnostics).
- Update both stale `Cargo.toml` comments mentioning `binstalk-registry` (lines 25 and 49, for `cargo_toml` and `jiff`), and check `Cargo.lock` MSRV before touching `rust-version` or `rust-toolchain.toml`.
- Verify `cargo package --locked` and `just ci` pass, and confirm `cargo tree` no longer contains `binstalk`, upstream `binstalk-fetchers`, `binstalk-registry`, `cargo-toml-workspace`, `command-group`, `detect-targets`, `jobslot`, or `miette`.
