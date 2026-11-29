# [S] Fail on a crate's malformed pkg-url instead of skipping it

## Goal

A `pkg-url`, or a per-target `pkg-url` override, in a crate's own
`[package.metadata.binstall]` that fails to render, such as one naming an unknown key like
`{ target-lib }`, is an error naming the crate, the target, and the bad key, and suggesting
`--build`. Today the vendored binstall fetcher logs the render failure at `warn` and drops
the candidate, so crabx moves on: on glibc Linux a crate whose GNU override is malformed
runs the same release's musl build instead, and a crate whose template is malformed
everywhere compiles from crates.io as if it had no prebuilt release. Binstall's own default
templates, which can't render when the crate names no repository, stay a miss.

## Plan

Found by the re-review of [crabx PR 33](https://github.com/kixel-ai/crabx/pull/33) (Codex
gpt-6.2-sol xhigh) in
[crabx PR 91](https://github.com/kixel-ai/crabx/pull/91).
The skip is `candidate_urls`'s `render_url` closure in
`vendor/binstalk-fetchers/src/gh_crate_meta.rs`, which `filter_map`s render errors away for
every template alike.

- Distinguish the crate's explicit `pkg-url` from binstall's defaults where `GhCrateMeta`
  picks the template list (the same place `Receipt::explicit` is set), and propagate a
  render error from an explicit template as a `FetchError` that `install::fetch` reports
  instead of trying the next candidate.
- Keep a default template that can't render (for example `{ repo }` with no repository)
  a miss.
- Record the change in `vendor/README.md`'s list of patches.
- Test with a crate metadata fixture whose explicit `pkg-url` names an unknown key, on the
  GNU override only, and check crabx errors rather than installing the musl candidate.
