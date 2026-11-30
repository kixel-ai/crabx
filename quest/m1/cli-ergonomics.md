# [M] Multi-crate crabx install, list, uninstall, and init --help

## Goal

Support installing multiple crates in one `crabx install` call, add `crabx list` and `crabx uninstall` for inspecting and removing launchers without guessing OS-specific paths, make `crabx init --help` print help, and warn when `CRABX_MINIMUM_RELEASE_AGE` overrode the default during `crabx install`.

## Plan

Found 2026-11-29 in a pre-release audit.

Decided 2026-11-29 (maintainer, /quest-plan):

- ✅ Add multi-crate `crabx install`, `crabx list`, and `crabx uninstall`, reversing deleted `quest/m1/install.md`'s earlier choice to omit `uninstall` (rejected: `list` without `uninstall`; multi-crate `install` only; no CLI additions).
- ✅ Land in `m1` after `m0` (rejected: `m0`).

Implementation notes:

- **Multi-crate `crabx install`** (`src/launcher.rs`):
  - Allow `crabx install [OPTIONS] CRATE[@VERSION]...` when `--bin` is not passed, installing each crate in order and stopping on the first failure (matching `install.sh` and `install.ps1`). Keep `--bin` limited to a single crate spec with a clear error when combined with multiple crates.
- **`crabx list`** (`src/main.rs`, `src/launcher.rs`):
  - Print every recorded launcher (sorted by name): launcher name, installed path, crate spec/options, and status if missing or replaced by another file. Reserve `list` like `init`/`install` (run a crate named `list` as `crabx list@VERSION`), and support `crabx list --help`.
- **`crabx uninstall <NAME>...`** (`src/main.rs`, `src/launcher.rs`):
  - Remove each named crabx-owned launcher file (checking `Found::Launcher` under `Launcher::lock()`, refusing to delete any file crabx does not own) and delete its state record. Removing a recorded launcher whose file is already gone cleans up its stale record; an unknown name fails loudly. Reserve `uninstall` like `init`/`install` (run a crate named `uninstall` as `crabx uninstall@VERSION`), and support `crabx uninstall --help`.
- **`crabx init --help`** (`src/main.rs`, `src/init.rs`):
  - Handle `--help` / `-h` on `crabx init` by printing a concise description and exiting 0 instead of failing with `"crabx init takes no options or arguments"`.
- **`CRABX_MINIMUM_RELEASE_AGE` warning during `crabx install`** (`src/launcher.rs`):
  - When `crabx install` succeeds on an unpinned crate while `CRABX_MINIMUM_RELEASE_AGE` (not the `--minimum-release-age` CLI flag) overrode the default 24h delay and the resolved release is younger than 24h, print a clear stderr note explaining that the launcher does not persist env vars and suggesting pinning `CRATE@VERSION` or passing `--minimum-release-age`.
- Update `README.md`, `src/cli.rs` `after_help`, `tests/launcher.rs`, and `tests/init.rs`.

## Required

- [binary-named-launchers](/quest/m0/binary-named-launchers.md) - `list`, `uninstall`, and multi-crate install build on binary-named launchers
