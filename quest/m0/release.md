# [S] Release crabx with the m0 fixes

## Goal

Bump `version` in `Cargo.toml` (to `0.3.0`, reflecting binary-named launchers) and confirm `.github/workflows/release.yml` publishes the new release to crates.io, GitHub Releases (with attested binaries), and npm so `crabx.kixel.me`'s installers and `npx @kixel/crabx@latest install` deliver the `m0` security, dependency, and launcher changes before promotion.

## Plan

Added 2026-11-29 after `/quest-plan` review caught that merging the `m0` quests to `main` does not update the binary `install.sh`, `install.ps1`, or `npx @kixel/crabx@latest install` serve until a new version is published.

- Bump `version` in `Cargo.toml` (and `Cargo.lock`) to `0.3.0`, run `just ci`, and land on `main`.
- After merge, confirm the `Release` workflow on `main` succeeds through `crate`, `binaries`, `npm`, and `npm-check`, and that `curl --proto '=https' --tlsv1.2 -fsSL https://crabx.kixel.me/install.sh | sh` (into a temporary `CRABX_INSTALL_DIR`) installs `0.3.0`.

## Required

- [harden-trust-and-cargo](/quest/m0/harden-trust-and-cargo.md) - included in this release
- [drop-binstalk-dep](/quest/m0/drop-binstalk-dep.md) - included in this release
- [installer-self-install](/quest/m0/installer-self-install.md) - deployed installers match this release
- [binary-named-launchers](/quest/m0/binary-named-launchers.md) - included in this release
- [security-md-and-docs](/quest/m0/security-md-and-docs.md) - README and SECURITY.md ship with this release
