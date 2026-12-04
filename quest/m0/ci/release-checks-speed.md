# [M] Run release checks on our runners with caching, near 20 minutes

## Goal

`release-checks.yml`, run from `main`, runs on our self-hosted runner classes wherever we have
native hardware for a leg and the leg can run there safely, restores builds from caches instead
of rerunning them, and keeps its wall time well under the ~20-minute aim. The quest reports
measured before-and-after wall times for a cold run and for a warm run.

Non-goals:

- The `crabx.yml` pipeline that consumers run, and the release `binaries` builds it attests.
  `release.py verify` requires those to come from GitHub-hosted runners
  (`--deny-self-hosted-runners`), so they stay hosted and uncached.
- A hard time limit.

## Plan

Decided 2026-12-01 (maintainer, the cross-repo release model in
[kixel-ai/quest#1154](https://github.com/kixel-ai/quest/pull/1154)):

- ✅ Aim release checks at about 20 minutes, not a hard gate (rejected: a hard 20-minute
  gate; running the full nightly unchanged).
- ✅ Run them on our self-hosted `public` runner class (crabx is public), not GitHub-hosted.
- ✅ Cache aggressively: the shared `mbx` remote compile cache, Quest's task-result cache, and
  the Nix binary cache.
- ✅ Shard long suites. Keep slow signal-only work (mutants, miri, fuzz, benches, long
  measurements) out of the release checks.
- ✅ Avoid emulation: name each emulated leg and the native hardware that runs it, or move it
  to batch or weekly signal.

Measured on GitHub-hosted runners (scheduled `e2e.yml`, durations in seconds):

| Job | [46292462117](https://github.com/kixel-ai/crabx/actions/runs/46292462117) (0.2.1) | [46529599711](https://github.com/kixel-ai/crabx/actions/runs/46529599711) (0.3.1) |
| --- | --- | --- |
| Wall time | 635 | 589 |
| build x86_64-pc-windows-msvc | 407 | 430 |
| build aarch64-pc-windows-msvc | 370 | 397 |
| build aarch64-apple-darwin | 366 | 349 |
| build x86_64-apple-darwin | 390 | 193 |
| build x86_64/aarch64 linux gnu and musl | 196-274 | 187-243 |
| test (windows-2025) | 230 | 229 |
| install-ps1 (windows-11-arm) | 167 | 163 |
| e2e aarch64-pc-windows-msvc | 163 | 150 |
| test (macos-15) | 138 | 136 |
| advisories | n/a | 68 |
| every other job | 5-45 | 3-43 |

The critical path is `plan`, then the Windows build (~7 min), then the arm64 Windows `e2e`
leg (~2.5 min), then `pack` and `install`. That comes to about 10 minutes, already under the
aim. A publishing `release.yml` run
([46450659657](https://github.com/kixel-ai/crabx/actions/runs/46450659657), 0.3.0) took 1335
seconds end to end. Its `check` dry run built every target again (208-402 seconds per target)
before the release builds. Folding that dry run into the release checks
([release checks](/quest/m0/ci/release-checks.md)) removes one full build pass.

Where each leg runs (agent, from kixel-ai/dotfiles' `quest/m0/runner-classes/README.md` as of
2026-11-30):

- Linux x86_64 (`plan`, the x86_64 gnu and musl builds, `pack`, `install (ubuntu)`,
  `install-sh (ubuntu)`, `advisories`): `[self-hosted, public]`.
- Windows x86_64 (the x86_64 build, `test`, `install`, `install-ps1 (windows-2025)`):
  `public-windows`.
- The live `e2e` legs stay on GitHub-hosted runners. On `public-windows`, the non-admin
  `ci-public` account can't apply the firewall rule the Windows leg's offline check sets. On
  Linux, a persistent home keeps crabx's cache between runs, and `tests/e2e.sh` expects an
  empty one. Move them only once self-hosted jobs get disposable test state and an offline
  check that needs no elevation on the shared account.
- No self-hosted class has the native hardware for macOS arm64 (dotfiles keeps public macOS
  legs on GitHub's hosted runners), arm64 Linux, or arm64 Windows. Those legs stay on
  GitHub-hosted `macos-15`, `ubuntu-24.04-arm`, and `windows-11-arm`, which are native.
- Emulation: none. The only cross-run leg, x86_64 macOS (cross-built on Arm, tested on
  `macos-15-intel`), leaves CI entirely ([drop x86_64 macOS](/quest/m0/ci/drop-intel-macos.md)).
- Slow signal-only work: crabx has no mutants, miri, fuzz, bench, or long-measurement suites.

Guidance:

- Prerequisite: kixel-ai/dotfiles admits crabx to the `public` and `public-windows` runner
  groups, which admit only selected workflows (dotfiles' `nixos/scripts/ci-runner-token.sh`);
  neither admits crabx today. GitHub checks the allowlist against the workflow file that
  defines each job, so admit every job-defining workflow at `refs/heads/main`:
  `release-checks.yml`, `crabx-build.yml` for the builds, and `advisories.yml`. Until a leg's
  defining workflow is admitted, a switched `runs-on` would queue forever, so switch only
  admitted legs.
- Choose the runners in `release.py nightly`, the one plan release runs and batches both build
  through ([release checks](/quest/m0/ci/release-checks.md)), so the choice reaches release
  runs too. Keep it out of `pipeline.py`'s `TARGETS`, which consumers' builds use. It picks
  self-hosted runners only for runs on `refs/heads/main`, which the groups admit; a branch
  dispatch stays on hosted runners.
- Admitting `crabx-build.yml` at `main` lets any workflow, including a branch's or a fork pull
  request's, call `kixel-ai/crabx/.github/workflows/crabx-build.yml@main` directly and ask for a
  self-hosted runner, since the groups check only the called workflow's ref. So the build
  workflow guards only its runner choice: a build gets a self-hosted runner only when a release
  check asks for one, `github` context verifies the caller as `kixel-ai/crabx` on
  `refs/heads/main`, and `matrix.sha == github.sha`. Every other build, including the pinned
  `binaries` pipeline in the same release run and consumers' builds and backfills, stays on
  hosted runners and checks out its `matrix.sha` as today.
- Builds and `test` go through `mbx` on self-hosted legs. `advisories` uses the Nix binary cache
  through `.github/actions/nix`.
- Use Quest's task-result cache only for deterministic, verdict-only jobs (`test`), skipping
  one whose inputs and toolchain are unchanged. Builds, `pack`, and other jobs that produce
  archives this run needs still run, with warm compile caches. Jobs that query live services
  (`e2e`, `install`, `install-sh`, `install-ps1`, `advisories`) run on every release check,
  since crates.io, GitHub, Sigstore, RustSec, or the published release can change their
  verdict on an unchanged commit.
- Shard `test (windows)` with `cargo nextest run --partition` only if, once cached, it is still
  on the critical path.
- Measure cold and warm runs from `main` with `gh workflow run release-checks.yml --ref main`
  once the switch lands, and record both in a comment on the merged PR.

## Required

- [Release checks](/quest/m0/ci/release-checks.md) - creates the `release-checks.yml` this
  speeds up
