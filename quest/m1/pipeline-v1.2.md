# [S] Tag pipeline-v1.2.0

## Goal

The annotated tag `pipeline-v1.2.0` points to a commit that holds bundled license notices and
target skipping. `crabx init`, `release.yml`, and both examples in `pipeline/README.md` pin
that commit. kixel-ai/swole's `quest/m1/release-binaries.md` waits on this tag. That quest
checks with `git ls-remote --tags https://github.com/kixel-ai/crabx 'pipeline-v*'` and that
release's `pipeline/README.md`.

## Plan

The release commit is `b5963cf818c7a21321958d9667f6f046fc17f3a6`. Its
[fixture run](https://github.com/kixel-ai/crabx/actions/runs/46330544000) passed, and all nine archives
verified with `gh attestation verify`. The pins PR points `src/binaries.yml`,
`.github/workflows/release.yml`, and the README's caller and dry-run examples at it.

Once that PR merges, confirm that the `Release` run on the merge push succeeds, including its
`binaries` job, then push the tag. The tag is irreversible, so it is the maintainer's step
below. Delete this quest once `git ls-remote origin 'refs/tags/pipeline-v1.2.0^{}'` prints the
pinned commit.

## Waiting

- Maintainer (action): after this PR merges and its merge push's `Release` run succeeds, push the annotated tag with `git tag -a pipeline-v1.2.0 b5963cf818c7a21321958d9667f6f046fc17f3a6 -m pipeline-v1.2.0 && git push origin pipeline-v1.2.0`; it is irreversible. Check with `git ls-remote origin 'refs/tags/pipeline-v1.2.0^{}'`, which prints that commit.
