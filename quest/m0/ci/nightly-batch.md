# [S] Run the nightly as 6-hourly batches scoped to what changed

## Goal

crabx adopts kixel-ai/quest's shared nightly batch step (kixel-ai/quest's
`quest/m0/ci/nightly-batch.md`, planned in
[kixel-ai/quest#1150](https://github.com/kixel-ai/quest/pull/1150) and rescoped in
[kixel-ai/quest#1154](https://github.com/kixel-ai/quest/pull/1154)):

- `e2e.yml` becomes crabx's single nightly entry workflow, scheduled every 6 hours. It calls
  each suite as a reusable workflow. Each suite declares its inputs and a tier, `batch` or
  `weekly`.
- The batch step runs first and selects the suites whose inputs changed since that suite's
  newest tested run, plus any `weekly` suite that is due. It cancels its own run when it
  selects none. It writes each selected suite's `base..head` range to the job summary.
- Each suite raises and clears its own alert.

Batches are signal only: no release reads their results.
[Release checks](/quest/m0/ci/release-checks.md) gate releases instead.

Non-goals: building the shared batch step (kixel-ai/quest's quest), and alerting itself
(kixel-ai/quest's `quest/m0/alerts/ci-runs.md`, which keys an entry workflow's incidents by
called workflow).

## Plan

Decided 2026-11-30 (maintainer, `/quest-plan` of the cross-repo CI plan in kixel-ai/dotfiles):

- ✅ Move every repository, crabx included, to the 6 h cadence now, red nightlies included
  (rejected: moving each repository only once its nightly is green; waiting for Kixel Quest to
  coalesce runs itself).
- ✅ No quarantine list: every red scheduled workflow or job gets fixed or deliberately removed
  (rejected: a quarantine list of known-flaky jobs).

Decided 2026-12-01 (maintainer, the cross-repo release model in
[kixel-ai/quest#1154](https://github.com/kixel-ai/quest/pull/1154)), superseding the
2026-11-30 decisions that a red nightly blocks releases and that every release ships only a
nightly-green commit:

- ✅ Batches are signal and alerts only. Each suite runs only when its inputs changed, and
  alerts are kept per suite (rejected: a nightly-green check that releases read, which, with
  scoped suites, would carry verdicts across commits).
- ✅ Weekly suites are signal only, and interop is never a release gate.

crabx today, as of `main` at d73e176: `e2e.yml` is the only scheduled check workflow
(`cron: '17 9 * * *'`, plus the `workflow_dispatch` that `CONTRIBUTING.md` uses on branches).
`release.yml` also runs daily (`cron: '41 7 * * *'`), but it publishes rather than checks, and
it stays on its own schedule: [release checks](/quest/m0/ci/release-checks.md) gate it.
`e2e.yml`'s concurrency is `e2e-${{ github.ref }}` with `cancel-in-progress: true`. crabx has no
interop, mutants, miri, fuzz, or bench suites.

Guidance (agent, from the code; follow kixel-ai/quest's quest wherever it is more specific):

- Suites `e2e.yml` calls:
  - `release-checks.yml`, in the `batch` tier. Its inputs are everything a release ships or
    checks: `src/`, `Cargo.*`, `build.rs`, `pipeline/`, `release.py`, `npm/`, `install.sh`,
    `install.ps1`, `tests/`, `test_release.py`, `vendor/`, `rust-toolchain.toml`, `deny.toml`,
    `flake.*`, `.config/`, `README.md`, `LICENSE`, `justfile`, and `.github/`.
  - A `deployed` suite, in the `weekly` tier, holding what tests the live site rather than this
    commit: the `site` job and `install-ps1`'s "Deployed installer" step. Its inputs are the
    `paths` that redeploy `site.yml` (`site/**`, `install.sh`, `install.ps1`,
    `src/binaries.yml`, `assets/logo/logo-on-dark.svg`, `.github/workflows/site.yml`), so a
    red run reruns once a change to them lands.
  - An `advisories` suite, in the `weekly` tier, so a new RustSec advisory against an
    unchanged lockfile still surfaces: the batch tier reruns `release-checks.yml` only when
    its inputs change. Move the `advisories` job into its own reusable `advisories.yml`, which
    `release-checks.yml` and `e2e.yml` both call, rather than copying it. Give
    `release-checks.yml` an input that skips its `advisories` call, set when `e2e.yml` calls
    it, so a RustSec failure raises one alert, under the `advisories` suite, and its weekly
    pass clears it. Release runs leave the input unset and keep the check.
  - Any later scheduled suite joins `e2e.yml` as another called workflow, never as a separately
    scheduled one.
- Every suite job `needs` the batch job and runs only when the batch job selected its suite.
  A manual dispatch skips the batch job and still runs everything: dispatches on branches stay
  unbatched, and the shared step never counts them as tested. A job whose `needs` was skipped
  is skipped too unless its `if:` calls a status function, so spell the condition out, with
  the selection output named as kixel-ai/quest's step names it:
  `${{ !cancelled() && (github.event_name == 'workflow_dispatch' || (needs.batch.result ==
  'success' && contains(fromJSON(needs.batch.outputs.suites), 'release-checks'))) }}`.
- Only the batch job gets `actions: write`. On `main`, switch concurrency to the shared rule:
  one group per workflow, `cancel-in-progress: false`.
- Fix the cron comments. `e2e.yml` says it runs "after release.yml's nightly run", which no
  longer holds once releases run their own checks.
- Verify on the real surface: a second scheduled run with `main` unchanged cancels itself, and
  a `main` that moved only in `quest/` or `site/` runs only the suites those paths feed.

## Required

- [Release checks](/quest/m0/ci/release-checks.md) - `e2e.yml` calls the `release-checks.yml`
  it creates

## Waiting

- kixel-ai/quest: quest/m0/ci/nightly-batch.md lands; check it is deleted on main

## Related

- [Retry transient HTTP errors](/quest/m0/ci/retry-transient-http.md) - the live red e2e cause
