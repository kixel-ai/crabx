# [M] Differential attestation tests against gh attestation verify

## Goal

Verify `src/trust.rs` differentially against `gh attestation verify` across a corpus of valid and mutated Sigstore/GitHub attestation bundles so crabx is proven never to accept anything `gh` rejects while strictly enforcing crabx's tighter rules (such as rejecting author branch builds and cross-tag bundles).

## Plan

Found 2026-11-29 in a pre-release audit.

Decided 2026-11-29 (maintainer, /quest-plan):

- ✅ Add differential attestation verification tests in `m1` after `m0` (rejected: `m0`; dropping).

Implementation notes:

- Build a test harness (exercising the real `tests/data/*.json` bundles and mutated variants: tampered DSSE signature, wrong artifact digest, wrong repository, wrong release tag, PR ref, author branch ref, self-hosted runner, stripped/tampered Rekor tlog entry, tampered RFC 3161 timestamp, wrong trust root, and cross-tag archive/attestation mismatch).
- Run each fixture offline through `gh attestation verify --bundle <bundle> --custom-trusted-root <root>` (verify which `gh` version and offline flags `flake.nix` / `ubuntu-24.04` provide) and through crabx's verifier, asserting:
  - Whenever `gh attestation verify` rejects a bundle under the matching repo/signer/runner policy, crabx also rejects it.
  - Cases where crabx is intentionally stricter (author workflow on a branch ref, cross-tag mismatch) are explicitly asserted as `crabx rejects` with documented rationale.
- Keep offline differential checks in `just test` if `gh attestation verify --bundle --custom-trusted-root` runs completely offline and fast in the Nix dev shell; otherwise run them in `.github/workflows/e2e.yml`.

## Required

- [harden-trust-and-cargo](/quest/m0/harden-trust-and-cargo.md) - differential tests should cover the hardened Fulcio `runner_environment` and strict `asset_tag` rules
