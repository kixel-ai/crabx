binstalk-fetchers is imported from cargo-bins/cargo-binstall at
`e69b6ac6d20c3a0af99cc49f476079138df91e7d` (0.11.0, released with binstalk 0.32.0),
under its included GPL-3.0-only license. Its dependencies use crates.io instead of sibling
paths. crabx compiles the fetchers as a source module so Cargo includes the fork when
packaging crabx; `Cargo.toml.upstream` preserves the original manifest.

`binstalk-target.rs` is the same revision's private target-template adapter from
`crates/binstalk/src/helpers/target_triple.rs`, with its error type exposed directly
and its unit tests omitted. Its license is also GPL-3.0-only.

Local changes:

- Use standard error chains for fetch errors because crabx reports them through `anyhow`.
- Share the abort-on-drop task handle with crabx so a discovery timeout cancels its task.
- Download the found package into a file crabx stages instead of extracting it, so crabx checks
  attestations and unpacks it within its own budgets only after the signature passes. The
  archive, signature files, and quickinstall's target list are read within fixed byte limits.
  The winning GET supplies the archive without resuming a broken transfer. Each install
  still uses a single archive.
- Expose the archive's source once discovery finds it: its resolved URL, the crate's declared and
  redirect-resolved repository, and whether the crate's own `pkg-url` names its repository (it
  does not use `{ repo }`), so crabx binds its origin and release before downloading. Expose
  its SHA-256 after downloading, hashing the same stream minisign checks.
- Qualify internal paths under `crate::fetchers` and compile quickinstall
  unconditionally; crabx enables its use only with `--allow-quickinstall`.
- Remove upstream's test modules and their helpers, some of which need the network or
  upstream's workspace docs. Keep a test that the default templates guess
  `{name}-v{version}` and `{name}-{version}` tags; crabx tests execution and trust offline.
- Fail discovery with a candidate's error when no candidate succeeds, instead of reporting
  a miss, and probe URLs so only a 404, 410, or 403 without rate-limit headers is a miss, so a failed lookup never falls through to a less preferred name or target. Label GitHub API errors as such, not as template errors.
- Fail discovery when the crate's own `pkg-url` cannot render, including per-target
  overrides. Unrenderable built-in templates still count as misses. Validate URLs with
  `{ bin }`, then skip discovery of those assets because they use one archive per binary.
- Drop private-repository support: no repository-privacy query, no download with the
  GitHub token, and a release asset the API finds is confirmed with a public GET.
  Discover public GitHub releases with git refs and web asset lists shared across the
  crate's targets and package names. When a web listing is unavailable, only authenticated
  discovery uses the REST API. Tag and listing requests stay on their GitHub origins.
- Check a token with GitHub once before discovery's first API query. Return a named token
  error if the check or the REST lookup gets a 401.

Upstream: https://github.com/cargo-bins/cargo-binstall
