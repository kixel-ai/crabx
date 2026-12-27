# [L] Audit invariants

## Goal

Audit repository invariants and hostile-input parser boundaries, propose or plan follow-up property tests or fuzz targets, and update the baseline for the next run.

## Plan

Baseline from the `m1` run ([kixel-ai/crabx#214](https://github.com/kixel-ai/crabx/pull/214)), auditing `main` at `23746d5` (including offline SPDX notices from `pipeline/spdx.zip` in PR #208 and Windows launcher `dunce::simplified` display paths in PR #206):

- The [invariant-to-test matrix](/SECURITY.md#invariant-to-test-matrix) links security checks and hostile-input parsers to their code and offline tests. Run `just ci` for the local suites. `release-checks.yml` also runs the Windows display-path tests and PowerShell redirect checks.
- Priority hostile-input parser boundaries verified in `m1`:
  - `src/archive.rs`: `archive::extract` — tar/zip link skipping and zip traversal/duplicate unit tests added inline in #214; `liblzma` unbounded `memlimit` filed as [kixel-ai/crabx#216](https://github.com/kixel-ai/crabx/issues/216) and zip `sanitized_name` handling filed as [kixel-ai/crabx#218](https://github.com/kixel-ai/crabx/issues/218); property tests proposed in [kixel-ai/crabx#219](https://github.com/kixel-ai/crabx/issues/219).
  - `src/install.rs`: `elf_interpreter` — `aarch64`, unknown-target, big-endian, and `u64::MAX` offset overflow unit checks added inline in #214; property tests proposed in [kixel-ai/crabx#219](https://github.com/kixel-ai/crabx/issues/219).
  - `src/registry.rs` and `src/registry/checksum.rs` cover the `TARGETS` (4096) limit and the index checksum check before gzip decompression.
  - `src/origin.rs`: `origin::resolve` and `origin::other_release` — trailing DNS dot host-normalization gap (`github.com.`, `*.githubusercontent.com.`) under `rustls-webpki` filed as [kixel-ai/crabx#215](https://github.com/kixel-ai/crabx/issues/215); property tests proposed in [kixel-ai/crabx#220](https://github.com/kixel-ai/crabx/issues/220).
  - `src/trust/verification.rs` covers the archive verification deadline and empty pages with a recognized next link. `src/trust/differential.rs` compares `verify_bundle` with `gh attestation verify`. [kixel-ai/crabx#220](https://github.com/kixel-ai/crabx/issues/220) proposes property tests for `next_page`, `external_bundle` and malformed JSON/DSSE/SLSA.
  - `pipeline/pipeline.py`: `skipped` / `rules_out` (compiler-differential in `test_pipeline.py`), `split_body`, `valid_skip`, `collect`, and offline `spdx()` — four hostile-input parser edge cases filed as [kixel-ai/crabx#217](https://github.com/kixel-ai/crabx/issues/217); property tests proposed in [kixel-ai/crabx#221](https://github.com/kixel-ai/crabx/issues/221).

Check first on the `m2` run:

- Start from `git diff 23746d5 -- src/ vendor/ pipeline/ release.py install.sh install.ps1 npm/ site/link.js .github/ Cargo.toml Cargo.lock tests/ test_release.py` and verify every new or changed invariant, pinned parser dependency, and test boundary.
- Confirm that the `m1` hardening and property-test follow-ups (#215-#221) landed and that `SECURITY.md`'s invariant-to-test matrix reflects the current tests and any `stable`-promotion trust changes from `/quest/m1/ci/stable-promotion.md`.

## Role

- advice

## Required

- [m1](/quest/m1/README.md) - the audit runs once per milestone
