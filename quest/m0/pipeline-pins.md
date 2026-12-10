# [S] Verify the next pipeline commit and open the pins PR

## Goal

The newest `main` commit passes `crabx-test.yml` with verified attestations, and `src/binaries.yml`
(which `crabx init` writes), `.github/workflows/release.yml`, and both `pipeline/README.md`
examples pin that commit with the next `pipeline-vX.Y.0` tag comment, so the maintainer can tag
it in [pipeline-tag](/quest/m0/pipeline-tag.md) and unblock crabx releases.

Non-goals: pushing the annotated `pipeline-vX.Y.0` tag itself (the maintainer's step in
[pipeline-tag](/quest/m0/pipeline-tag.md)), changing `release.py crate`'s pin check, and making
the pin follow `main` automatically.

## Plan

Decided 2026-12-06 (maintainer, `/quest-import` of
[kixel-ai/crabx#156](https://github.com/kixel-ai/crabx/issues/156)):

- ✅ Keep this in `m0` to unblock crabx releases (rejected: drop it and tag by hand whenever a
  release is needed).
- ✅ Pin after the x86_64 macOS drop ([kixel-ai/crabx#158](https://github.com/kixel-ai/crabx/pull/158))
  landed, so one tag carries both `crabx-build.yml`'s `prefix` input and the `TARGETS` drop
  (rejected: tag right after release checks landed, then tag again after the drop).

Decided 2026-12-10 (maintainer, `/quest-plan` backlog audit):

- ✅ Split the agent-ready verification and pins PR here from the post-merge maintainer tag push in
  [pipeline-tag](/quest/m0/pipeline-tag.md), moved out of `m0/ci/` to top-level `m0/`, so this
  quest is immediately unblocked while the tag wait stays `blocked` on it (rejected: one quest
  whose `Waiting` entry surfaces as ready before the pins PR exists; keeping inside `m0/ci/`).

Follow `pipeline/README.md`'s release flow, as `pipeline-v1.3.0` did
([kixel-ai/crabx#122](https://github.com/kixel-ai/crabx/pull/122),
[kixel-ai/crabx#127](https://github.com/kixel-ai/crabx/pull/127)), on the newest `main` commit so
the tag carries every pipeline change merged by then:

1. Check that every published crabx version still has all its release archives and npm packages,
   so the new pin backfills no incomplete version with build or target rules its checks never ran.
2. Dispatch `crabx-test.yml` on that commit and check each archive with
   `gh attestation verify <archive> -R kixel-ai/crabx --signer-workflow kixel-ai/crabx/.github/workflows/crabx.yml`.
3. Choose the next pipeline version as a behavior change for consumers (dropping x86_64 macOS
   builds) and record the version chosen in the pins PR. Point `src/binaries.yml`,
   `.github/workflows/release.yml`, and both `pipeline/README.md` examples (the caller and the dry
   run) at that commit, with the chosen tag in each pin's comment. `test_release.py` checks only
   that the two YAML pins agree, so check both README examples name the same commit too.
4. Put the tag's annotation notes in the pins PR's description: pipeline consumers' releases stop
   shipping x86_64 macOS archives, so crabx on an Intel Mac compiles those crates with Cargo when
   there is no usable binary; previously published assets stay available. Also note that the next
   crabx release notes should say crabx no longer ships x86_64 macOS binaries or
   `@kixel/crabx-darwin-x64`, and that Intel Mac users can install with `cargo install crabx`.

Note: open Dependabot PR [kixel-ai/crabx#160](https://github.com/kixel-ai/crabx/pull/160) tries to
bump only `.github/workflows/release.yml`'s `crabx.yml` pin to an untagged commit while keeping
`# pipeline-v1.3.0` and leaving `src/binaries.yml` on `eaa6420`; land this coordinated pins PR
instead and close or let Dependabot rebase #160.

## Related

- [Tag the pinned pipeline commit](/quest/m0/pipeline-tag.md) - pushes the annotated tag after this pins PR merges
- [#156](https://github.com/kixel-ai/crabx/issues/156)
