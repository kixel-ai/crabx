# [S] Make the release-gating suite advisories pass on main

## Goal

The release-gating `quest.toml` test `advisories` passes again in `main`'s scheduled runs. Fix its cause and delete
this quest, or delete it to accept the failure with the decision recorded in that pull request. quest-land
filed it from a red scheduled run and adds each new failing unit or test here; a later green run deletes nothing.

## Plan

Failing units and tests:

- `advisories`

Failed scheduled runs:

- [End to end run 49482276976 attempt 1](https://github.com/kixel-ai/crabx/actions/runs/49482276976) at `94b6eac99bd20f84f9ff8a9596c3b148fd7b7b87`: [checks / advisories](https://github.com/kixel-ai/crabx/actions/runs/49482276976/job/152328443772)
