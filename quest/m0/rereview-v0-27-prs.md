# [S] Re-review PRs merged under quest v0.27.0-v0.29.0

## Goal

Re-review non-bot PRs merged in `kixel-ai/crabx` while `quest` ran the flat `0/1/2`
risk-tier review policy (commit `556d816002` / `v0.27.0` through `v0.29.0`,
before `v0.30.0`'s 7-rung `(size + risk)` reviewer ladder from
https://github.com/kixel-ai/quest/pull/957), triage any real bugs still present
on `main`, and fix straightforward ones or file follow-up quests (linking the
originating PR under `## Plan` and recording `## Caused by` in every merged
fixing PR's body).

Under `quest` `v0.27.0`–`v0.29.0`, PRs were under-reviewed relative to the
`v0.30.0` ladder in four ways:

1. `low` PRs received zero local review (`passed with no local reviewer`)
   instead of Sol (`medium`/`high`/`xhigh`, or Sol + Opus on `L`/`XL`).
2. `XS` and `S` `medium` PRs ran `sol("low")` / `sol("medium")` instead of
   `sol("high")` / `sol("xhigh")`.
3. `M`, `L`, and `XL` `medium` PRs ran only 1 seat (Sol alone) instead of 2
   seats (Sol `xhigh` + Opus `medium`/`high`).
4. `XS`, `S`, and `M` `high` PRs ran Sol below `xhigh` (`low`/`medium`/`high`).

Non-goals: re-reviewing `moq-bot` pin bumps, pure `quest/` plan deletions, or
diffs already superseded or reverted on `main`.

## Plan

Decided 2026-11-27 (maintainer): file re-review quests across active Quest
repositories scoped by the `quest` versions used during the `0/1/2` window.

The repository window opens at `2026-11-25T07:42:22Z`, when
[crabx PR 38](https://github.com/kixel-ai/crabx/pull/38) merged the first
flat-policy pin (`556d816002`). The closed upper bound is `2026-11-27T22:58:37Z`,
when [crabx PR 81](https://github.com/kixel-ai/crabx/pull/81) changed
`flake.lock` from v0.29.0 (`9690cec`) to v0.30.0 (`2422aac`).

1. List non-bot PRs into `main` by GitHub's `merged_at`, including both
   endpoints. There are 35 before applying the exclusions below. For example,
   [crabx PR 72](https://github.com/kixel-ai/crabx/pull/72) records zero local reviewers.
   Two non-bot PRs were open at the pin bump, [PR 76](https://github.com/kixel-ai/crabx/pull/76)
   and [PR 80](https://github.com/kixel-ai/crabx/pull/80). Inspect their review
   histories and those of subsequent non-bot PRs through the audit date.
   Classify boundary and later runs by the Quest version that actually ran
   them. A dev shell on an older branch can still use the flat policy after
   the host upgrades. Include any PR with a recorded flat-policy run, even if
   it opened after the bump. Where the version is unclear, check the run's
   environment and seat evidence before excluding it. Track open PRs with
   in-scope runs through merge or closure and assess the final diff in step 2.
2. For each enumerated PR, apply `v0.30.0`'s risk rules to its merged diff
   (including the rule that any change adding or editing lines under `quest/`
   is at least `medium`, even if historically classified `low` before
   `v0.28.1`) to determine its target `v0.30.0` `(size, risk)` rung:
   - Rung 0 (`XS low`): Sol `medium` (or fallback Opus `medium`)
   - Rung 1 (`XS med`, `S low`): Sol `high` (or fallback Opus `medium`)
   - Rung 2 (`XS high`, `S med`, `M low`): Sol `xhigh` (or fallback Opus `high`)
   - Rung 3 (`S high`, `M med`, `L low`): Sol `xhigh` + Opus `medium`
   - Rung 4 (`M high`, `L med`, `XL low`): Sol `xhigh` + Opus `high`
   - Rung 5 (`L high`, `XL med`): Sol `xhigh` + Opus `high`
   - Rung 6 (`XL high`): Sol `xhigh` + Opus `xhigh`

   Inspect the PR's `quest review` statuses across its commits, its `## Review`
   body record, and Kixel Quest review runs. Credit a seat only when its model
   and effort qualify and the run's recorded base and head cover the merged
   diff (or an identical diff). Replay any seat whose coverage is missing or
   unverifiable.
   Exclude only `moq-bot` pin bumps, pure `quest/` plan deletions (keep active
   quest/plan additions and edits), diffs already reverted or superseded on
   `main`, and any PR whose merged diff already has qualifying coverage at its
   target rung (from recorded runs or equivalent prior replays).
3. For each retained PR, run the missing reviewer seats or effort upgrades
   read-only against its merged diff at the `v0.30.0` rung. Use the following
   priorities to order the queue. Replay every retained PR at its required effort.
   - First: under-effort `high`-risk PRs (`XS`/`S`/`M` `high` needing Sol `xhigh`, or any missing second seat).
   - Second: zero-review (`passed with no local reviewer`) PRs.
   - Third: under-effort `XS`/`S` `medium` PRs.
   - Fourth: single-seat `M`/`L`/`XL` `medium` and `L`/`XL` `low` PRs missing their second seat or Sol `xhigh`.
4. Verify every reported `high` or `medium` finding against current `main`,
   drop false positives and already-fixed issues, and either fix small clear
   bugs directly (with tests) or file follow-up quests in `quest/` citing the
   originating PR under `## Plan`. Put `## Caused by` in the body of every
   merged PR that lands a fix (both direct fixes and fixes for follow-up
   quests), where Quest's breakage tracker reads it.
