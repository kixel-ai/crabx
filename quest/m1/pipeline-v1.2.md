# [S] Tag pipeline-v1.2.0

## Goal

The annotated tag `pipeline-v1.2.0` points to a commit that holds bundled license notices and
target skipping. `crabx init`, `release.yml`, and both examples in `pipeline/README.md` pin
that commit. kixel-ai/swole's `quest/m1/release-binaries.md` waits on this tag. That quest
checks with `git ls-remote --tags https://github.com/kixel-ai/crabx 'pipeline-v*'` and that
release's `pipeline/README.md`.

## Plan

Follow the release steps at the end of `pipeline/README.md`:

1. Dispatch `crabx-test.yml` on the commit to tag, and check each archive with
   `gh attestation verify`.
2. Open a PR that points `src/binaries.yml`, `.github/workflows/release.yml`, and the
   README's caller and dry-run examples at that commit.
3. Once it merges, confirm that the `Release` run on the merge push succeeds.

An agent can take steps 1-3. Pushing the tag is irreversible, so the pins PR adds a
`Maintainer (action):` wait for it, as the `pipeline-v1.1.0` quest did. That wait is
cleared when `git ls-remote origin 'refs/tags/pipeline-v1.2.0^{}'` prints the pinned commit.

## Waiting

- Maintainer (action): after this PR merges and its merge push's `Release` run succeeds, push the annotated tag with `git tag -a pipeline-v1.2.0 b5963cf818c7a21321958d9667f6f046fc17f3a6 -m pipeline-v1.2.0 && git push origin pipeline-v1.2.0`; it is irreversible. Check with `git ls-remote origin 'refs/tags/pipeline-v1.2.0^{}'`, which prints that commit.
