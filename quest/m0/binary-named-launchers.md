# [M] Name launchers after the resolved binary

## Goal

Name each launcher `crabx install` creates after the resolved binary (for example, `crabx install ripgrep` puts `rg` on PATH and `crabx install --bin a pkg` puts `a` on PATH) so multi-binary crates and crates whose binary name differs from their crate name work naturally on PATH.

## Plan

Found 2026-11-29 in a pre-release audit. Revisits the initial crate-named launcher choice from deleted `quest/m1/install.md` (`94cd61c`).

Decided 2026-11-29 (maintainer, /quest-plan):

- ✅ Name launchers after the resolved binary, e.g. `ripgrep` -> `rg` and `--bin a pkg` -> `a` (rejected: crate-named by default with binary name only when `--bin` is passed; keeping crate-named launchers everywhere).
- ✅ Land in `m0` before site promotion so early users do not accumulate crate-named launchers before the announcement (rejected: deferring to `m1`).

Implementation notes:

- In `src/launcher.rs`:
  - Resolve the crate and its selected binary (`record.binary(parsed.bin.as_deref(), &spec.name)?`) first, strip `EXE_SUFFIX` to get the launcher name (lowercased for the record key and case-insensitive checks, preserving exact casing or lowercasing cleanly on Unix as appropriate; keep Windows case-insensitivity consistent with `launcher::name()`).
  - Reserve `crabx` case-insensitively on the resolved launcher name (not only on `spec.name`), refusing to overwrite crabx itself if a crate ships a binary named `crabx`.
  - Run the pre-resolve `check()` only when the target binary name is already known upfront (`--bin` passed) or after resolving before linking; preserve the lock ordering (never hold `Launcher::lock()` while resolving/building) and re-check under the lock before linking.
  - Because `launcher::args` keys records by the launcher name, installing `--bin a pkg` and `--bin b pkg` now creates distinct launchers `a` and `b` with distinct records (`a.json` and `b.json`) instead of overwriting `pkg`.
  - Keep existing `0.2.x` crate-named launchers working until deleted; update the stderr confirmation message to name both the installed launcher path and the crate/binary it runs.
- Update `README.md`, `tests/launcher.rs`, and `tests/install.sh` / `e2e.yml` as needed (for example, testing a crate whose binary differs from its crate name, such as `ripgrep` -> `rg` or a fixture binary). Dispatch `e2e.yml` on the PR branch before queueing (per `CONTRIBUTING.md`).
