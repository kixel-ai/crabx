# [S] Reference in-repo actions and workflows with self-repository syntax

## Goal

Every `uses: ./...` in `.github/` uses GitHub's `$/` self-repository syntax, so crabx.yml's archives action resolves to the running crabx commit rather than the `.crabx` checkout, and zizmor's `self-repository` audit is re-enabled in `.github/zizmor.yml`.

## Plan

- Decided 2026-11-30 (maintainer, /quest-run): ✅ keep this follow-up (rejected: drop).
- `$/` needs runner 2.336.0+ (GitHub-hosted runners are current) and isn't available on GitHub Enterprise Server; the pipeline is called from github.com repositories only.
- Changing `crabx*.yml` or `crabx-archives/` means dispatching `crabx-test.yml` and `release-checks.yml` before queueing, per `CONTRIBUTING.md`.

## Parked

- until actionlint accepts `$/` (rhysd/actionlint#711) and nixpkgs ships that release - `just check` runs actionlint, which rejects it today
