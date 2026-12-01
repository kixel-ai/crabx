# [S] Batch the nightly every 6 hours and release only nightly-green commits

## Goal

crabx adopts kixel-ai/quest's shared nightly batch and nightly-green check
(kixel-ai/quest's `quest/m0/ci/nightly-batch.md`, planned in
[kixel-ai/quest#1150](https://github.com/kixel-ai/quest/pull/1150)):

- One nightly entry workflow runs every 6 hours and calls crabx's other scheduled suites as
  reusable workflows. Its batch step cancels its own run when the newest scheduled run that
  tested something already tested the current `main` commit. Otherwise it tests the commits
  since that run, and writes the range to the job summary.
- Every release path publishes only a `main` commit whose full nightly passed on exactly that
  commit.

Non-goals: building the shared batch and nightly-green pieces (kixel-ai/quest's quest), the
`crabx` pipeline's own `schedule` trigger in consumers' repositories (`crabx.yml`, which
`crabx init` writes for them), and fixing red suites
([retry-transient-http](/quest/m0/retry-transient-http.md) owns the live one).

## Plan

Decided 2026-11-30 (maintainer, `/quest-plan` of the cross-repo CI plan in kixel-ai/dotfiles):

- ✅ Move every repository, crabx included, to the 6 h cadence now, red nightlies included
  (rejected: moving each repository only once its nightly is green; waiting for Kixel Quest to
  coalesce runs itself).
- ✅ A red nightly blocks releases until it's fixed. There is no quarantine list, so every red
  scheduled workflow or job gets fixed or deliberately removed (rejected: a quarantine list
  of known-flaky jobs).
- ✅ Every release path publishes only a nightly-green `main` commit (rejected: releasing
  any commit the merge queue passed).

crabx today, as of `main` at d73e176:

- `e2e.yml` is the only scheduled suite (`cron: '17 9 * * *'`, plus `workflow_dispatch` that
  `CONTRIBUTING.md` uses on branches). Its concurrency is `e2e-${{ github.ref }}` with
  `cancel-in-progress: true`.
- `release.yml` is the only release path. It runs on push to `main`, on `cron: '41 7 * * *'`,
  and on dispatch, and it publishes whenever `main` carries a version crates.io lacks
  (`release.py crate`). crabx has no release-plz, no tag trigger, and no `release` branch.
- `check.yml` (`just ci` after each push) and `site.yml` (Pages deploy) aren't scheduled and
  stay as they are.

Guidance (agent, from the code; follow kixel-ai/quest's quest wherever it is more specific):

- Make `e2e.yml` the entry workflow itself instead of wrapping it, since it's the only
  scheduled suite. Any later scheduled suite joins it as a reusable workflow it calls, never
  as a separately scheduled workflow, so every suite tests the same commit.
- Set its schedule to every 6 hours and make the batch step its first job, running only on
  `schedule` events. Dispatches on branches keep running unbatched, and they never count as
  tested. Only the batch job gets `actions: write`. On `main`, switch to the shared concurrency
  rule (one group, `cancel-in-progress: false`).
- `release.yml`: drop the push trigger, because a commit just merged hasn't had a nightly. The
  cron cut checks out the newest nightly-green `main` commit that the nightly-green check names
  and runs `release.py crate` there. A dispatch fails on a commit that isn't green. Fix the
  stale cron comments in both workflows. They order `e2e.yml` after the release to check the
  new release the same morning, which a gate on the nightly reverses. The deployed-installer
  and `site` jobs keep testing what Pages and the latest release serve.
- Verify on the real surface: a second scheduled run with `main` unchanged cancels itself, the
  cron cut publishes nothing or the newest green commit, and a dispatch on a red commit fails.
  Dispatch `e2e.yml` on the branch before queueing, per `CONTRIBUTING.md`.

## Waiting

- kixel-ai/quest: quest/m0/ci/nightly-batch.md lands; check it is deleted on main

## Related

- [Retry transient HTTP errors](/quest/m0/retry-transient-http.md) - the live red e2e cause,
  which blocks every release once this gate lands
