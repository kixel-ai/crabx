# [XS] Tag the pinned pipeline commit

## Goal

An annotated `pipeline-vX.Y.0` tag points at the pinned `main` commit from
[pipeline-pins](/quest/m0/pipeline-pins.md), the merge push's `Release` run succeeds (`binaries`
included), and `release.py crate` plans the next crabx version again instead of refusing because
the pipeline build files differ from the pin.

Non-goals: changing `release.py crate`'s pin check, and making the pin follow `main`
automatically.

## Plan

Decided 2026-12-10 (maintainer, `/quest-plan` backlog audit):

- ✅ Split the post-merge maintainer tag push here from the agent-ready verification and pins PR in
  [pipeline-pins](/quest/m0/pipeline-pins.md), so `quest waiting` marks this `Maintainer (action)`
  as `blocked` on `pipeline-pins` instead of surfacing it as `ready` before any pins PR exists
  (rejected: keeping a single quest whose `Waiting` entry looks ready before the pins PR exists).

Once [pipeline-pins](/quest/m0/pipeline-pins.md) merges:

1. Confirm the `Release` run on the merge push succeeds, `binaries` included, and that
   `release.py crate` no longer refuses on the pin.
2. The maintainer pushes the annotated `pipeline-vX.Y.0` tag on the pinned commit with the notes
   from the pins PR's description.
3. Delete this quest once `git ls-remote origin 'refs/tags/pipeline-vX.Y.0^{}'` prints the pinned
   commit.

## Required

- [Verify the next pipeline commit and open the pins PR](/quest/m0/pipeline-pins.md) - verifies the commit, updates all four pins, and supplies the tag annotation notes

## Waiting

- Maintainer (action): after [pipeline-pins](/quest/m0/pipeline-pins.md) merges and its merge
  push's `Release` run succeeds, `binaries` included, push the annotated tag with
  `git tag -a pipeline-vX.Y.0 <pinned commit> -F <notes file> && git push origin pipeline-vX.Y.0`,
  where the notes file holds the notes from the pins PR's description.
  A pushed tag can't be taken back and consumers pin it, so it stays the maintainer's step.
  Check that `git ls-remote origin 'refs/tags/pipeline-vX.Y.0^{}'` prints the pinned commit.

## Closes

- [#156](https://github.com/kixel-ai/crabx/issues/156)
