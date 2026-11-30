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
  error, never a fallback.
- **Signer binding**: workflow certificates must name the crate's repository and either its own
  workflow or crabx's pipeline (`.github/workflows/crabx.yml` in this repository), from a tag
  matching the release or, for the pipeline only, a branch whose signed provenance names the
  requested crate, version, and a GitHub-hosted runner. GitHub's own release attestations must
  carry GitHub's release-service identity and sign the crate's repository and matching release tag. Every GitHub origin a download touches, including
  redirects, must be that repository, and the release's tag must name the requested version.
- **Attestation ratchet**: once crabx has verified an attestation for any of a crate's author
  releases, it refuses to cache or run an unattested one, since GitHub answers an archive swapped
  for an unattested one as if it were never attested. Before that first verified attestation, such
  a swapped archive runs; see the trust boundaries below.
- **Release age**: an unpinned run picks only releases published at least 24 hours ago by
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
provenance names the `crabx` crate and the version you expect, as `release.py` does. With GitHub's
CLI and `jq`:

```sh
gh release download crabx-v0.2.1 -R kixel-ai/crabx -p 'crabx-x86_64-unknown-linux-gnu-v0.2.1.tgz' &&
gh attestation verify crabx-x86_64-unknown-linux-gnu-v0.2.1.tgz --repo kixel-ai/crabx \
  --signer-workflow kixel-ai/crabx/.github/workflows/crabx.yml --source-ref refs/heads/main \
  --deny-self-hosted-runners --format json > attestation.json &&
jq -e '.[].verificationResult.statement.predicate.buildDefinition.externalParameters
  | select(.crate == "crabx" and .version == "0.2.1")' attestation.json &&
echo verified
```

It prints `verified` only if every step succeeds: `gh attestation verify` fails on any verification
or API error, and `jq -e` fails when no attestation names that crate and version.

The npm packages carry npm provenance from Trusted Publishing; `npm audit signatures` checks the
registry signatures and provenance of `@kixel/crabx` packages in a project that installed them.
