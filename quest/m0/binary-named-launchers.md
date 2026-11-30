# [M] Name launchers after the resolved binary

## Goal

Name each launcher `crabx install` creates after the resolved binary (for example, `crabx install ripgrep` puts `rg` on PATH and `crabx install --bin a pkg` puts `a` on PATH), binding each launcher to its crate and binary so multi-binary crates and crates whose binary name differs from their crate name work safely on PATH without silently replacing another launcher.

## Plan

Found 2026-11-29 in a pre-release audit. Revisits the initial crate-named launcher choice from deleted `quest/m1/install.md` (`94cd61c`).

Decided 2026-11-29 (maintainer, /quest-plan):

- ✅ Name launchers after the resolved binary, e.g. `ripgrep` -> `rg` and `--bin a pkg` -> `a` (rejected: crate-named by default with binary name only when `--bin` is passed; keeping crate-named launchers everywhere).
- ✅ Land in `m0` before site promotion so early users do not accumulate crate-named launchers before the announcement (rejected: deferring to `m1`).

Implementation notes:

- **Binary-basename validation** (`src/launcher.rs`):
  - A crate can ship a binary name such as `7tool` that `cache::valid_binary` / `binstalk_bins::is_valid_bin_name` accept, while `cli::Spec::parse` rejects names not starting with an ASCII letter.
  - Validate launcher names with the same safe binary-basename check (rejecting empty, `.`, `..`, path separators, `:`, `\0`, and ensuring `binstalk_bins::is_valid_bin_name`) in both `launcher::install` and `launcher::args` so every installed launcher can be looked up and run.
- **Bind the launcher record to the resolved `--bin`** (`src/launcher.rs`):
  - Resolve the crate and its selected binary (`record.binary(parsed.bin.as_deref(), &spec.name)?`) first, strip `EXE_SUFFIX` to get the launcher name (preserving safe filename/case rules consistent with `launcher::name()`), and always record `--bin <resolved-bin>` in `launcher.args` (unless already present) so a later unpinned release adding a second binary or renaming its default never makes `rg` ambiguous or switches what `rg` runs.
  - Reserve `crabx` case-insensitively on the resolved launcher name (not only on `spec.name`), refusing to overwrite crabx itself if a crate ships a binary named `crabx`.
- **Prevent silent launcher hijacking / cross-crate or legacy conflicts** (`src/launcher.rs`):
  - Binary names are not unique across crates, and a live `0.2.x` legacy launcher can be named `pkg` while running a differently named binary `a` either explicitly (`crabx install --bin a pkg`) or implicitly (when `a` was the release's sole binary and the record omits `--bin`).
  - Under `Launcher::lock()`, extend `check()` so when a live launcher record already exists at the target name (or in another directory), it parses the existing record's crate name (case-insensitive, ignoring `@version`) and its `--bin` option. If the existing record omits `--bin`, treat its target binary as unknown rather than assuming it matches the crate name: refuse to overwrite the live launcher unless the check can establish that the existing and new launchers select the same `(crate, binary)` (for example, by confirming the existing record's `--bin` matches, or for a legacy record omitting `--bin` only if the existing record's cached release unambiguously resolves to the same binary, otherwise fail closed). The error must name the existing launcher path and what it runs, and tell the user to delete it before retrying. Reinstalling the same `(crate, binary)` (e.g. changing version or options when the existing record binds `--bin`) remains allowed.
  - Run a pre-resolve `check()` only when the target binary name is already known upfront (`--bin` passed) or after resolving before linking; never hold `Launcher::lock()` while resolving/building, and always re-check under `Launcher::lock()` before linking.
- **Tests and docs**:
  - Update stderr output to name both the installed launcher path and the crate/binary it runs.
  - Update `README.md`, `tests/launcher.rs` (including a binary starting with a digit like `7tool`, cross-crate binary-name collision refusal, legacy `0.2.x` `--bin a pkg` conflict refusal, legacy `0.2.x` implicit-binary record without `--bin` conflict refusal, multi-binary installs from one crate, and verifying `--bin` is persisted), and `tests/install.sh` / `e2e.yml` as needed. Dispatch `e2e.yml` on the PR branch before queueing (per `CONTRIBUTING.md`).
