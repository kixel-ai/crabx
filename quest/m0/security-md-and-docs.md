# [S] Add SECURITY.md and restructure README.md for humans and agents

## Goal

Add `SECURITY.md` with private vulnerability reporting and an explicit threat model, restructure `README.md` with clear headings and a CLI/environment reference (mirrored in `crabx --help`), and accept full GitHub URLs in `crabx.kixel.me`'s setup form.

## Plan

Found 2026-11-29 in a pre-release audit.

Decided 2026-11-29 (maintainer, /quest-plan):

- ✅ Land in `m0` before site promotion (rejected: deferring to `m1`).
- ✅ Document the `curl | sh` / `curl.exe | iex` trust boundary factually in `SECURITY.md` and `README.md` and contrast crabx's own install paths (npm packages are attestation-verified by `release.py` and published via npm Trusted Publishing; `cargo install --locked crabx` compiles from crates.io) without recommending other tools (rejected: adding `gh attestation verify` or Pages checksum manifests to the shell installers; recommending third-party tools).

Changes to make:

- **`SECURITY.md`**:
  - Private vulnerability reporting instructions (GitHub Security Advisories for `kixel-ai/crabx`).
  - Concise threat model and trust boundaries:
    - What crabx verifies (Sigstore/GitHub attestations with TUF roots, repository/tag/crate/version/runner binding, attestation ratchet, 24h release-age delay, bounded streaming/unpacking, Cargo checkout isolation, build-job vs publish-job credential separation).
    - Explicit trust boundaries and non-goals:
      - `curl | sh` / `curl.exe | iex` trust HTTPS + `crabx.kixel.me` + GitHub Releases directly (unlike `@kixel/crabx` on npm, whose archives `release.py` verifies against attestations before publishing, or `cargo install --locked crabx`).
      - First-run unattested author releases are allowed unless `--require-attestation` is passed.
      - In `crabx-build.yml`, each `(crate, version, target)` builds in its own read-only matrix job, while GitHub Actions artifact storage is scoped to the whole workflow run (so a compromised build job could tamper with artifacts within the same repository's run); the hard credential boundary is the separate `publish` job, which runs no crate code and is the only job holding write and attestation permissions.
  - A short factual "Verify crabx's own releases" reference (how to inspect a release archive's provenance or npm package signatures if desired) without recommending switching to other tools.
  - Note that [audit-invariants](/quest/m1/audit-invariants.md) can link its invariant-to-test matrix here once run.
- **`README.md` and `src/cli.rs`**:
  - Break `README.md`'s 234-line wall of prose into scannable `##` sections (Install, Usage, Launchers, Options & Environment Variables, Trust & Verification, Release Age & Caching, For Maintainers, Development & Releases) without changing factual claims or adding marketing copy.
  - Surface `GH_TOKEN`, `GITHUB_TOKEN`, `CRABX_INSTALL_DIR`, `CRABX_VERSION`, and `CRABX_INSTALL` in `README.md`'s reference table and mention the relevant runtime env vars (`GH_TOKEN`/`GITHUB_TOKEN`, `CRABX_INSTALL_DIR`) in `crabx --help` / `crabx install --help`.
- **`site/site.js` & `site/link.test.mjs`**:
  - Normalize pasted full GitHub URLs (optional `https://github.com/` prefix, trailing `/`, optional `.git` suffix) into `owner/repo` before validation, with unit tests in `site/link.test.mjs`.

## Related

- [harden-trust-and-cargo](/quest/m0/harden-trust-and-cargo.md) - trust checks documented in `SECURITY.md`
- [binary-named-launchers](/quest/m0/binary-named-launchers.md) - launcher docs in `README.md`
