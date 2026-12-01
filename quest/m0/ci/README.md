# crabx's CI: scoped nightly signal, and release checks on every release

## Goal

crabx follows the cross-repo release model the maintainer set on 2026-12-01 (kixel-ai/quest's
`quest/m0/ci/nightly-batch.md` and `quest/m0/ci/release-candidate-checks.md`, planned in
[kixel-ai/quest#1154](https://github.com/kixel-ai/quest/pull/1154)).

- Scheduled batches are signal and alerts only. A red batch suite means a new break and opens
  an alert, but it never holds a release.
- Every release runs crabx's own release checks, one reusable `release-checks.yml`, on the
  exact commit it publishes, and publishes only when they pass.

Once every child has merged, this epic leaves nothing behind.
