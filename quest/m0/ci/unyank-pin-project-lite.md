# [XS] Move off the yanked pin-project-lite 0.2.17

## Goal

`Cargo.lock` no longer pins a yanked crate, so `e2e.yml`'s `advisories` job (`cargo deny
--locked check advisories`, run nightly and in every release's checks) passes again. The
lockfile diff stays narrow: only `pin-project-lite` moves.

Non-goals: a `deny.toml` ignore for the yank, a broader `cargo update`, and changing where
live advisories run (they stay out of the offline merge gate, as decided in
[kixel-ai/crabx#124](https://github.com/kixel-ai/crabx/pull/124)).

## Plan

Failing run: https://github.com/kixel-ai/crabx/actions/runs/47551912921 (scheduled, `main`,
2026-12-05), whose only failing job was `advisories`:
`error[yanked]: detected yanked crate (try cargo update -p pin-project-lite)` for
`pin-project-lite 0.2.17`, which `async-compression` pulls in under `binstalk-downloader`.
[kixel-ai/crabx#147](https://github.com/kixel-ai/crabx/pull/147) saw the same failure.

Caused by: no PR. The upstream author yanked 0.2.17 (and 0.2.16 and 0.2.18) after crabx
locked it. As of 2026-12-06, crates.io lists 0.2.19 (published 2026-12-02) as the newest
unyanked release.

- Run `cargo update -p pin-project-lite --precise <version>` with a release crates.io shows
  unyanked when the work starts (0.2.19 as of this writing), and check the diff touches only
  that package.
- Verify with `just ci`, then dispatch `e2e.yml` on the branch and confirm `advisories`
  passes. `just ci` alone doesn't query the live advisory database.

Agent, 2026-12-06: Dependabot's weekly cargo group would pick 0.2.19 up on its own once its
7-day cooldown ends (2026-12-09), but this is m0 because `advisories` also gates every release
through [release checks](/quest/m0/ci/release-checks.md), so a release would be blocked until
then. Decided by the maintainer in /quest-import, 2026-12-06: ✅ plan as an m0 quest (rejected:
close and wait for Dependabot).

## Closes

- [#149](https://github.com/kixel-ai/crabx/issues/149)
