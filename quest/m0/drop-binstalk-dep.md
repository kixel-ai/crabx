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
  1. `binstalk::TARGET`: replace with a minimal `build.rs` emitting `cargo:rustc-env=TARGET={}` (and include `/build.rs` in `Cargo.toml`'s `package.include` list so `cargo package` / `cargo install` work!).
  2. `binstalk::manifests::cargo_toml_binstall::{Meta, CompressionFmt, PkgFmt, PkgFmtDecomposed, TarBasedFmt}`: import directly from `binstalk_types::cargo_toml_binstall`, which is already a direct dependency.
  3. `binstalk::helpers::tasks::AutoAbortJoinHandle`: use a small local helper (or reuse the one already in `vendor/binstalk-fetchers/src/common.rs`).
- Remove `miette` from `Cargo.toml` and remove `miette::Diagnostic` derives/attributes from `vendor/binstalk-fetchers/src/lib.rs`, documenting the local change in `vendor/README.md` (`crabx` uses `anyhow` everywhere and never renders `miette` diagnostics).
- Update stale `Cargo.toml` comments mentioning `binstalk-registry` and `rust-toolchain.toml` if `binstalk-types` / `binstalk-bins` / `binstalk-downloader` still require 1.100 (check `Cargo.lock` MSRV before touching `rust-version`).
- Verify `cargo package --locked` and `just ci` pass, and confirm `cargo tree` no longer contains `binstalk`, upstream `binstalk-fetchers`, `binstalk-registry`, `cargo-toml-workspace`, `command-group`, `detect-targets`, `jobslot`, or `miette`.
