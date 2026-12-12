# [M] Audit dependencies

## Goal

Audit dependencies, vendored forks, pinned toolchains, and workflow actions for outdated or vulnerable versions, plan follow-up upgrades, and update the baseline for the next run.

## Plan

- Baseline: the last run covered through 2026-11-23; look for releases after it.
- Dependabot tracks Cargo, rust-toolchain.toml, flake.lock, GitHub Actions (including `.github/actions/*`), and the pipeline's pip pins in `pipeline/requirements.txt`, each with a 7-day cooldown, so most bumps arrive as its PRs. Spend the run on what it cannot see: release notes, the binstalk-fetchers fork in `vendor/`, the setup-python and setup-node versions in the workflows, the cargo-auditable pin (`AUDITABLE` in `pipeline/pipeline.py`), and the runner images in `pipeline/pipeline.py`'s `TARGETS`.
- Check first: the fork's drift from cargo-bins/cargo-binstall, compared by commit from the revision `vendor/README.md` names, and whether upstream has taken its resolver-capacity fix.
- Check whether crates on crates.io use [one release archive per binary](https://github.com/cargo-bins/cargo-binstall/blob/e69b6ac6d20c3a0af99cc49f476079138df91e7d/SUPPORT.md#one-package-per-binary). crabx currently treats those URLs as misses. If crates use them, scope how to verify and stage their archives as one install.

## Role

- advice

## Required

- [m1](/quest/m1/README.md) - the audit runs once per milestone
