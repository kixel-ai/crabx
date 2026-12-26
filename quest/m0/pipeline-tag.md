# [XS] Tag the pinned pipeline commit

## Goal

An annotated `pipeline-v1.4.0` tag points at the pinned `main` commit,
`a7fe1a901946847d4df6550c22888b651ad6f553`, the pins merge push's `Release` run succeeds (`binaries`
included), and `release.py crate` plans the next crabx version again instead of refusing because
the pipeline build files differ from the pin.

Non-goals: changing `release.py crate`'s pin check, and making the pin follow `main`
automatically.

## Plan

Decided 2026-12-10 (maintainer, `/quest-plan` backlog audit):

- ✅ Split the post-merge maintainer tag push here from the agent-ready verification and pins PR
  (rejected: keeping a single quest whose `Waiting` entry looks ready before the pins PR exists).

[kixel-ai/crabx#199](https://github.com/kixel-ai/crabx/pull/199) verified the commit, pinned it as
`pipeline-v1.4.0`, and holds the tag's notes in its description. With it merged:

1. Confirm the `Release` run on the merge push succeeds, `binaries` included, and that
   `release.py crate` no longer refuses on the pin.
2. The maintainer pushes the annotated `pipeline-v1.4.0` tag on the pinned commit with those notes.
3. Delete this quest once `git ls-remote origin 'refs/tags/pipeline-v1.4.0^{}'` prints the pinned
   commit.

## Waiting

- Maintainer (action): once the `Release` run on
  [kixel-ai/crabx#199](https://github.com/kixel-ai/crabx/pull/199)'s merge push succeeds,
  `binaries` included, push the annotated tag with
  `git tag -a pipeline-v1.4.0 a7fe1a901946847d4df6550c22888b651ad6f553 -F <notes file> && git push origin pipeline-v1.4.0`,
  where the notes file holds the tag notes from that PR's description.
  A pushed tag can't be taken back and consumers pin it, so it stays the maintainer's step.
  Check that `git ls-remote origin 'refs/tags/pipeline-v1.4.0^{}'` prints the pinned commit.

## Closes

- [#156](https://github.com/kixel-ai/crabx/issues/156)
