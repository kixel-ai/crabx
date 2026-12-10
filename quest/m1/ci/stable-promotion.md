# [M] Adopt warm coalesced nightly batches and main/stable promotion

## Goal

crabx adopts `kixel-ai/quest`'s shared warm nightly batch, remote task-result caching, `weekly`
tier, and `main`/`stable` promotion workflow (`kixel-ai/quest`'s `quest/m0/ci/nightly-batch.md`
and `quest/m0/ci/release-check-target.md`, planned in
[kixel-ai/quest#1158](https://github.com/kixel-ai/quest/pull/1158) and
[kixel-ai/quest#1376](https://github.com/kixel-ai/quest/pull/1376)):

- `e2e.yml` becomes crabx's coalesced 6-hourly nightly entry workflow, skipping unchanged `main`
  heads and refreshing the `quest-sync/main-to-stable -> stable` Promotion PR once release-gating
  suites pass.
- Signal-only weekly checks (`deployed` live-site / deployed-installer checks from `e2e.yml`'s
  `site` and `deployed-ps1` jobs, plus `advisories` for new RustSec advisories against an
  unchanged lockfile) run on a separate weekly schedule (`tier = "weekly"` once `quest` ships it)
  so they do not gate promotion.
- Publishing runs from `stable`, while preserving crabx's release checks (`release-checks.yml`),
  pipeline pin check (`release.py crate`), attested `crabx.yml` binary builds, and `@kixel/crabx`
  npm publishing.

Non-goals: building the shared batch and promotion steps (`kixel-ai/quest`'s quests), moving
consumer `crabx.yml` release builds onto self-hosted runners (attestation verification requires
GitHub-hosted runners), and optimizing `release-checks.yml` wall time unless it exceeds the ~20
minute aim (measured ~10 minutes on GitHub-hosted runners as of `0.3.1`).

## Plan

Carried forward from 2026-11-30 (maintainer, `/quest-plan` of the cross-repo CI plan):

- ✅ No quarantine list: every red scheduled workflow or job gets fixed or deliberately removed
  (rejected: a quarantine list of known-flaky jobs).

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
  Decide whether `release-plz` bumps `Cargo.toml` on `stable` or `release.yml` keeps manual
  `Cargo.toml` bumps on `stable`. In either design, the pipeline pin check and `release-checks.yml`
  must run and pass on the bumped commit before crates.io receives the new version (never let
  `release-plz` publish an unverified bump that `release.py crate` then treats as already
  published and skips checking).

Guidance:

- **Publishing trust cutover to `stable`:** plan the GitHub environment, workflow, verifier, and
  docs cutover together so the first `stable` release is not rejected and legacy `main` releases
  remain verifiable:
  - Update the `crates-io` and `npm` GitHub environments (maintainer/repo-settings step) to allow
    deployments from `stable` instead of `main` (keep `github-pages` on `main` unless site
    deploys move too).
  - Update `release.yml`'s `binaries` job ref check from `refs/heads/main` to `refs/heads/stable`.
  - Update `release.py`'s attestation verifier (`SOURCE_REF`) to require `refs/heads/stable` for
    new releases while scoping `refs/heads/main` acceptance strictly to legacy versions published
    from `main` (and verify no `main` version has pending npm backfills before dropping it).
  - Update `AGENTS.md`, `SECURITY.md` (`--source-ref`), and `RISK.md` (adding the `stable`
    release/promotion branch pattern) to match.
- Keep `advisories` in its own reusable `advisories.yml` called by both `release-checks.yml` and
  the weekly workflow, skipping it in the 6-hourly batch run so RustSec failures alert once under
  the weekly suite while release checks still enforce it.
- Enable remote task-result caching (`task-cache-remote`) for deterministic tasks once `quest`
  ships it, keeping live-network jobs uncached.
- Verify on the real surface: an unchanged `main` cancels its scheduled batch as a no-op, a
  passing `main` refreshes the `quest-sync/main-to-stable -> stable` Promotion PR, and `stable`
  publishing enforces the pin check, `release-checks.yml` on the bumped commit, and `stable`
  attestation verification.

## Required

- [Adopt quest.toml and quest.lib.mkFlake](/quest/m1/ci/quest-toml.md) - defines crabx's gate and nightly tasks for the shared batch workflow

## Waiting

- kixel-ai/quest: `quest/m0/ci/nightly-batch.md` and `quest/m0/ci/release-check-target.md` land; check both are deleted on `main`
