# [S] Tag pipeline-v1.3.0

## Goal

The annotated tag `pipeline-v1.3.0` points to a commit whose pipeline embeds each binary's
dependency list with cargo-auditable. `crabx init`, `release.yml`, and both examples in
`pipeline/README.md` pin that commit.

## Plan

Decided 2026-11-30 (maintainer, /quest-run): ✅ keep this follow-up (rejected: drop).

Follow `pipeline/README.md`'s release flow on the commit that merged cargo-auditable builds:
dispatch `crabx-test.yml` on it, including its `audit` job, and verify each archive with
`gh attestation verify`. Then the pins PR points `src/binaries.yml`,
`.github/workflows/release.yml`, and the README's caller and dry-run examples at it.
If other pipeline changes have merged since, release from the newest `main` commit instead,
so one tag carries them all.

Once that PR merges, confirm that the `Release` run on the merge push succeeds, including its
`binaries` job, then push the tag. The tag is irreversible, so it is the maintainer's step
below. Delete this quest once `git ls-remote origin 'refs/tags/pipeline-v1.3.0^{}'` prints the
pinned commit.

## Waiting

- Maintainer (action): after the pins PR merges and its merge push's `Release` run succeeds, including its `binaries` job, push the annotated tag with `git tag -a pipeline-v1.3.0 eaa6420d4ab136af922ef5b8e9cd6f7a367ba756 -m pipeline-v1.3.0 && git push origin pipeline-v1.3.0`. Verify that `git ls-remote origin 'refs/tags/pipeline-v1.3.0^{}'` returns `eaa6420d4ab136af922ef5b8e9cd6f7a367ba756`.
