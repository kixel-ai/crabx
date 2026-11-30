# [S] Embed dependency metadata in release binaries with cargo-auditable

## Goal

Build release archives in the crabx pipeline with `cargo-auditable` so every published binary embeds its compressed Cargo dependency graph at zero runtime cost and can be inspected with `cargo audit bin`.

## Plan

Found 2026-11-29 in a pre-release audit.

Decided 2026-11-29 (maintainer, /quest-plan):

- ✅ Land in `m1` after `pipeline-v1.2.0` is tagged (rejected: bundling into `m0` / `pipeline-v1.2.0`; dropping).

Implementation notes:

- Evaluate how `cargo-auditable` integrates cleanly with both `cargo build` (macOS/Windows) and `cargo-zigbuild zigbuild` (Linux glibc 2.28 / static musl) without relaxing `crabx-build.yml`'s supply-chain bar:
  - Install `cargo-auditable` from a hash-verified source (or pinned release with SHA-256 verification), never an unpinned download.
  - Ensure `--message-format=json-diagnostic-rendered-ansi` and `pipeline.py`'s `compile_error!` target-skip classification (`skipped()` / `rules_out()`) continue working identically on every target.
  - Verify `cargo audit bin` (or `auditable-info`) reads the embedded dependency list from built Linux gnu, Linux musl, macOS, and Windows archives in `crabx-test.yml`.
- Follow `pipeline/README.md`'s release flow for pinning the new pipeline commit once `crabx-test.yml` passes, and dispatch `crabx-test.yml` and `e2e.yml` on the PR branch before queueing.

## Required

- [pipeline-v1.2](/quest/m1/pipeline-v1.2.md) - keep `pipeline-v1.2.0` untouched while its tag is pending
