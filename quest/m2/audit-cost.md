# [L] Audit build and CI cost

## Goal

Audit build, test, and CI cost across the repository, propose concrete reductions or plan follow-up quests for regressions, and update the baseline for the next run.

## Plan

Baseline, from the run in [kixel-ai/crabx#7](https://github.com/kixel-ai/crabx/pull/7) (updated after `0.3.1` and [kixel-ai/crabx#154](https://github.com/kixel-ai/crabx/pull/154) / [kixel-ai/crabx#158](https://github.com/kixel-ai/crabx/pull/158)).
CI figures are GitHub-hosted runners' own job and step times; local ones are `fedora` (24 CPUs) at a 1-minute load of 20 to 34, so compare their ratios, not their seconds.

- `check` on `ubuntu-24.04`, a post-merge run on `main`: 136 s cold (`17eb692`) and 72 s on a cache hit (`9701f4a`): dev shell 40 s, clippy 3 s, test build 4 s. The cache is 506 MB, saved only by `main`, keyed on `Cargo.toml`, `Cargo.lock`, `rust-toolchain.toml`, and `flake.lock`.
- `release-checks.yml` (which replaced `crabx-dry-run.yml` in `release.yml`, and dropped x86_64 macOS to 7 targets in [kixel-ai/crabx#158](https://github.com/kixel-ai/crabx/pull/158)): ~10 min wall time on GitHub-hosted runners (`0.3.1`, [46529599711](https://github.com/kixel-ai/crabx/actions/runs/46529599711): 589 s; critical path `plan` -> Windows build ~7 min -> arm64 Windows `e2e` ~2.5 min -> `pack`/`install`).
- Build, at `f1d6151`: cold clippy 21 s, then the test build 15 s; after an edit to `src/cache.rs`, `cargo build` 1.8 s, clippy 7.7 s, the test build 8.5 s. A cold release build was 32 to 37 s, most of its CPU time in aws-lc-sys (18 s), jiff (14 s), and zstd-sys (12 s); with the release profile's `lto = "fat"` and `codegen-units = 1` it is 90 s.
- Size, x86_64-unknown-linux-gnu built by `pipeline.py build` (zigbuild against glibc 2.28), stripped: `crabx` 11,495,336 bytes, 5,025,359 as the `.tgz` it archives.

Check first:

- Measure the current shipped `0.3.x` release archives and `release.yml` wall time (now that `release-checks.yml` replaced the dry run and 7 targets build).
- Measure dev/test compile CPU and `syn` duplication before acting on [kixel-ai/crabx#164](https://github.com/kixel-ai/crabx/issues/164).
- Whether `check`'s cache still hits: a run whose manifest and lockfile match the last saved key restores it in about 7 s. Each push to `main` that changes the manifest or the lockfile, as Dependabot's Cargo bumps do, runs cold and saves another 506 MB against the repository's 10 GB.

Tried and rejected:

- `lto = "thin"`: no smaller (15,082,616 bytes) and no faster to build.
- `opt-level = "s"` on top of fat LTO: smaller still (7.9 MB, 3.7 MB as a `.tgz`), but it trades runtime, and the maintainer chose build time as the only cost.
- A cache for release builds: an attested binary must not be built from a cache another run wrote.
- Caching `/nix/store` for the dev shell's 40 s: restoring gigabytes costs about what substituting them does, and it adds a third-party action to `check`.
- Skipping the Rust steps for changes that can't affect them: on a cache hit they are 7 s.
- Dropping crabx's own artifacts from the cache with `cargo clean -p crabx` before the save: they are 138 MiB of 949 MiB of `target`, a tenth of it compressed, for one more step.
- A `restore-keys` fallback for the cargo cache: `main` would save stale artifacts with each new lockfile.

## Role

- advice

## Required

- [m1](/quest/m1/README.md) - the milestone the last run sat in, so the audit runs once per milestone
