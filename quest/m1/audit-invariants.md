# [L] Audit invariants

## Goal

Audit repository invariants and hostile-input parser boundaries, propose or plan follow-up property tests or fuzz targets, and update the baseline for the next run.

## Plan

Priority hostile-input parser boundaries noted in the 2026-11-29 pre-release audit (good candidates for property tests or fuzz targets):

- `src/archive.rs`: `archive::extract` (tar/zip bombs, sparse files, path traversal, Windows drive prefixes, duplicate names).
- `src/origin.rs`: `origin::resolve` and `origin::other_release` (arbitrary redirect chains, percent-encoding, SemVer tag extraction).
- `src/trust.rs`: `next_page`, `external_bundle`, and `verify_bundle` (hostile `Link` headers, Snappy expansion tricks, malformed DSSE/SLSA statements).
- `src/install.rs`: `elf_interpreter` (malformed/truncated ELF headers).
- `pipeline/pipeline.py`: `skipped` / `rules_out`, `split_body`, and `collect` ZIP inspection.

Once the invariants are cataloged and verified, link or summarize the invariant-to-test matrix in `SECURITY.md`.

## Role

- advice

## Required

- [m0](/quest/m0/README.md) - the audit runs after it
