# [M] Adopt quest.toml and quest.lib.mkFlake

## Goal

crabx declares its CI and formatting tasks in a root `quest.toml` and builds its dev shell through
`quest.lib.mkFlake`, so `quest test` runs crabx's gate, nightly, and weekly suites with shared
Nix/`mbx`/task-result caching while `justfile` keeps only interactive local commands (`just run`,
`just fix`).

Non-goals: switching `release.yml` to `stable` or `release-plz` (handled in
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

- crabx's pinned `quest` (`v0.38.0`) already ships `lib.mkFlake` and `quest test`, so this quest
  needs no quest bump first.
- Replace the manual `flake-utils` / `pkgs.mkShell` boilerplate in `flake.nix` with
  `quest.lib.mkFlake`, keeping crabx's extra tools (`cargo-auditable`, `cargo-deny`, `python3`,
  `ruff`, `nodejs`, `bun`, `gh`) and `rust-toolchain.toml`.
- Define crabx's gate tasks (`clippy`, `fmt`, `ruff`, `shellcheck`, `shfmt`, `actionlint`,
  `zizmor`, `cargo deny --offline`, `nextest`, `test_release.py`, `test_pipeline.py`, site node
  tests, `quest check`) in `quest.toml` and keep `justfile` thin (interactive `just run`,
  `just fix`, and delegating `just ci` / `just check` / `just test` if retained for contributors).
- Mark live-network tasks (`advisories`, live `e2e`, deployed site/installer checks) `cache = false`
  so remote task caching never reuses stale live-service verdicts.
- Update `check.yml` (and `.githooks/pre-push` if still present) to run through `quest test` once
  `quest.toml` is verified locally.
