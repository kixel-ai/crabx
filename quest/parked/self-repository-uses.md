# [S] Reference in-repo actions and workflows with self-repository syntax

## Goal

Every `uses: ./...` in `.github/` uses GitHub's `$/` self-repository syntax, so `crabx.yml`'s
archives action resolves to the running crabx commit rather than the `.crabx` checkout, and
zizmor's `self-repository` audit is re-enabled in `.github/zizmor.yml`.

## Plan

- Decided 2026-11-30 (maintainer, `/quest-run`): ✅ keep this follow-up (rejected: drop).
- Decided 2026-12-10 (maintainer, `/quest-plan` backlog audit): ✅ move from `m1` to `parked` so
  this upstream-blocked quest does not permanently deadlock `m2`'s recurring audits (rejected:
  convert to a GitHub issue; move to `m2`).
- `$/` needs runner 2.336.0+ (GitHub-hosted runners are current) and isn't available on GitHub
  Enterprise Server; the pipeline is called from github.com repositories only.
- Changing `crabx*.yml` or `crabx-archives/` means dispatching `crabx-test.yml` and
  `release-checks.yml` before queueing, per `CONTRIBUTING.md`, and cutting a subsequent
  `pipeline-v*` pin bump since both are in `release.py`'s `PIPELINE_FILES`.

## Waiting

- actionlint and nixpkgs: until actionlint accepts `$/` ([rhysd/actionlint#711](https://github.com/rhysd/actionlint/issues/711)) and nixpkgs ships that release - `just check` runs actionlint, which rejects it today
