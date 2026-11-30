# [S] Delegate shell installer self-install to crabx install

## Goal

Have `install.ps1` (and `install.sh` for crabx 0.2.0 and later) delegate self-installation, safe running-executable replacement on Windows, PATH setup, and launcher relinking to the extracted `crabx install`, eliminating duplicated Windows registry PATH code and fixing `install.ps1` failing when `crabx.exe` is running.

## Plan

Found 2026-11-29 in a pre-release audit. Caused by `kixel-ai/rust2#826` (`5e14f8e`), where `install.ps1` used `Move-Item -Force` directly over `crabx.exe` and duplicated PATH logic later also added to `src/launcher.rs`.

Decided 2026-11-29 (maintainer, /quest-plan):

- ✅ Land in `m0` before site promotion (rejected: deferring to `m1`; dropping).
- ✅ Keep `src/launcher.rs`'s PowerShell call for updating Windows User `Path` rather than introducing `unsafe` Win32 registry FFI, since it only runs during `crabx install` and delegating from `install.ps1` already removes the duplicated script (rejected: replacing PowerShell in `src/launcher.rs` with Win32 FFI).
- ✅ Do not add in-script checksum or `gh attestation verify` checks to `install.sh` / `install.ps1`; keep them zero-dependency and document the trust boundary in [security-md-and-docs](/quest/m0/security-md-and-docs.md) (rejected: running `gh attestation verify` in the installers, which breaks when `gh` is installed without auth; publishing a Pages SHA-256 manifest).

Implementation notes:

- In `install.ps1`:
  - For crabx `>= 0.2.0`: extract `crabx.exe` into `$temp\$name\crabx.exe` and run `& "$temp\$name\crabx.exe" install` (with `CRABX_INSTALL_DIR` already propagated when set), then install any requested crates with `& $crabx install $spec`. Keep `$env:Path` updated for the current session if `$dir` is not already present, and remove the duplicated `[Microsoft.Win32.Registry]` block (or keep it only for `$old` `< 0.2.0` if `< 0.2.0` compatibility is still tested in `test_release.py`).
  - Confirm that replacing `crabx.exe` while an existing `crabx.exe` or launcher is running succeeds via `src/launcher.rs`'s `.crabx-old` rename-aside flow.
- In `install.sh`:
  - For crabx `>= 0.2.0`: consider running `"$temp/$name/crabx" install` instead of duplicating `mkdir`/`mktemp`/`chmod`/`mv` and the `PATH` warning, keeping the direct copy fallback for `< 0.2.0` if `test_release.py` still exercises `CRABX_VERSION=0.1.0`.
- Update `test_release.py` to match and dispatch `e2e.yml` on the PR branch before queueing (per `CONTRIBUTING.md`, since `site.yml` deploys both installers on merge).
