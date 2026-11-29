# [M] Skip targets a crate rules out in its own code

## Goal

A crate says which targets it doesn't support with a target-gated `compile_error!` in its
own source, and needs no pipeline config. The pipeline (`crabx.yml`, `crabx-dry-run.yml`)
skips a target whose build fails only on that crate's own `compile_error!`. It publishes the
other targets and lists the skipped ones, with each `compile_error!` message, in the
GitHub release. Any other build failure still holds back the crate's release, as do mixed
failures and anything the pipeline can't classify. A crate whose
`compile_error!` rules out every target fails its release and its dry run. Discovery doesn't
rebuild a target the release lists as skipped.

## Plan

Decided 2026-11-29 (maintainer, /quest-plan from kixel-ai/swole's /quest-run): ✅ the crate
rules a target out with its own target-gated `compile_error!` (rejected: a per-crate target
list in the caller's config, which adds a config key for each consumer; skipping any failing
target, which hides real build breaks). kixel-ai/swole's `cargo-swole` uses `std::os::unix`
and doesn't compile on Windows. `pipeline-v1.1.0` builds every binary crate on every target,
so that crate's whole release is held back. swole's `quest/m1/release-binaries.md`
waits on this.

Decided 2026-11-29 (maintainer, same session): a crate whose `compile_error!` rules out every
target fails the release.

Telling the crate's `compile_error!` apart from any other error:

- Run the build with `--message-format=json-diagnostic-rendered-ansi`. cargo-zigbuild passes
  it through. Still print each rendered diagnostic to the log, and parse the JSON stream
  on stdout.
- Skip the target only when all of these hold:
  - Cargo's `build-finished` reports failure.
  - At least one `compiler-message` qualifies. Its `package_id` is the crate's own package,
    from `cargo metadata`, and its `level` is `error`. Its primary span is a `compile_error!`
    invocation in a file under the crate's package directory. A direct call reports at its
    invocation span, with no expansion frame. A call inside the crate's own `macro_rules!`
    reports with an expansion chain that ends at `compile_error!`. The diagnostic must be
    the message that a valid call supplied. Rustc expands the argument first, so
    `compile_error!(concat!(...))` is valid. A malformed call also reports at that span but
    is an ordinary error: no argument, or one that doesn't expand to a string literal. Match the span's source text, or the macro name in its expansion chain, plus the
    message, against the diagnostics a real rustc emits. Record those from the gated
    fixture, not from memory.
  - Every other error-level message is either another qualifying message or rustc's
    `aborting due to ...` summary for the crate's own package. That includes errors from
    dependencies, from build scripts, and from the crate's other targets.
  - Cargo's stderr shows no failure that has no `compiler-message`: a failed build script, a
    linker error, a resolver or lockfile error, or a crashed rustc. When in doubt, the
    build fails. Prefer a failed build over a guessed skip.
- A `compile_error!` reached only through a dependency's macro, or emitted by a dependency
  itself, doesn't qualify. That is the dependency failing, not the crate ruling the target
  out.
- Cover the classifier with recorded JSON streams. Include a qualifying stream, a
  dependency's `compile_error!`, a malformed `compile_error!()`, a `concat!` argument (a skip),
  the crate's `compile_error!` alongside a type error, a
  failed build script, a linker failure, and a malformed or truncated stream.

Carrying a skip to the release:

- A skipped build job succeeds. It uploads, in place of the archive, a small artifact under
  the target's artifact name that records the skip and each `compile_error!` message.
  `inventory` and `collect` accept exactly one of the two for each target. A skip
  artifact only removes a target, so a build job that forges one withholds that target's
  archive and gains nothing else.
- The publish job writes the skipped targets and their messages into the release body, in
  a marked section that `pipeline.py` alone owns. Key each record by crate, version, and
  target: several workspace crates at one version and commit can share a bare `vVERSION`
  release. Update only the current crate's records, and keep the rest of the body and
  other crates' records. `discover` reads the section, and doesn't plan a target that the
  release lists as skipped for that crate. A crate that drops its `compile_error!` in a later
  version gets that version's targets built, because each version has its own release.
- A backfill can produce only skips. For example, a release built before musl support has
  six archives and needs the two musl targets, and the crate rules both out. In that case,
  record the skips, then attest and upload nothing. Attest only when the backfill produced
  archives, rather than attesting an empty `archives/*.tgz`.
- Fail when no target has an archive, and name the crate. In `publish`, count the crate's
  existing release assets for that version along with this run's archives, so a skip-only
  backfill passes. The dry run builds the checked-out commit, which may change the gates,
  so it requires at least one archive per crate from this run and counts no release
  assets. The dry run otherwise treats a skip as a pass and lists it in its log.
- Add a fixture crate, or a gated `compile_error!` in the existing fixture, that rules out
  one target. Then `crabx-test.yml` exercises a real skip and the other targets still build.
  Dispatch it and check the skip.
- Document the rule in `pipeline/README.md`: the snippet a crate adds, what counts, and that
  anything else fails.

crabx's runner needs no change. A platform with no archive compiles from crates.io, so the
user sees the crate's own `compile_error!` message.

## Related

- [Bundle license notices](/quest/m1/pipeline-notices.md) - also changes what an archive and a
  release hold. Either one can land first.
- [Tag pipeline-v1.2.0](/quest/m1/pipeline-v1.2.md) - releases this.
