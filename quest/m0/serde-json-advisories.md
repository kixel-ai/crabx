# [XS] Update serde_json to clear release advisories

## Goal

crabx's locked dependency tree uses a fixed `serde_json` release and passes
`cargo deny --locked check advisories` in the release checks.

## Plan

The [advisory job on main](https://github.com/kixel-ai/crabx/actions/runs/47939766111/job/147049896216)
rejects `serde_json` 1.0.154 for [RUSTSEC-2026-0649](https://rustsec.org/advisories/RUSTSEC-2026-0649)
and [RUSTSEC-2026-0650](https://rustsec.org/advisories/RUSTSEC-2026-0650).
The [December 8 check](https://github.com/kixel-ai/crabx/actions/runs/48118431328/job/147662124046)
also reports [RUSTSEC-2026-0659](https://rustsec.org/advisories/RUSTSEC-2026-0659).

Update the lockfile to a compatible `serde_json` version at or above 1.0.157,
which fixes all three, and run `just ci` and the live advisory check.
