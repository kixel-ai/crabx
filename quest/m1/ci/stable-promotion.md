# [M] Adopt warm coalesced nightly batches and main/stable promotion

## Goal

crabx adopts `kixel-ai/quest`'s shared warm nightly batch and `main`/`stable` promotion workflow
(`kixel-ai/quest`'s `quest/m0/ci/nightly-batch.md` and `quest/m0/ci/release-check-target.md`,
planned in [kixel-ai/quest#1158](https://github.com/kixel-ai/quest/pull/1158) and
[kixel-ai/quest#1376](https://github.com/kixel-ai/quest/pull/1376)):

- `e2e.yml` becomes crabx's coalesced 6-hourly nightly entry workflow, skipping unchanged `main`
  heads and refreshing the `quest-sync/main-to-stable -> stable` Promotion PR once release-gating
  suites pass.
- Signal-only weekly checks (`deployed` live-site / deployed-installer checks from `e2e.yml`'s
  `site` and `deployed-ps1` jobs, plus `advisories` for new RustSec advisories against an
  unchanged lockfile) run on a separate weekly schedule so they do not gate promotion.
- Publishing runs from `stable`, while preserving crabx's release checks (`release-checks.yml`),
  pipeline pin check (`release.py crate`), attested `crabx.yml` binary builds, and `@kixel/crabx`
  npm publishing.

Non-goals: building the shared batch and promotion steps (`kixel-ai/quest`'s quests), moving
consumer `crabx.yml` release builds onto self-hosted runners (attestation verification requires
GitHub-hosted runners), and optimizing `release-checks.yml` wall time unless it exceeds the ~20
minute aim (measured ~10 minutes on GitHub-hosted runners as of `0.3.1`).

## Plan

Decided 2026-12-10 (maintainer, `/quest-plan` backlog audit), superseding the 2026-12-01 plan
that cited the closed [kixel-ai/quest#1154](https://github.com/kixel-ai/quest/pull/1154) PR:

- ✅ Rescope `m0/ci/nightly-batch.md` into `m1/ci/` around `kixel-ai/quest`'s merged `quest.toml`
  + `main`/`stable` promotion design
  ([kixel-ai/quest#1158](https://github.com/kixel-ai/quest/pull/1158),
  [kixel-ai/quest#1376](https://github.com/kixel-ai/quest/pull/1376)) and drop
  `release-checks-speed.md` for now (rejected: keeping `#1154`'s dead API on `main`-only
  releases; dropping CI unification).
- `release-checks-speed.md` was dropped because `release-checks.yml` already runs in ~10 minutes
  on GitHub-hosted runners (well under the ~20 minute aim), `kixel-ai/dotfiles` does not admit
  crabx to `public` or `public-windows` (and scopes `public-windows` to `stable` release-gate
  legs), and editing `crabx-build.yml` would force another `pipeline-v*` tag. Re-plan self-hosted
  runner legs only once `stable` is live and `kixel-ai/dotfiles` admits crabx's workflows.

Current crabx workflows as of `main` (`dd4ff51`):

- `release-checks.yml` runs the commit's build (`crabx-build.yml` with `prefix: release-check`),
  live `e2e`, npm `pack` + `install`, macOS/Windows `test`, `install-ps1`, `install-sh`, and
  `advisories`.
- `e2e.yml` runs daily (`17 9 * * *`), calling `release-checks.yml` plus `deployed-ps1` and
  `site` (which test what Pages serves at `crabx.kixel.me`).
- `release.yml` runs on `main` pushes, daily (`41 7 * * *`), and dispatch: it gates crates.io
  publishing on `release-checks.yml` and `release.py crate`'s pipeline pin check, then runs the
  pinned `crabx.yml` pipeline (`binaries`) and publishes `@kixel/crabx` to npm.

Open design question to settle when starting this quest (once `kixel-ai/quest` lands):

- How `stable` publishing interacts with `release-plz` vs `release.py`: `kixel-ai/quest`'s
  `release-check-target.md` lists `crabx` as a `release-plz` library, whereas `release.yml`
  currently relies on `release.py crate`'s pipeline pin check, `binaries`, and npm publishing.
  Decide whether `release-plz` bumps `Cargo.toml` + publishes to crates.io while `release.yml`
  backfills `binaries` + npm from `stable` (with the pin check gating the bump/promotion), or
  whether `release.yml` keeps manual `Cargo.toml` bumps on `stable`.

Guidance:

- Update `RISK.md` to list the `stable` release/promotion branch pattern when adding the `stable`
  flow.
- Keep `advisories` in its own reusable `advisories.yml` called by both `release-checks.yml` and
  the weekly workflow, skipping it in the 6-hourly batch run so RustSec failures alert once under
  the weekly suite while release checks still enforce it.
- Verify on the real surface: an unchanged `main` cancels its scheduled batch as a no-op, a
  passing `main` refreshes the `quest-sync/main-to-stable -> stable` Promotion PR, and `stable`
  publishing preserves `release.py`'s attestation and pipeline-pin guarantees.

## Required

- [Adopt quest.toml and quest.lib.mkFlake](/quest/m1/ci/quest-toml.md) - defines crabx's gate, nightly, and weekly tasks for the shared batch workflow

## Waiting

- kixel-ai/quest: `quest/m0/ci/nightly-batch.md` and `quest/m0/ci/release-check-target.md` land; check both are deleted on `main`
