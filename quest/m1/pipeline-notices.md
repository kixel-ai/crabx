# [M] Bundle license notices in every pipeline archive

## Goal

Every archive the pipeline builds, through `crabx.yml`, `crabx-dry-run.yml`, and the fixture,
carries a generated notices file beside its binaries. The file covers the crate and every
dependency compiled into those binaries for that target with all features. It holds each
package's name, version, license expression, and license and notice texts. The dry run checks
it on every target, so a release that can't generate its notices fails before it publishes.
The crate needs no new config.

## Plan

Decided 2026-11-29 (maintainer, /quest-plan from kixel-ai/swole's /quest-run): ✅ bundle
license notices in every archive (rejected: not shipping prebuilt binaries). MIT and Apache-2.0
require redistributed binaries to carry their copyright and license notices, and the
archives that `pipeline-v1.1.0` builds hold only the executables. kixel-ai/swole's
`quest/m1/release-binaries.md` waits on this.

- Generate the file in the build job, after a successful build. That job already has the
  source, the lockfile, and the downloaded registry sources. The publish job never runs Cargo, so it
  can't generate the file.
- Cover what links into the binaries. Use the target's resolve graph with all features and
  `--locked`, from `cargo metadata --filter-platform <target>` or a tool that reads it, and
  follow normal dependencies only. Build dependencies, proc-macros, and dev-dependencies don't
  link, so leave them out. A `-sys` crate's bundled native library ships under its own
  package's license files, which this collects.
- Add what links in from outside Cargo's graph. Every binary includes Rust's standard library
  (MIT OR Apache-2.0), so add the notices that come with the toolchain that built it. Static musl
  archives also include musl libc (MIT), so add its copyright and permission notice from the
  zig toolchain that cargo-zigbuild links. GNU builds load `libc.so` dynamically, but zig
  statically links glibc's startup objects (`crt1.o`, `crti.o`, and others) and
  `libc_nonshared.a`. Those files carry an LGPL linking exception that grants unlimited
  permission to distribute linked programs, so they need no notice. Check that exception on
  each object zig links for the pinned version, and add a notice for any object it doesn't
  cover.
- Take each package's packaged license files: its `license-file` plus root `LICENSE*`,
  `COPYING*`, `NOTICE*`, and `COPYRIGHT*` files. Apache-2.0's NOTICE file must be carried.
  When a package ships none, use the standard text of each license in its SPDX expression,
  and name its authors and repository. A package with neither `license` nor `license-file`
  fails the build, naming the package.
- First try [cargo-about](https://github.com/EmbarkStudios/cargo-about) driven by a
  pipeline-owned config. It already handles target filtering, SPDX texts, and license-file
  discovery. Pin its install by hash, as `requirements.txt` pins wheels. Install
  it only if the pipeline's own config accepts every license without per-crate
  clarifications. Otherwise implement the rules above in `pipeline.py`, and record the
  choice in the PR.
- Archive the file in the archive's root directory beside the binaries, under one fixed name
  (e.g. `THIRD-PARTY-NOTICES.txt`). The binstall layout and crabx's binary lookup ignore
  extra files; check that `crabx`'s extraction still finds each binary.
- crabx's own `release.py` `extract` refuses any archive file except the crabx binary. That
  would break the nightly `pack` job and npm publishing. Accept exactly the named notices file
  beside the binary. Keep accepting binary-only archives, since older releases are
  binary-only. Copy the notices file into each platform npm package when the archive has one.
- Tests: local tests run against recorded `cargo metadata` output. Cover a
  target-gated dependency on one target and not another, a feature-gated dependency, a skipped
  build-dependency or proc-macro, the fallback text, and the missing-license failure.
  Dispatch `crabx-test.yml`, and check that each of the eight fixture archives holds a
  notices file listing the fixture's dependencies.
- Update `pipeline/README.md` to say what the file covers, and that it starts with the
  first pipeline release that holds it.

## Related

- [Skip targets a crate rules out](/quest/m1/pipeline-target-skip.md) - also changes what an
  archive and a release hold. Either one can land first.
- [Tag pipeline-v1.2.0](/quest/m1/pipeline-v1.2.md) - releases this.
