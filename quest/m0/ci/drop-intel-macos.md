# [S] Drop x86_64 macOS from CI, release checks, and release artifacts

## Goal

From the next crabx release and the next pipeline tag, nothing builds, tests, or ships
`x86_64-apple-darwin`:

- CI and release checks: `e2e.yml`'s `macos-15-intel` leg (the `runs-on` expression that
  sends `x86_64-apple-darwin` there) and its x86_64 macOS build.
- crabx's release artifacts: the `crabx-x86_64-apple-darwin` archive and the
  `@kixel/crabx-darwin-x64` npm package (`release.py`'s `NPM_TARGETS`, `npm/crabx.js`'s
  platform map, the launcher's `optionalDependencies`).
- The pipeline's builds for consumers: `pipeline/pipeline.py`'s `TARGETS`.

On an Intel Mac, each installer (`install.sh`, `npx @kixel/crabx install`, and the npm
launcher) fails loudly and names `cargo install crabx`, rather than installing another
platform's binary. Releases already published keep their x86_64 macOS assets.

Non-goals: removing crabx's runtime support for running other crates' `x86_64-apple-darwin`
release assets on an Intel Mac. That resolution is target-generic, and a crabx built there
with Cargo keeps using it, untested.

## Plan

Decided 2026-12-01 (maintainer, the cross-repo release model in
[kixel-ai/quest#1154](https://github.com/kixel-ai/quest/pull/1154)): ✅ drop x86_64 macOS
(`macos-15-intel`, `macos-13`, `x86_64-apple-darwin`) from CI, release checks, and release
artifacts in every repository (rejected: keeping it).

Agent, from the code: the drop includes the pipeline's `TARGETS`. crabx's own release
archives come from that list, and a configless pipeline has no per-repository target list
(`AGENTS.md`: "Each config key a consumer needs is a gap to close"). Keeping x86_64 macOS for
consumers alone would also keep `crabx-test.yml` testing it in CI.

User-visible platform drop. Release notes for the next crabx version and the next
`pipeline-v*` tag must mention it (stub for the maintainer's own wording):

- crabx no longer ships x86_64 macOS binaries or `@kixel/crabx-darwin-x64`. Intel Mac users
  install with `cargo install crabx`.
- Pipeline consumers' releases stop carrying `x86_64-apple-darwin` archives, so crabx on an
  Intel Mac compiles those crates with Cargo, as it does for any release that lacks a usable
  binary.
- Releases already published keep their assets.

Guidance:

- Update every place the platform list appears: `README.md`, `pipeline/README.md`, the site,
  `quest/README.md`'s Goal ("Linux, macOS, and Windows on x86_64 and arm64"), and the tests
  that name `x86_64-apple-darwin` as a built target (`test_release.py`, pipeline tests,
  `crabx-test.yml`'s fixture). Keep tests of the runtime's target detection.
- State the consumers' behavior change under the PR's Impact. Don't cut a pipeline tag here:
  [pipeline tag](/quest/m0/ci/pipeline-tag.md) tags and pins the commit after this lands
  (decided 2026-12-06, maintainer, /quest-import of #156), so one tag carries this and the
  release checks' changes.

## Related

- [Release checks](/quest/m0/ci/release-checks.md) - loses the Intel leg
- [Release checks speed](/quest/m0/ci/release-checks-speed.md) - had the only cross-built leg
