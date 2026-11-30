# [S] Delegate shell installer self-install to crabx install

## Goal

Have `install.ps1` (and `install.sh` for crabx 0.2.0 and later) delegate self-installation, safe running-executable replacement on Windows, PATH setup, and launcher relinking to the extracted `crabx install`, eliminating duplicated Windows registry PATH code for current versions and fixing `install.ps1` failing when `crabx.exe` is running, while keeping pinned pre-0.2.0 self-installs working.

## Plan

Found 2026-11-29 in a pre-release audit. Caused by `kixel-ai/rust2#826` (`5e14f8e`), where `install.ps1` used `Move-Item -Force` directly over `crabx.exe` and duplicated PATH logic later also added to `src/launcher.rs`.

Decided 2026-11-29 (maintainer, /quest-plan):

- ✅ Land in `m0` before site promotion (rejected: deferring to `m1`; dropping).
- ✅ Keep `src/launcher.rs`'s PowerShell call for updating Windows User `Path` rather than introducing `unsafe` Win32 registry FFI, since it only runs during `crabx install` and delegating from `install.ps1` already removes the active duplicate path (rejected: replacing PowerShell in `src/launcher.rs` with Win32 FFI).
- ✅ Do not add in-script checksum or `gh attestation verify` checks to `install.sh` / `install.ps1`; keep them zero-dependency and document the trust boundary in [security-md-and-docs](/quest/m0/security-md-and-docs.md) (rejected: running `gh attestation verify` in the installers, which breaks when `gh` is installed without auth; publishing a Pages SHA-256 manifest).

Implementation notes:

- In `install.ps1`:
  - For crabx `>= 0.2.0`: extract `crabx.exe` into `$temp\$name\crabx.exe` and run `& "$temp\$name\crabx.exe" install` (with `CRABX_INSTALL_DIR` already propagated when set), update `$env:Path` for the current PowerShell session if `$dir` is missing, and then install any requested crates with `& $crabx install $spec`.
  - Keep the direct copy + Windows User `Path` setup fallback strictly for `$old` (`< 0.2.0`) so documented `CRABX_VERSION=0.1.0` self-installs never invoke `install` as a crate or lose Windows PATH setup.
  - Confirm that replacing `crabx.exe` while an existing `crabx.exe` or launcher is running succeeds via `src/launcher.rs`'s `.crabx-old` rename-aside flow.
- In `install.sh`:
  - For crabx `>= 0.2.0`: delegate self-install to `"$temp/$name/crabx" install` (with `CRABX_INSTALL_DIR` exported when set), keeping the direct staging/move + `PATH` warning fallback for `< 0.2.0` (`0.0.* | 0.1.*`) so `CRABX_VERSION=0.1.0` self-installs keep working.
- Update `test_release.py` to add an offline test verifying pinned `CRABX_VERSION=0.1.0` self-installs (no named crates) still install via the fallback path without invoking `crabx install`, alongside the `>= 0.2.0` delegation tests.
- Dispatch `e2e.yml` on the PR branch before queueing (per `CONTRIBUTING.md`, since `site.yml` deploys both installers on merge).
