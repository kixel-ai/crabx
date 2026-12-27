# Security

## Reporting a vulnerability

Report vulnerabilities privately through GitHub's
[private vulnerability reporting](https://github.com/kixel-ai/crabx/security/advisories/new)
for `kixel-ai/crabx`. Don't open a public issue or pull request for one.
Reports about the release pipeline (`pipeline/`, `.github/workflows/crabx*.yml`) belong here too.

## Threat model

crabx downloads and runs a binary that a crate's author, or crabx's pipeline in the author's
repository, built. It defends against a tampered or swapped release archive, a release signed by
anyone but the crate's repository or crabx's pipeline, a freshly hijacked crates.io release, and a
hostile archive or index response. It trusts crates.io's index, GitHub's attestations API, and
Sigstore's and GitHub's trust roots, and it trusts the crate's author and repository: a malicious
author's attested release runs.

### What crabx verifies

- **Attestations**: for GitHub repositories, crabx looks up the archive's SHA-256 in GitHub's
  attestations API before decompressing anything, and verifies each bundle's certificate,
  signature, digest, and transparency log or RFC 3161 time against Sigstore's production root or
  GitHub's, both refreshed through TUF. A malformed bundle or an API or verification failure is an
  error, never a fallback. Redirects for attestation pages stay on `https://api.github.com`.
  External bundle downloads can redirect across HTTPS origins and carry no GitHub credential.
- **Signer binding**: workflow certificates must name the crate's repository and either its own
  workflow or crabx's pipeline (`.github/workflows/crabx.yml` in this repository). The author's
  workflow must sign from a tag. GitHub release attestations must carry GitHub's release-service
  identity and sign the crate's repository and tag. In both cases the tag must match the GitHub
  release asset's decoded tag exactly. If the asset URL supplies no GitHub release tag, the
  attested tag must be `VERSION` or `vVERSION`.
- **Pipeline provenance**: for builds from branches and tags, signed SLSA provenance binds the
  archive to the requested crate and version. The Fulcio certificate and the provenance must
  both record `runner_environment` as `github-hosted`. A build's triggering tag may differ from
  the release tag.
- **Release origins**: any GitHub repository named by an archive URL or redirect must agree
  with the repository checked for attestations. The asset path must start with
  `/<owner>/<repo>/releases/download/<tag>/<asset>` with a nonempty tag and asset to supply a
  release tag. A GitHub release archive's tag must name the requested version.
- **Attestation ratchet**: once crabx has verified an attestation for any of a crate's author
  releases, it refuses to cache or run an unattested one, since GitHub answers an archive swapped
  for an unattested one as if it were never attested. Before that first verified attestation, such
  a swapped archive runs; see the trust boundaries below.
- **Release age**: by default, an unpinned run picks only releases published at least 24 hours ago by
  crates.io's `pubtime`, and a yank stops a release from running unpinned once a refresh sees it.
- **Bounded input**: every download, unpack, index file, signature, and attestation response has a
  size, count, or time budget; archives never unpack links, and a `.crate` is checked against
  crates.io's index checksum before it is decompressed.
- **Cargo isolation**: a fallback build runs `cargo install --locked` from the filesystem root, and
  Cargo or rustup configuration the current checkout could plant (`CARGO_HOME` or a target
  directory inside it, configuration in its parents or at the root) is an error.
- **Pipeline credentials**: in the pipeline, build jobs hold read-only tokens and no OIDC
  permission; only the `publish` job, which runs no crate code, holds write and attestation
  permissions.
- **Pipeline discovery**: the current manifest's `publish = false` or explicit registry list
  without `crates-io`, including `publish = []`, skips crates.io discovery and backfills.
  Workspace-inherited `publish` settings keep the manifest eligible for discovery.

[README.md](README.md#trust-and-verification) and [pipeline/README.md](pipeline/README.md) give
the full rules.

### Trust boundaries and non-goals

- **Shell installers**: `curl ... install.sh | sh` and `curl.exe ... install.ps1 | iex` run
  whatever `crabx.kixel.me` serves over HTTPS, and the binary they fetch from GitHub Releases, with
  no attestation check. By contrast, `release.py` verifies the GitHub Release archives the
  `@kixel/crabx` npm packages are built from against their attestations, then publishes the
  packages through npm Trusted Publishing, which adds npm provenance; `cargo install --locked crabx`
  compiles crabx from crates.io.
- **Unattested first runs**: a crate whose releases carry no attestation, or are hosted outside
  GitHub, runs until crabx has verified an attestation for it. Since crabx looks attestations up
  by the downloaded archive's digest, this includes a crate that does attest, whose archive was
  swapped for an unattested one before this machine first verified one of its attestations. Pass
  `--require-attestation` to refuse any release without one from the first run.
- **Pipeline artifacts**: in `crabx-build.yml`, each `(crate, version, target)` builds in its own
  read-only matrix job, but GitHub Actions artifact storage is scoped to the whole workflow run,
  so a build job that subverts its runner could replace another target's artifact in the same
  repository's run. The hard credential boundary is the separate `publish` job.
- **Opt-in third parties**: `--allow-quickinstall` runs cargo-quickinstall's builds, checked
  against its minisign signature, not the author's attestation. `--build` compiles the crate's
  source, which runs its build scripts.
- **Private repositories and GitHub Enterprise Server** are outside the supported boundary.

## Verify crabx's own releases

crabx's release archives are attested by its pipeline on `main`. The signer alone doesn't name a
release, since every crabx release is signed by the same workflow, so check that the signed
provenance names the `crabx` crate and the version you expect. Check the runner environment in
both the certificate and provenance. With GitHub's CLI and `jq`:

```sh
gh release download crabx-v0.2.1 -R kixel-ai/crabx -p 'crabx-x86_64-unknown-linux-gnu-v0.2.1.tgz' &&
gh attestation verify crabx-x86_64-unknown-linux-gnu-v0.2.1.tgz --repo kixel-ai/crabx \
  --signer-workflow kixel-ai/crabx/.github/workflows/crabx.yml --source-ref refs/heads/main \
  --deny-self-hosted-runners --format json > attestation.json &&
jq -e '.[].verificationResult
  | select(.signature.certificate.runnerEnvironment == "github-hosted")
  | .statement.predicate.buildDefinition
  | select(.internalParameters.github.runner_environment == "github-hosted")
  | .externalParameters
  | select(.crate == "crabx" and .version == "0.2.1")' attestation.json &&
echo verified
```

It prints `verified` when `gh attestation verify` succeeds and `jq -e` finds a verified attestation
with the expected crate, version, and runner claims.

The npm packages carry npm provenance from Trusted Publishing; `npm audit signatures` checks the
registry signatures and provenance of `@kixel/crabx` packages in a project that installed them.

## Invariant-to-test matrix

The matrix links security checks and hostile-input parsers to their offline tests. Run `just ci`
for the local suites. `release-checks.yml` also runs the Windows display-path tests and the
PowerShell redirect checks. **Verification depth** notes gaps and proposed property tests.

The maintainers keep [#215](https://github.com/kixel-ai/crabx/issues/215),
[#216](https://github.com/kixel-ai/crabx/issues/216), [#217](https://github.com/kixel-ai/crabx/issues/217)
and [#218](https://github.com/kixel-ai/crabx/issues/218) public as hardening gaps. They fall
outside the vulnerability-report bar under the threat model above because they require a
malicious release from a trusted repository or only exhaust local memory. Report suspected
vulnerabilities privately as described [above](#reporting-a-vulnerability).

| Invariant or parser boundary | Code | Tests | Verification depth |
| --- | --- | --- | --- |
| **Attestation queries and pagination**. A first-page 404 means no attestation. Other API failures after retries, cross-origin API redirects, an expired verification deadline and multi-item pages fail verification. For recognized `rel="next"` links, crabx checks the URL, origin, page size and page count and rejects an empty current page. | `src/trust.rs` (`verify`, `within_deadline`, `attestations`, `query`, `next_page`, `read_page`, `one_attestation`), `src/network.rs` (`github_api_client_builder`) | `src/trust/verification.rs` (deadline and empty page), `src/trust.rs` (`attestation_queries_retry_transient_errors_and_fail_closed`, `an_attestation_page_holds_at_most_one_attestation`, `github_cursor_pagination_preserves_the_cursor_and_api_boundary`), `src/network.rs` (`github_api_rejects_cross_origin_redirects_even_if_they_return`) | Paused clock, page fixtures and loopback HTTP. Unrecognized relations are ignored. Property tests proposed in [#220](https://github.com/kixel-ai/crabx/issues/220). |
| **Bundle verification**. Bound Snappy expansion and separate public-good Rekor/SCT verification from GitHub timestamp verification. | `src/trust.rs` (`external_bundle`, `attestations`, `verify_bundle`) | `src/trust.rs` (`external_bundles_decode_raw_snappy_and_reject_corruption`, `release_attestations_need_an_in_toto_payload`), `src/trust/differential.rs` | Differential against `gh attestation verify` for `verify_bundle`. Examples for Snappy and malformed JSON/DSSE/SLSA. Property tests proposed in [#220](https://github.com/kixel-ai/crabx/issues/220). |
| **Signer & pipeline provenance binding** (author tag match, GitHub release-service identity, pipeline SLSA `crate`/`version`/`github-hosted` runner in cert and predicate) | `src/trust.rs` (`authorize`, `check_build`, `release`), `pipeline/pipeline.py` (`provenance`), `release.py` (`verify`) | `src/trust.rs` (`github_release_checks_repository_tag_and_trust_domain`, `author_refs_match_the_exact_release_tag_when_the_asset_names_one`, `the_pipelines_signed_statement_names_the_crate_version_and_runner`, `a_real_pipeline_attestation_binds_the_crate_and_version`), `src/trust/differential.rs`, `pipeline/test_pipeline.py` (`test_provenance_uses_githubs_workflow_build_type`), `test_release.py` (`test_attestation_must_name_this_crate_and_version`) | Differential + unit |
| **Release origin & version-tag binding**. The resolved repository, explicit `pkg-url` and redirects must agree on the GitHub repository, allowing renames. A CDN hop needs a preceding GitHub repository URL (including raw file paths) with no intervening non-CDN detour. Release tags must name the requested version. Proofs precede decompression. | `src/origin.rs` (`resolve`, `release_asset`, `other_release`, `release`, `origin`, `repository_url`, `Redirects`), `src/install.rs` (`Package::install`, `fetch_package`) | `src/origin.rs` unit tests, `src/install.rs` (`archives_unpack_only_after_their_proofs_pass`, `malformed_gnu_pkg_url_stops_before_musl_install`) | Examples. Trailing-dot host normalization tracked in [#215](https://github.com/kixel-ai/crabx/issues/215). Property tests proposed in [#220](https://github.com/kixel-ai/crabx/issues/220). |
| **Attestation ratchet & strict modes** (ratchet blocks unattested author releases across runs with lock across publish/exec; `--require-attestation` refuses unattested releases and source builds; `--no-build`/`CRABX_NO_BUILD` refuses fallback builds) | `src/ratchet.rs`, `src/network.rs` (`unpinned`, `refresh`, `refresh_command`), `src/install.rs` (`cached`, `usable`, `compile_fallback`), `src/cli.rs` | `src/ratchet.rs` unit tests, `src/network.rs` (`an_active_ratchet_runs_the_newest_attested_release_and_refreshes`, `refreshes_carry_the_runs_policy`, `no_build_runs_an_older_prebuilt_release_over_a_compiled_one_and_refreshes`), `src/install.rs` (`no_build_refuses_the_fallback_naming_the_release_and_a_recovery`), `src/cli.rs` (`no_build_comes_from_the_flag_or_a_strictly_parsed_variable`), `tests/execute.rs` (`a_verified_attestation_refuses_later_unattested_releases`, `no_build_never_runs_a_compiled_fallback`), `tests/launcher.rs` (`launchers_replay_require_attestation`, `launchers_replay_no_build`) | Unit + integration |
| **Release age & sparse-index caching**. Unpinned runs select stable, non-yanked releases old enough for the configured delay. Missing `pubtime` fails selection only when the delay is nonzero and selection reaches that release. Parsing rejects malformed timestamps on stable, non-yanked entries. Corrupt cache state and a 304 without a cached validator fail. | `src/index.rs`, `src/network.rs` (`Failure`) | `src/index.rs` unit tests, `src/network.rs` (`unpinned_runs_refresh_only_when_a_check_is_due_or_a_newer_release_qualifies`, `failures_back_off_and_each_diagnostic_has_one_claim`), `tests/execute.rs` (`unpinned_runs_apply_their_own_delay_to_the_cached_index`, `cached_runs_report_diagnostics_once`) | Unit + integration |
| **Downloads and registry manifests**. Bound response sizes and download time. Check the compressed `.crate` SHA-256 against the index before gunzip and bound the tar stream, manifest and target count. | `src/registry.rs` (`manifest`, `find`, `read_verified`, `read`, `Targets`), `src/network.rs` (`spool`), `vendor/binstalk-fetchers/src/common.rs`, `src/install.rs` (`download_builder`) | `src/registry/checksum.rs` and `src/registry.rs` unit tests, `src/network.rs` (`spooling_fails_past_its_limit_whether_or_not_the_length_is_declared`), `vendor/binstalk-fetchers/src/common.rs` (`signatures_and_archives_stop_at_their_limit`), `src/install.rs` (`stalled_downloads_have_read_and_total_deadlines`) | File fixtures, loopback HTTP and a paused clock. |
| **Archive extraction**. Limit decompressed bytes, bytes written, paths and ZIP directory reads. Reject traversal, Windows drive prefixes on Windows and repeated file writes. Skip links. | `src/archive.rs` (`extract`, `Output::claim`, `Limited`, `Metered`) | `src/archive.rs` unit tests for tar/ZIP budgets, sparse holes, overlong names, traversal, repeated files and skipped links | Examples. Extraction limits leave XZ decoder memory uncapped ([#216](https://github.com/kixel-ai/crabx/issues/216)). ZIP name handling tracked in [#218](https://github.com/kixel-ai/crabx/issues/218). Property tests proposed in [#219](https://github.com/kixel-ai/crabx/issues/219). |
| **ELF static musl check** (64-bit LE ELF, exact entry size, bounded program-header table, rejects `PT_INTERP` musl binaries; `src/install.rs` also checks target `e_machine`) | `src/install.rs` (`elf_interpreter`), `pipeline/pipeline.py` (`interpreter`) | `src/install.rs` (`only_dynamic_elf_names_an_interpreter`), `pipeline/test_pipeline.py` (`test_musl_build_must_be_static`) | Example-based (property tests proposed in [#219](https://github.com/kixel-ai/crabx/issues/219)) |
| **Cargo isolation, atomic `v2` cache & launcher safety** (Cargo runs from root; rejects checkout-controlled `CARGO_HOME`/`CARGO_TARGET_DIR`/configs; `v2` isolated from `v1`; launchers never clobber foreign files or other crates; Windows display paths simplified via `dunce` without altering stored identity) | `src/cargo.rs`, `src/cache.rs`, `src/launcher.rs` | `src/cargo.rs`, `src/cache.rs`, and `src/launcher.rs` unit tests (Windows `display_path_*` tests run in `release-checks.yml`), `tests/execute.rs`, `tests/launcher.rs` | Unit + integration |
| **Pipeline credentials, artifact staging, offline SPDX notices and discovery**. Read-only build jobs strip the variables listed in `RUNNER_ENV` before running Cargo. Check each artifact's digest and single ZIP member, use offline SPDX data and filter discovery by publish settings. | `pipeline/pipeline.py` (`build`, `inventory`, `collect`, `spdx`, `releasable`, `published`, `install_auditable`), `release.py`, `.github/workflows/crabx*.yml`, `.github/workflows/release.yml`, `.github/actions/crabx-archives/action.yml` | `pipeline/test_pipeline.py` (`test_build_runs_cargo_without_runner_apis`, `test_cargo_auditable_installs_only_its_pinned_digest`, `test_inventory`, `test_collect`, `test_collect_accepts_a_skip_record_in_place_of_an_archive`, `test_spdx_offline`, `test_discovery_queries_only_crates_io_publishable_manifests`, `test_registry_metadata`), `test_release.py` (workflow credentials, pins, layout) | Examples for `collect`. ZIP decompression tracked in [#217](https://github.com/kixel-ai/crabx/issues/217). Property tests proposed in [#221](https://github.com/kixel-ai/crabx/issues/221). |
| **Skipped targets**. Skip only for a crate's own `compile_error!`. `split_body` parses the whole release body. `valid_skip` limits message count and length per record. `with_skips` applies `MAX_BODY` to the rewritten output. | `pipeline/pipeline.py` (`skipped`, `rules_out`, `split_body`, `valid_skip`, `with_skips`) | `pipeline/test_pipeline.py` (`test_a_crates_own_compile_error_skips_its_target`, `test_any_other_failure_still_fails_the_build`, `test_a_stream_the_classifier_cannot_read_fails_the_build`, `test_the_classifier_agrees_with_the_compiler_in_use`, `test_skip_records_are_bounded_and_single_line`, `test_the_skip_section_survives_hostile_messages`, `test_a_malformed_skip_section_names_what_to_do`, `test_publish_lists_skipped_targets_without_touching_the_rest`) | Compiler comparison for `skipped`/`rules_out`. Examples for parsing and rewriting, with no direct test of the `MAX_BODY` cutoff. Parser gaps in [#217](https://github.com/kixel-ai/crabx/issues/217), property tests proposed in [#221](https://github.com/kixel-ai/crabx/issues/221). |
| **Installer downloads**. Both installers require HTTPS through redirects. `install.sh` and the published `curl.exe` command that fetches `install.ps1` require TLS 1.2 or newer. PowerShell's own downloads enable TLS 1.2 while retaining any older protocols already enabled. | `install.sh`, `README.md`, `install.ps1` (`SecurityProtocol`, `Get-Https`) | `test_release.py` (`test_every_curl_refuses_plaintext_and_old_tls`, `PublishedCommands`), `tests/install-redirect.ps1` (`release-checks.yml`) | Checks curl flags and redirects. The PowerShell redirect test does not check a minimum TLS version. |
| **Installer inputs and workflow setup**. Check versions and crate arguments and avoid overwriting an existing caller workflow. | `install.sh`, `install.ps1`, `src/init.rs`, `site/link.js`, `npm/crabx.js` | `test_release.py` (installer and npm tests), `src/init.rs`, `tests/init.rs`, `site/link.test.mjs` | Unit and script integration |
