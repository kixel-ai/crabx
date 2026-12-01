# [M] Run release checks on the exact commit every release publishes

## Goal

crabx owns one reusable `.github/workflows/release-checks.yml` that holds its release checks:
its nightly suites minus interop and weekly-only suites, which today means `e2e.yml`'s jobs
that test the commit itself. Every path that publishes a crabx release runs it on the exact
commit it publishes and publishes only when it passes:

- `release.yml`'s direct cut, whether triggered by a push to `main`, the daily cron, or a
  dispatch, calls `release-checks.yml` on its own commit before the `crate` job, and every
  publishing job depends on it.
- A release pull request runs it on its merge-queue candidate. crabx has none yet: it has no
  release-plz, no `release` branch, and no backports. `RISK.md` (new; crabx has none) gets a
  `## Releases` section that says so in prose and lists no patterns. A future release
  pull request flow then adds its pattern there and goes through kixel-ai/quest's
  release-candidate queue path.

Non-goals:

- Making the checks fast ([release checks speed](/quest/m0/ci/release-checks-speed.md)).
- The 6-hourly batch, which calls the same `release-checks.yml` as a signal suite
  ([nightly batch](/quest/m0/ci/nightly-batch.md)).
- `site.yml`'s Pages deploy. It publishes no version: it ships `main`'s installers, which
  `CONTRIBUTING.md` already has dispatched through `e2e.yml` before queueing.
- The `crabx.yml` pipeline that consumers run in their own repositories.

## Plan

Decided 2026-12-01 (maintainer, the cross-repo release model in kixel-ai/quest's
`quest/m0/ci/release-candidate-checks.md`, [kixel-ai/quest#1154](https://github.com/kixel-ai/quest/pull/1154)),
superseding the 2026-11-30 decision that releases publish only a nightly-green `main`
commit:

- ✅ Every release candidate runs the repository's release checks on itself before it ships or
  lands (rejected: releasing only a commit a scheduled batch found green, which would carry
  verdicts across commits).
- ✅ The release checks are one reusable `release-checks.yml` this repository owns: its
  nightly suites minus interop and weekly-only suites (rejected: gating on interop or weekly
  suites, which stay signal).
- ✅ A release pull request is one whose source or target matches `RISK.md`'s `## Releases`:
  a release-plz pull request into `main`, a `main -> release` promotion, or a backport into
  `release`. The merge queue builds it alone and runs `release-checks.yml` on that candidate
  ("run the nightly after hitting the merge button"). A direct cut (a cron, tag, or dispatch
  publish) calls `release-checks.yml` on the commit it publishes, before publishing.
- ✅ Aim the release checks at about 20 minutes, without a hard gate.

What `release-checks.yml` holds (agent, from `e2e.yml` at d73e176): `plan`, `build` (every
target through `crabx-build.yml`), the `e2e` legs, `pack`, `install`, `test` (macOS and
Windows), `install-sh` (both steps), `install-ps1` without its "Deployed installer" step, and
`advisories`, whose live RustSec query checks the lockfile that ships. The `site` job and
the "Deployed installer" step test what Pages serves, not this commit, so they move to the
batch's `deployed` suite.

Guidance:

- Every job in `release-checks.yml` and every publishing job in `release.yml` checks out the
  workflow's own commit (`github.sha`), with no ref chosen at run time. The cut never selects
  another commit, so the checked commit is the published one.
- Call it only when `release.py crate` plans a new version (`publish == 'true'`), in place of
  today's `check` job (`crabx-dry-run.yml`), so each target builds once per release run.
  Either fold the dry run's pipeline planning into `release-checks.yml`'s build, or have its
  build go through `crabx-dry-run.yml`. Record which one in the PR.
- Backfills: when no new version is planned, `binaries` still backfills archives for a
  crates.io version that a failed run left incomplete, and `npm-plan` picks the newest stable
  crates.io version. Each such version was published to crates.io only after release checks
  passed on its own source commit, so a backfill finishes a checked release and needs no
  rerun. Before this lands, check that every published version is complete (0.3.1's
  [release run](https://github.com/kixel-ai/crabx/actions/runs/46506649771) passed), so no
  backfill ever finishes a version that was cut before this gate.
- Verify on the real surface: dispatch `release.yml` on a branch with publishing disabled by
  the environment rule (only `main` may deploy) and confirm `release-checks.yml` runs on that
  commit. Then check that a release-checks failure skips `crate`, `binaries`, and `npm`.

## Related

- [Nightly batch](/quest/m0/ci/nightly-batch.md) - the signal-only batches
- [Drop x86_64 macOS](/quest/m0/ci/drop-intel-macos.md) - removes the `macos-15-intel` leg
  from these checks
