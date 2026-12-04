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
batch's `deployed` suite. `install-sh` and `install-ps1` run this commit's installers, which
download the previous published release's binary, so they check the installers, not the
candidate binary; the `e2e` legs and `install` cover the candidate.

Guidance:

- Call it only when `release.py crate` plans a new version (`publish == 'true'`), in place of
  today's `check` job (`crabx-dry-run.yml`), so each target builds once per release run. Plan
  its build through `release.py nightly`, the one entry point release runs and batches share
  (see [release checks speed](/quest/m0/ci/release-checks-speed.md)). Two of the dry run's
  checks move into the release checks with it:
  - Discovery: `release.py nightly` hardcodes crabx's build item, so the checks' `plan` also
    runs `pipeline.py dry-run`'s discovery and fails unless it finds crabx at this version
    on every target. Otherwise a manifest the pipeline won't discover, such as a typo in
    `package.repository`, reaches crates.io and leaves `binaries` nothing to build.
  - `verify` (no target skipped): crabx builds on every target, so a skip record fails them.
- Name the checks' builds apart from the pipeline's. `crabx-build.yml` names its job and
  artifact `crabx-<crate>@<version>@<target>` whenever it uploads, and the pipeline's
  `inventory` (`pipeline/pipeline.py`) refuses a run holding two artifacts of one name.
  `binaries` shares the release run, so uploading under the pipeline's names would fail it
  after crates.io already holds the version, and uploading nothing (the dry run's way) would
  leave the `e2e` legs and `pack` no archives. Give `crabx-build.yml` a name-prefix input
  that applies only when it uploads (default `crabx`, so consumers' builds keep their names),
  keeping `check-` for builds with `upload: false`, whose job names the dry run's `verify`
  looks up. Have the checks upload under another prefix that their `e2e` legs and `pack`
  download.
- Every job in `release-checks.yml`, and `package` and `crate` in `release.yml`, check out the
  workflow's own commit (`github.sha`), with no ref chosen at run time. The cut never selects
  another commit, so the checked commit is the one crates.io publishes. Two jobs that finish a
  published version fall outside that rule:
  - `binaries` runs the pipeline at its pinned `pipeline-v*` commit, which builds each
    crates.io version at its published commit. The checks build with this commit's
    `pipeline/`, so they test what `binaries` runs only while the two match. Bump the pin
    (`release.yml`, `src/binaries.yml`, `pipeline/README.md`) together with each change to
    the pipeline: cut the `pipeline-v*` tag, then bump. `release.py crate` refuses to plan a
    new version while the build-relevant files (`pipeline/*.py`, `pipeline/requirements.txt`,
    `crabx-build.yml`, `crabx.yml`, `.github/actions/crabx-archives/`) differ from the pinned
    commit's, naming the bump. It compares only those, since `pipeline/README.md` names the
    pin and so never matches the pinned commit's.
  - Before each pin bump or change to the target lists (`TARGETS`, `NPM_TARGETS`), check that
    every published version is complete, as below. A later pin would otherwise backfill an
    incomplete version with build and target rules its checks never ran.
  - npm publishing must take `npm/crabx.js`, `README.md`, `LICENSE`, and `NPM_TARGETS` from
    the source commit of the version it publishes (its `crabx-v<version>` tag). Today
    `release.py` reads them from this checkout, so resolve them from the tag throughout:
    `npm-plan`'s missing-package check, archive download and verification, packing, and the
    final availability wait. Pin that in `test_release.py`. A backfill of an older version
    then ships the launcher and platform packages that version's checks ran, even after
    [drop x86_64 macOS](/quest/m0/ci/drop-intel-macos.md) changes the list.
- Backfills: when no new version is planned, `binaries` still backfills archives for a
  crates.io version that a failed run left incomplete, and `npm-plan` picks the newest stable
  crates.io version. Each such version was published to crates.io only after release checks
  passed on its own source commit, so a backfill finishes a checked release and needs no
  rerun. A failed check blocks only the new version: `binaries` runs on `!failure()` today,
  which a failed check would trip. Have it need `plan` directly and run only when `plan`
  succeeded and `crate` succeeded or was skipped. `crate` is skipped, not failed, after a
  failed `plan`, so checking `crate` alone would backfill after `plan` refused, such as on a
  bare `vX.Y.Z` tag clash or the pin check above. Before this lands, check that every published version is complete (0.3.1's
  [release run](https://github.com/kixel-ai/crabx/actions/runs/46506649771) passed), so no
  backfill ever finishes a version that was cut before this gate.
- Branch validation never publishes. `binaries` holds `contents: write` with no environment, so
  guard it to `refs/heads/main`, as `crate` and `npm` are through their environments.
  `release-checks.yml` also takes `workflow_dispatch`, the check-only run for a branch.
- Verify on the real surface: dispatch `release-checks.yml` on the branch, and confirm it runs
  on that commit and uploads no artifact under the pipeline's names. Pin in `test_release.py`
  that `crate` needs the checks, and that `binaries` needs a successful `plan` and runs only on
  `main`.

## Related

- [Nightly batch](/quest/m0/ci/nightly-batch.md) - the signal-only batches
- [Drop x86_64 macOS](/quest/m0/ci/drop-intel-macos.md) - removes the `macos-15-intel` leg
  from these checks
