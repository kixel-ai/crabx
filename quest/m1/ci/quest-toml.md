# [M] Adopt quest.toml and quest.lib.mkFlake

## Goal

crabx declares its `gate` and `nightly` CI tasks and formatting in a root `quest.toml` and builds
its dev shell through `quest.lib.mkFlake`, so `quest test --tier gate --all` runs crabx's full
local gate with Nix, `mbx`, and local task-result caching while `justfile` keeps interactive
local commands (`just run`, `just fix`) and thin delegates (`just ci`, `just check`, `just test`).

Non-goals: adding `tier = "weekly"` tasks or remote task-result caching (deferred to
[stable-promotion](/quest/m1/ci/stable-promotion.md) once `kixel-ai/quest` ships the `weekly`
tier and remote task cache), switching `release.yml` to `stable` or `release-plz` (also in
[stable-promotion](/quest/m1/ci/stable-promotion.md)), and modifying the reusable consumer
pipeline (`crabx.yml`, `crabx-build.yml`, `pipeline/`).

## Plan

Decided 2026-12-10 (maintainer, `/quest-plan` backlog audit):

- ✅ Rescope crabx's CI work in `m1/ci/` around `kixel-ai/quest`'s merged `quest.toml` +
  `main`/`stable` model ([kixel-ai/quest#1158](https://github.com/kixel-ai/quest/pull/1158)) and
  drop the superseded `release-checks-speed.md` quest for now (rejected: keeping the closed
  [kixel-ai/quest#1154](https://github.com/kixel-ai/quest/pull/1154) design on `main`-only
  releases; dropping CI unification entirely).

Guidance:

- crabx's pinned `quest` (`v0.38.0`) already ships `lib.mkFlake` and `quest test` with `gate` and
  `nightly` tiers and local on-disk task-result caching, so this quest needs no quest bump first.
  Do not add `tier = "weekly"` here: pinned `quest` (and `v0.39.3`) does not support it yet and
  would reject the manifest.
- Replace the manual `flake-utils` / `pkgs.mkShell` boilerplate in `flake.nix` with
  `quest.lib.mkFlake`, keeping crabx's `rust-toolchain.toml` and all existing devShell packages
  that the gate tasks and `justfile` invoke directly (`just`, `cargo-nextest`, `cargo-auditable`,
  `jq`, `git`, `gh`, `actionlint`, `zizmor`, `cargo-deny`, `shellcheck`, `shfmt`, `taplo`,
  `nixfmt`, `python3`, `ruff`, `nodejs`, `bun`) since `mkFlake` only adds `quest` and its
  `treefmt` wrapper.
- Define `gate` tasks in `quest.toml` covering everything `just check` and `just test` run today
  (`clippy`, `cargo fmt --check`, `taplo format --check`, `nixfmt --check flake.nix` or
  `quest fmt --check`, `ruff`, `shellcheck`, `shfmt`, `actionlint`, `zizmor`,
  `cargo deny --offline`, `cargo nextest run`, `test_release.py`, `test_pipeline.py`, site node
  tests, and `quest check`).
- Keep `just ci`, `just check`, and `just test` in `justfile` as thin delegates so documented
  contributor and pre-push commands in `AGENTS.md`, `README.md`, and `CONTRIBUTING.md` keep
  working alongside `just run` and `just fix`: `just ci` invokes `quest test --tier gate --all`
  (bare `quest test` defaults to the `pr` tier and diff-based selection skips tasks on a clean
  `main` checkout), and `just check` / `just test` select the lint vs test gate tasks.
- Mark any live-network `nightly` tasks (`advisories`, live `e2e`, deployed site/installer checks)
  `cache = false` so task caching never reuses stale live-service verdicts.
- Update `check.yml` (and `.githooks/pre-push` if still present) to run
  `quest test --tier gate --all` once `quest.toml` is verified locally.
