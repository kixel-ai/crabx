# [S] Ship pinned SPDX license texts in the pipeline

## Goal

Pipeline builds no longer fetch SPDX license texts over the network: `spdx()` in
`pipeline/pipeline.py` reads the pinned `spdx/license-list-data` texts shipped in the pipeline
checkout, so a `raw.githubusercontent.com` 503 cannot fail a build job, while producing
byte-identical `THIRD-PARTY-NOTICES.txt` output.

The same fetch makes `just ci` flaky: `test_notices_for_libc` (`pipeline/test_pipeline.py:282`)
calls `libc_notice()`, which downloads the LGPL text, and failed the merge queue with the same
`HTTP Error 503: Backend.max_conn reached` on 2026-12-26
([run 52020261686](https://github.com/kixel-ai/crabx/actions/runs/52020261686)). Once `spdx()`
reads the archive, that test runs offline too.

Non-goals: changing which notices are emitted, bumping the pinned SPDX version, and bumping or
tagging the `pipeline-v*` pin (separate release flow after this lands).

## Plan

Decided 2026-12-26 (triage of [kixel-ai/crabx#200](https://github.com/kixel-ai/crabx/issues/200)):

- ✅ Package the full pinned `text/` tree of
  `spdx/license-list-data@31ba1a50e5397e00a304dbadc76531740e89ee48` (v3.29.0; ~826 files, ~5.1 MB
  raw, including `deprecated_*.txt`) as one deterministic archive read with the Python stdlib on
  all OSes (`pipeline/spdx.zip`, `ZIP_DEFLATED`, sorted entries, fixed timestamps, normalized
  permissions, ~1.2 MiB), with a reproducible refresh recipe recorded next to the pin. Ship the
  full set because crabx builds arbitrary crates whose dependencies can declare any SPDX license
  or exception. The maintainer confirmed committing the archive: it is a vendored source asset
  reproducible from the pinned upstream commit, not build output, so `CONTRIBUTING.md` allows it.
  Rejected:
  - Loose `.txt` files in git (~826 files, ~5.1 MB raw; clutters the tree and diffs).
  - A curated subset of licenses (arbitrary crates can declare any SPDX ID, breaking builds or
    forcing a network fallback).
  - A PyPI package (`.github/workflows/crabx-build.yml` installs `pipeline/requirements.txt` only
    on Linux, while macOS and Windows jobs run `pipeline.py` with stdlib only).
  - HTTP retries (treats the symptom rather than removing the `raw.githubusercontent.com`
    dependency, and still fails on sustained outages).
  - A second `actions/checkout` of `spdx/license-list-data` in `crabx-build.yml` (still depends on
    network availability during every build job).

Implementation steps:

1. **Vendor the archive and refresh recipe**: build `pipeline/spdx.zip` from
   `spdx/license-list-data@31ba1a50e5397e00a304dbadc76531740e89ee48`'s `text/` directory (every
   `.txt` file, including `deprecated_*.txt`) using `ZIP_DEFLATED`, sorted entry names, fixed
   timestamps (e.g. `1980-01-01 00:00:00`), and normalized file permissions so rebuilding it
   produces identical bytes. Record the upstream source, pinned revision/version, license (per
   `CONTRIBUTING.md`'s Imported code rule), and reproducible refresh recipe next to the pin.
2. **Read locally in `pipeline/pipeline.py`**: replace the `SPDX_TEXT` network fetch
   (`pipeline/pipeline.py:48-49`, `645-657`) with reading from
   `Path(__file__).resolve().parent / "spdx.zip"` via stdlib `zipfile`. Preserve `@functools.cache`,
   identifier validation (`re.fullmatch(r"[A-Za-z0-9.+-]+", id)`), the `deprecated_<id>` fallback,
   Latin-1 fallback via `text()`, and the existing `ValueError` errors for invalid or unknown IDs.
   Both `notices()` (`pipeline/pipeline.py:623`) and `libc_notice()` (`pipeline/pipeline.py:718`)
   continue calling `spdx()` with byte-identical output.
3. **Cover in pin checks and verify crate packaging**: add `"pipeline/spdx.zip"` to
   `PIPELINE_FILES` in `release.py` (`release.py:34-36`) so `release.py crate`'s pin check detects
   changes to the archive (`test_release.py:116-128` iterates `PIPELINE_FILES`). Verify
   `Cargo.toml`'s `include` list (`Cargo.toml:12`) still excludes `pipeline/spdx.zip` from the
   published crate via `test_release.py`.
4. **Tests and independent verification**: in `pipeline/test_pipeline.py` (beside lines 237 and
   315-316), test `spdx()` for a standard license, an exception, a deprecated ID, an unknown ID
   (`ValueError`), invalid identifier rejection, and a guard that no network call
   (`urllib.request.urlopen`) occurs. Add an optional/networked verification check (e.g. a `just`
   recipe or optional test excluded from offline `just ci`) that fetches the pinned upstream tree,
   rebuilds the archive with the refresh recipe, and compares it against `pipeline/spdx.zip`.
5. **Workflow validation and follow-up release**: before landing the implementation PR, dispatch
   `crabx-test.yml` and `release-checks.yml` on its branch per `CONTRIBUTING.md`. Because this
   changes `pipeline/pipeline.py` and `PIPELINE_FILES`, consumers (and the next `crabx` crate
   release, which `release.py crate` gates on the pin) need a new `pipeline-v*` pin and tag
   following `pipeline/README.md`'s release flow as a separate follow-up after this lands; do not
   fold it into [Tag the pinned pipeline commit](/quest/m0/pipeline-tag.md), which is waiting on
   the already-pinned `pipeline-v1.4.0` tag.

## Closes

- [#200](https://github.com/kixel-ai/crabx/issues/200)

## Related

- [Tag the pinned pipeline commit](/quest/m0/pipeline-tag.md) - pushes the already-pinned `pipeline-v1.4.0` tag; cutting the next pipeline pin/tag for offline SPDX is a separate follow-up after this lands
