# [S] Push the pipeline-v1.1.0 tag

## Goal

The annotated tag `pipeline-v1.1.0` points to `2f3208aa4695fd1517a12f7a8891980f67d039d3`,
the commit pinned by `crabx init`, `release.yml`, and both examples in `pipeline/README.md`.
The tag lets consumers such as kixel-ai/token-max adopt the pipeline with musl builds and consumer dry runs.

## Plan

[The fixture dispatch](https://github.com/kixel-ai/crabx/actions/runs/46288051241) built and attested
all eight targets on the pinned commit. Each archive passed `gh attestation verify`.

kixel-ai/token-max's move to the pipeline waits on this tag; its quest checks for it with
`git ls-remote --tags https://github.com/kixel-ai/crabx pipeline-v1.1.0`.

## Waiting

- Maintainer (action): After [the pins PR](https://github.com/kixel-ai/crabx/pull/87) merges, confirm its main `Release` run succeeds and exercises the pinned `binaries` job. Then push the annotated `pipeline-v1.1.0` tag on `2f3208aa4695fd1517a12f7a8891980f67d039d3`, or authorize an agent to do it. Verify `git ls-remote origin 'refs/tags/pipeline-v1.1.0^{}'` prints that commit, then remove this quest.
