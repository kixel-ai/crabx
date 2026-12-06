# [S] Tag the next pipeline release and pin it

## Goal

An annotated `pipeline-vX.Y.0` tag points at a `main` commit whose pipeline build files
match `main`'s. `release.yml`, `src/binaries.yml` (which `crabx init` writes), and both
`pipeline/README.md` examples pin that commit, so `release.py crate` plans the next crabx
version again instead of refusing because the build files differ from the pin.

Non-goals: changing the pin check that [release checks](/quest/m0/ci/release-checks.md)
adds, and making the pin follow `main` automatically.

## Plan

Decided 2026-12-06 (maintainer, /quest-import of #156):

- ✅ Keep this as an m0 quest that unblocks crabx releases (rejected: drop it and tag by hand
  whenever a release is needed).
- ✅ Pin after [drop x86_64 macOS](/quest/m0/ci/drop-intel-macos.md) lands, so one tag
  carries both the release checks' `crabx-build.yml` `prefix` input and the `TARGETS` drop
  (rejected: tag right after the release checks land, then tag again after the drop). Each
  build-file change after the pinned commit blocks crabx releases again until the next tag,
  so a tag cut between them would unblock releases only briefly. This quest owns the tag
  bump and release notes that drop-intel-macos's Plan calls for.

Follow `pipeline/README.md`'s release flow, as the `pipeline-v1.3.0` tag did
([#122](https://github.com/kixel-ai/crabx/pull/122),
[#127](https://github.com/kixel-ai/crabx/pull/127)), on the newest `main` commit so the tag
carries every pipeline change merged by then:

1. Check that every published crabx version still has all its release archives and npm
   packages, so the new pin backfills no incomplete version with build or target rules its
   checks never ran.
2. Dispatch `crabx-test.yml` on that commit and check each archive with
   `gh attestation verify <archive> -R kixel-ai/crabx --signer-workflow
   kixel-ai/crabx/.github/workflows/crabx.yml`.
3. In the pins PR, point `src/binaries.yml`, `.github/workflows/release.yml`, and both
   `pipeline/README.md` examples (the caller and the dry run) at that commit, with the
   tag named in each pin's comment. `test_release.py` checks only that the two YAML pins
   agree, so check both README examples name the same commit too.
4. Once it merges, confirm that the `Release` run on the merge push succeeds, `binaries`
   included, and that `release.py crate` no longer refuses on the pin.
5. Put the tag's notes in the pins PR's description, mentioning the x86_64
   macOS drop for consumers from drop-intel-macos's stub. The maintainer then pushes the tag
   with those notes as its annotation.

Bump the version as a behavior change for consumers, as drop-intel-macos's Plan says, and
record the version chosen in the pins PR.

Delete this quest once `git ls-remote origin 'refs/tags/pipeline-vX.Y.0^{}'` prints the
pinned commit.

## Waiting

- Maintainer (action): after the pins PR merges and its merge push's `Release` run succeeds,
  `binaries` included, push the annotated tag with
  `git tag -a pipeline-vX.Y.0 <pinned commit> -F <notes file> && git push origin pipeline-vX.Y.0`,
  where the notes file holds the notes from the pins PR's description.
  A pushed tag can't be taken back and consumers pin it, so it stays the maintainer's step.
  Check that `git ls-remote origin 'refs/tags/pipeline-vX.Y.0^{}'` prints the pinned commit.

## Required

- [Release checks](/quest/m0/ci/release-checks.md) - adds the pin check and the `prefix` input
- [Drop x86_64 macOS](/quest/m0/ci/drop-intel-macos.md) - its `TARGETS` change rides in this tag

## Closes

- [#156](https://github.com/kixel-ai/crabx/issues/156)
