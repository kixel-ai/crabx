# Commits

PRs into `main` land as squash commits, so the PR title becomes the commit subject.

- Use conventional-commit subjects (`feat: ...`, `fix(pipeline): ...`, `chore: ...`, `docs: ...`).
- Never commit compiled binaries or build output; source assets such as images and fonts are fine.

# PRs

Keep the body short and structured, not narrated.
Have at least these sections:

- **Problem**: a summary of the problem and why this PR is needed.
- **Approach**: a summary of the approach taken to solve the problem.
- **Impact**: a bullet point for every public API change, including the pipeline's inputs and the trust policy.
- **Alternatives**: any alternative approaches considered.
- **Follow-ups**: any issues encountered or quests created.

# Landing

CI runs no checks on pull requests; `check` reruns `just ci` after each push to `main`.
`just ci` runs `quest.toml`'s gate tests, reusing a test's cached pass when the files it reads are unchanged; `just ci --no-cache` reruns them all.
Dependabot runs nothing locally, so run `just ci` on its PR's head before queueing it.
`just ci` has no real targets or live services, so before queueing a head, Dependabot's included, dispatch on its branch (`gh workflow run <file> --ref <branch>`) and wait for a pass:

- `crabx-test.yml` when it changes `pipeline/`, `.github/workflows/crabx*.yml`, or `.github/actions/crabx-archives/`.
- `e2e.yml` when it changes `e2e.yml` or `tests/deployed.sh`, whose deployed-site jobs `release-checks.yml` doesn't run.
- `release-checks.yml` when it changes `release-checks.yml`, `crabx-build.yml`, `pipeline/`, `install.sh`, `install.ps1`, `release.py`, `npm/`, `src/launcher.rs`, `tests/ctrl_c.rs`, or the e2e and installer tests, since `site.yml` deploys the installers on merge and every release runs these checks.

A fork's branch can't be dispatched upstream, and the fork's own dispatch skips the fixture. Since these runs hold write and attestation permissions, a maintainer reads a fork's change first, pushes its reviewed head to an upstream branch, dispatches there, and checks that the passing run's head SHA is that head before queueing.

A PR lands once its local `quest review` rounds pass; queue the reviewed head with `quest merge <pr>`.
The admin bypass of `main`'s rulesets is for emergencies.

# Releases

`release.yml` publishes a new version only after `release-checks.yml` passes on its commit, and only while that commit's pipeline files match the `pipeline-v*` pin its `binaries` job calls, since the checks build with the commit's pipeline and `binaries` with the pin's.
After a change to `pipeline/pipeline.py`, `pipeline/requirements.txt`, `pipeline/spdx.zip`, `crabx-build.yml`, `crabx.yml`, or `.github/actions/crabx-archives/` lands, release the pipeline from a `main` commit carrying it before the next version, following [pipeline/README.md](pipeline/README.md)'s release flow: pin that commit in `release.yml`, `src/binaries.yml`, and both `pipeline/README.md` examples, and push its `pipeline-v*` tag last.
Before each pin bump or change to the target lists (`pipeline.py`'s `TARGETS`, `release.py`'s `NPM_TARGETS`), check that every published crabx version has all its release archives and npm packages, since a later pin or list would otherwise backfill a version with rules its checks never ran.

# Imported code

Each imported component keeps its own license and records its upstream source and revision, as [vendor/README.md](vendor/README.md) does.
