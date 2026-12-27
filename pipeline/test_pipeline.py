"""Exercise release discovery, tag validation, and recovery without write credentials."""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

spec = importlib.util.spec_from_file_location("pipeline", Path(__file__).with_name("pipeline.py"))
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
ITEM = {"name": "demo", "version": "1.2.3", "sha": "a" * 40, "path": "cli", "tag": "demo-v1.2.3"}
REPO = "https://github.com/example/demo"


def elf(machine=62, kinds=(1,), entry=56):
    """A 64-bit little-endian ELF header and program headers of the given types."""
    header = bytearray(64)
    header[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", header, 0x12, machine)
    struct.pack_into("<Q", header, 0x20, 64)
    struct.pack_into("<HH", header, 0x36, entry, len(kinds))
    return bytes(header) + b"".join(struct.pack("<I", kind) + bytes(52) for kind in kinds)


def crate(files):
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        for name, value in files.items():
            info = tarfile.TarInfo("demo-1.2.3/" + name)
            info.size = len(value)
            tar.addfile(info, io.BytesIO(value))
    archive.seek(0)
    return archive


class Pipeline(unittest.TestCase):
    PROVENANCE_ENV = {
        "GITHUB_REPOSITORY": "example/demo",
        "GITHUB_WORKFLOW_REF": "example/demo/.github/workflows/binaries.yml@refs/heads/main",
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REPOSITORY_ID": "1",
        "GITHUB_REPOSITORY_OWNER_ID": "2",
        "RUNNER_ENVIRONMENT": "github-hosted",
        "GITHUB_RUN_ID": "3",
        "GITHUB_RUN_ATTEMPT": "1",
        "PIPELINE_WORKFLOW": "kixel-ai/crabx/.github/workflows/crabx.yml@refs/tags/pipeline-v1.0.0",
        "PIPELINE_SHA": "b" * 40,
        "GITHUB_SHA": "c" * 40,
    }

    def test_provenance_uses_githubs_workflow_build_type(self):
        with patch.dict(os.environ, self.PROVENANCE_ENV):
            definition = p.provenance(ITEM)["buildDefinition"]
        self.assertEqual(definition["buildType"], "https://actions.github.io/buildtypes/workflow/v1")
        self.assertEqual(definition["externalParameters"], {
            "workflow": {"ref": "refs/heads/main", "repository": REPO, "path": ".github/workflows/binaries.yml"},
            "crate": "demo", "version": "1.2.3", "path": "cli",
        })
        self.assertEqual(definition["internalParameters"]["github"]["runner_environment"], "github-hosted")
        self.assertEqual(definition["resolvedDependencies"], [
            {"uri": "git+https://github.com/example/demo@refs/heads/main", "digest": {"gitCommit": "c" * 40}},
            {"uri": "git+https://github.com/example/demo", "digest": {"gitCommit": ITEM["sha"]}},
            {"uri": "https://github.com/kixel-ai/crabx/.github/workflows/crabx.yml", "digest": {"gitCommit": "b" * 40}},
        ])

    def test_tag_identity(self):
        with patch.object(p, "api", return_value=None):
            self.assertEqual(p.tag(ITEM), "demo-v1.2.3")
        for kind in ("commit", "tag"):
            def api(path, **kwargs):
                if path == "git/ref/tags/demo-v1.2.3":
                    return {"object": {"type": kind, "sha": ITEM["sha"]}}
                if path.startswith("git/tags/"):
                    return {"object": {"type": "commit", "sha": ITEM["sha"]}}
            with patch.object(p, "api", side_effect=api):
                self.assertEqual(p.tag(ITEM), ITEM["tag"])
        with patch.object(p, "api", return_value={"object": {"type": "commit", "sha": "b" * 40}}):
            with self.assertRaisesRegex(ValueError, "does not point"):
                p.tag(ITEM)
        # A bare version tag on another commit is another crate's, never this one's.
        for sha, expected in (("b" * 40, "demo-v1.2.3"), (ITEM["sha"], "v1.2.3")):
            def api(path, **kwargs):
                if path == "git/ref/tags/v1.2.3":
                    return {"object": {"type": "commit", "sha": sha}}
            with patch.object(p, "api", side_effect=api):
                self.assertEqual(p.tag(ITEM), expected)
        # A crate named like a version tag still needs its own tag to match.
        vtool = {**ITEM, "name": "vtool"}
        with patch.object(p, "api", side_effect=lambda path, **kwargs: {"object": {"type": "commit", "sha": "b" * 40}} if path == "git/ref/tags/vtool-v1.2.3" else None):
            with self.assertRaisesRegex(ValueError, "does not point"):
                p.tag(vtool)

    def test_registry_metadata(self):
        manifest = f'[package]\nname="demo"\nversion="1.2.3"\nrepository="{REPO}"\n[[bin]]\nname="demo"\n'.encode()
        for dirty, path in ((False, "cli"), (True, "cli"), (False, "../escape"), (False, "/escape")):
            archive = crate({"Cargo.toml": manifest, ".cargo_vcs_info.json": json.dumps({"git": {"sha1": ITEM["sha"], "dirty": dirty}, "path_in_vcs": path}).encode()})
            with patch.object(p.urllib.request, "urlopen", return_value=archive):
                if dirty or path != "cli":
                    with self.assertRaises(ValueError):
                        p.published("demo", "1.2.3", REPO)
                else:
                    item = p.published("demo", "1.2.3", REPO)
                    self.assertEqual(item["sha"], ITEM["sha"])
        with patch.object(p.urllib.request, "urlopen", return_value=crate({"Cargo.toml": manifest})):
            with self.assertRaisesRegex(ValueError, "without its git commit"):
                p.published("demo", "1.2.3", REPO)
        # Another repository's release is skipped before its source is checked.
        dirty = json.dumps({"git": {"sha1": ITEM["sha"], "dirty": True}}).encode()
        with patch.object(p.urllib.request, "urlopen", return_value=crate({"Cargo.toml": manifest, ".cargo_vcs_info.json": dirty})):
            self.assertIsNone(p.published("demo", "1.2.3", "https://github.com/example/other"))

    def test_null_repository(self):
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/demo", "CALLER_WORKFLOW": "example/demo/.github/workflows/binaries.yml@main"}), patch.object(p, "run", side_effect=["2026-01-01T00:00:00+00:00", "Cargo.toml"]), patch.object(Path, "read_text", return_value='[package]\nname="demo"'), patch.object(p, "request", return_value={"crate": {"repository": None}}):
            self.assertEqual(p.discover(), [])

    def test_discovery_queries_only_crates_io_publishable_manifests(self):
        manifests = {
            "default": "",
            "explicit": 'publish = ["internal", "crates-io"]',
            "inherited": "publish = { workspace = true }",
            "disabled": "publish = false",
            "empty": "publish = []",
            "other": 'publish = ["internal"]',
        }
        paths = [f"{name}/Cargo.toml" for name in manifests]

        def read_text(path):
            name = path.parent.name
            return f'[package]\nname = "{name}"\n{manifests[name]}\n'

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/demo", "CALLER_WORKFLOW": "example/demo/.github/workflows/binaries.yml@main"}), patch.object(p, "run", return_value="2026-01-01T00:00:00+00:00"), patch.object(p, "manifests", return_value=paths), patch.object(Path, "read_text", read_text), patch.object(p, "request", return_value=None) as request:
            self.assertEqual(p.discover(), [])
        self.assertEqual([call.args[0].rsplit("/", 1)[-1] for call in request.call_args_list], ["default", "explicit", "inherited"])

    def test_implicit_binary(self):
        for source, autobins, expected in (("src/main.rs", True, True), ("src/bin/tool.rs", True, True), ("src/bin/tool/main.rs", True, True), ("src/lib.rs", True, False), ("src/main.rs", False, False)):
            archive = crate({
                "Cargo.toml": f'[package]\nname="demo"\nversion="1.2.3"\nrepository="{REPO}"\nautobins={str(autobins).lower()}\n'.encode(),
                ".cargo_vcs_info.json": json.dumps({"git": {"sha1": ITEM["sha"]}}).encode(),
                source: b"fn main() {}",
            })
            with patch.object(p.urllib.request, "urlopen", return_value=archive):
                self.assertEqual(p.published("demo", "1.2.3", REPO) is not None, expected)

    def test_musl_build_must_be_static(self):
        metadata = {"target_directory": "target", "packages": [{"name": "demo", "version": "1.2.3", "targets": [{"name": "demo", "kind": ["bin"]}]}]}
        PT_LOAD, PT_INTERP = 1, 3
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                for target, binary, error in (
                    ("aarch64-unknown-linux-musl", elf(183, (PT_LOAD, PT_INTERP)), "links dynamically"),
                    ("x86_64-unknown-linux-musl", b"#!/bin/sh\n" + bytes(64), "not 64-bit"),
                    ("x86_64-unknown-linux-musl", elf(kinds=()), "malformed"),
                    ("x86_64-unknown-linux-musl", elf(entry=32), "malformed"),
                    ("x86_64-unknown-linux-musl", elf(kinds=(PT_LOAD, PT_INTERP))[:100], "truncated"),
                    ("x86_64-unknown-linux-gnu", elf(kinds=(PT_LOAD, PT_INTERP)), None),
                ):
                    release = Path("target", target, "release")
                    release.mkdir(parents=True, exist_ok=True)
                    (release / "demo").write_bytes(binary)
                    with patch.object(p, "run", return_value=json.dumps(metadata)), patch.object(p, "cargo", return_value=(0, [], "")), patch.object(p, "notices", return_value=""):
                        if error is None:
                            p.build(ITEM, target)
                            continue
                        with self.assertRaisesRegex(ValueError, error):
                            p.build(ITEM, target)
                    # No archive of a refused build reaches the publish job.
                    self.assertFalse(Path("archives", p.asset(ITEM, target)).exists())
            finally:
                os.chdir(cwd)

    def workspace(self, tmp, demo_license='license = "MIT OR Apache-2.0"'):
        """A crate whose dependencies cover each kind, all path dependencies, so Cargo resolves it offline."""
        crates = {
            "demo": (f'{demo_license}\n[features]\nextra = ["dep:feat"]\n[dependencies]\nplain = {{ path = "../plain" }}\nfeat = {{ path = "../feat", optional = true }}\nderive = {{ path = "../derive" }}\nbare = {{ path = "../bare" }}\nnoticed = {{ path = "../noticed" }}\nvendors = {{ path = "../vendors" }}\ncustom = {{ path = "../custom" }}\n'
                     '[target.\'cfg(windows)\'.dependencies]\nwinonly = { path = "../winonly" }\n[build-dependencies]\nbuilder = { path = "../builder" }\n[dev-dependencies]\ndevonly = { path = "../devonly" }\n',
                     {"LICENSE-MIT": "demo MIT\n", "NOTICE": "demo notice\n", "src/main.rs": "fn main() {}\n"}),
            "plain": ('license = "MIT"\n', {"LICENSE": "plain license\n", "LICENSE-THIRD-PARTY/vendored/MIT": "vendored MIT\n", "src/LICENSE": "not at the root\n"}),
            "feat": ('license = "Zlib"\nauthors = ["Fe <fe@example.com>"]\n', {"LICENSES/Zlib.txt": "zlib template\n"}),
            # Others' licenses don't stand in for its own.
            "vendors": ('license = "MIT"\n', {"LICENSE-THIRD-PARTY/vendor/Apache-2.0": "vendored apache\n"}),
            # Its own terms in a nested, lowercase directory, under an id SPDX has no text for.
            "custom": ('license = "LicenseRef-custom"\n', {"licenses/custom.txt": "custom terms\n"}),
            "winonly": ('license-file = "legal/LICENSE"\n', {"legal/LICENSE": "winonly terms\n", "LICENSE": "winonly root\n"}),
            # A notice is no license text, so the standard text joins it.
            "noticed": ('license = "MIT"\n', {"NOTICE.md": "noticed notice\n"}),
            "derive": ('license = "MIT"\n[lib]\nproc-macro = true\n[dependencies]\nmacro-only = { path = "../macro-only" }\n', {"LICENSE": "derive\n"}),
            "macro-only": ('license = "MIT"\n', {"LICENSE": "macro-only\n"}),
            "builder": ('license = "MIT"\n', {"LICENSE": "builder\n"}),
            "devonly": ('license = "MIT"\n', {"LICENSE": "devonly\n"}),
            # Cargo's old `/` separator, with no license file.
            "bare": ('license = "MIT/Apache-2.0 WITH LLVM-exception"\nauthors = ["Ann <ann@example.com>"]\nrepository = "https://example.com/bare"\n', {"README.md": "no license here\n"}),
        }
        for name, (fields, files) in crates.items():
            root = Path(tmp, name)
            (root / "src").mkdir(parents=True)
            workspace = "[workspace]\n" if name == "demo" else ""
            (root / "Cargo.toml").write_text(f'[package]\nname = "{name}"\nversion = "1.2.3"\nedition = "2021"\n{fields}{workspace}')
            if name != "demo":
                (root / "src/lib.rs").write_text("")
            for path, text in files.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
        subprocess.run(["cargo", "generate-lockfile", "--offline", "--quiet", "--manifest-path", str(Path(tmp, "demo/Cargo.toml"))], check=True)
        return str(Path(tmp, "demo/Cargo.toml"))

    def zig_lib(self, tmp, exception=("csu/init.c", "sysdeps/arm/start.S")):
        """A zig lib directory holding musl's COPYRIGHT and glibc startup sources, each granting glibc's linking exception unless listed."""
        lib = Path(tmp, "zig")
        (lib / "libc/musl").mkdir(parents=True)
        (lib / "libc/musl/COPYRIGHT").write_text("musl as a whole is licensed under the following standard MIT license\n")
        for source in ("sysdeps/x86_64/start-2.33.S", "sysdeps/aarch64/start-2.33.S", "sysdeps/arm/start.S", "sysdeps/pthread/pthread_atfork.c", "csu/init.c", "stdlib/atexit.c"):
            path = lib / "libc/glibc" / source
            path.parent.mkdir(parents=True, exist_ok=True)
            grant = "" if source in exception else "\n   In addition to the permissions in the GNU Lesser General Public\n   License, the Free Software Foundation gives you unlimited\n   permission to link the compiled version of this file with other\n   programs, and to distribute those programs without any restriction\n   coming from the use of this file."
            path.write_text(f"/* {source}\n   Copyright (C) 1995-2020 Free Software Foundation, Inc.{grant} */\n\nint code;\n")
        return lib

    def notices(self, manifest, target, lib):
        texts = {"MIT": "MIT standard", "Apache-2.0": "Apache standard", "LLVM-exception": "LLVM standard", "LGPL-2.1-or-later": "LGPL standard"}
        env = {key: value for key, value in os.environ.items() if key not in p.RUNNER_ENV}
        with patch.object(p, "zig", return_value=(lib, "0.17.1")), patch.object(p, "spdx", side_effect=texts.__getitem__):
            return p.notices({"name": "demo", "version": "1.2.3"}, target, manifest, env)

    def test_notices_cover_what_links_into_each_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest, lib = self.workspace(tmp), self.zig_lib(tmp)
            linux = self.notices(manifest, "x86_64-unknown-linux-gnu", lib)
            windows = self.notices(manifest, "x86_64-pc-windows-msvc", lib)
        packages = lambda text: re.findall(r"^=+\n(\S+)(?: \d+\.\d+\.\d+| standard library| C Library startup code)", text, re.M)
        # Every feature, the target's own dependencies, and never a build dependency, proc-macro, or what only a proc-macro uses.
        self.assertEqual(packages(linux), ["bare", "custom", "demo", "feat", "noticed", "plain", "vendors", "Rust", "GNU"])
        self.assertEqual(packages(windows), ["bare", "custom", "demo", "feat", "noticed", "plain", "vendors", "winonly", "Rust"])
        self.assertIn("demo 1.2.3\nLicense: MIT OR Apache-2.0\n\n-------- LICENSE-MIT\n\ndemo MIT\n\n-------- NOTICE\n\ndemo notice\n", linux)
        # A REUSE template counts as license text, and the authors still name its holders.
        self.assertIn("feat 1.2.3\nLicense: Zlib\nAuthors: Fe <fe@example.com>\n\n-------- LICENSES/Zlib.txt\n\nzlib template\n", linux)
        self.assertIn("custom 1.2.3\nLicense: LicenseRef-custom\n\n-------- licenses/custom.txt\n\ncustom terms\n\n=", linux)
        self.assertIn("vendors ships no license text, so each of its licenses' standard texts follows.\n\n-------- LICENSE-THIRD-PARTY/vendor/Apache-2.0\n\nvendored apache\n\n-------- MIT (standard text)\n", linux)
        self.assertIn("plain 1.2.3\nLicense: MIT\n\n-------- LICENSE\n\nplain license\n\n-------- LICENSE-THIRD-PARTY/vendored/MIT\n\nvendored MIT\n", linux)
        self.assertNotIn("not at the root", linux)
        self.assertIn("winonly 1.2.3\n\n-------- LICENSE\n\nwinonly root\n\n-------- legal/LICENSE\n\nwinonly terms\n", windows)
        self.assertIn("noticed ships no license text, so each of its licenses' standard texts follows.\n\n-------- NOTICE.md\n\nnoticed notice\n\n-------- MIT (standard text)\n\nMIT standard\n", linux)
        # A package without license files names its authors and carries each license's standard text.
        self.assertIn(
            "bare 1.2.3\nLicense: MIT/Apache-2.0 WITH LLVM-exception\nRepository: https://example.com/bare\nAuthors: Ann <ann@example.com>\n"
            "bare ships no license text, so each of its licenses' standard texts follows.\n\n-------- MIT (standard text)\n\nMIT standard\n\n"
            "-------- Apache-2.0 (standard text)\n\nApache standard\n\n-------- LLVM-exception (standard text)\n\nLLVM standard\n",
            linux,
        )
        # The toolchain's own notices for the standard library, as text.
        self.assertIn("\n\nCopyright notices for The Rust Standard Library\n", windows)
        self.assertNotIn("<h1>", windows)
        self.assertEqual(windows.count("Copyright notices for The Rust Standard Library"), 1)
        # Only glibc startup code without the linking exception needs a notice.
        # Another architecture's entry point never links.
        self.assertIn("The binaries may link csu/init.c from the GNU C Library", linux)
        self.assertEqual(linux.count("-------- "), 15)
        self.assertIn("-------- LGPL-2.1-or-later (standard text)\n\nLGPL standard\n", linux)

    def test_notices_for_libc(self):
        p.spdx.cache_clear()
        with tempfile.TemporaryDirectory() as tmp, patch.object(p.urllib.request, "urlopen", side_effect=AssertionError("unexpected network request")):
            # Musl links statically as a whole.
            self.assertIn("musl libc\nLicense: MIT\n\nmusl as a whole", p.libc_notice("aarch64-unknown-linux-musl", self.zig_lib(tmp), "0.17.1"))
            lib = self.zig_lib(tmp + "/all", exception=())
            self.assertEqual(p.libc_notice("x86_64-unknown-linux-gnu", lib, "0.17.1"), "")
            (lib / "libc/glibc/sysdeps/aarch64/start-2.33.S").write_text("/* LGPL only */\n")
            notice = p.libc_notice("aarch64-unknown-linux-gnu", lib, "0.17.1")
            self.assertIn("sysdeps/aarch64/start-2.33.S\n\n/* LGPL only */", notice)
            self.assertIn("GNU LESSER GENERAL PUBLIC LICENSE\n\nVersion 2.1, February 1999", notice)
            # A zig whose glibc sources moved could link code nothing checked.
            (lib / "libc/glibc/sysdeps/x86_64/start-2.33.S").unlink()
            with self.assertRaisesRegex(ValueError, "no glibc entry point for x86_64"):
                p.libc_notice("x86_64-unknown-linux-gnu", lib, "0.17.1")

    def test_notices_refuse_an_unlicensed_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = self.workspace(tmp, demo_license="")
            with self.assertRaisesRegex(ValueError, "demo 1.2.3 declares neither license nor license-file"):
                self.notices(manifest, "x86_64-pc-windows-msvc", self.zig_lib(tmp))
            Path(tmp, "demo/Cargo.toml").write_text(Path(tmp, "demo/Cargo.toml").read_text().replace("[features]", 'license-file = "GONE"\n[features]'))
            with self.assertRaisesRegex(ValueError, "license-file GONE is missing"):
                self.notices(manifest, "x86_64-pc-windows-msvc", self.zig_lib(tmp + "/z"))

    def test_a_crate_exporting_a_proc_macro_is_still_listed(self):
        package = lambda name, kind: {"id": name, "name": name, "version": "1.2.3", "targets": [{"kind": [kind]}, {"kind": ["bin"]}]}
        metadata = {
            "packages": [package("demo", "proc-macro"), package("dep", "lib"), package("derive", "proc-macro")],
            "workspace_members": ["demo"],
            "resolve": {"nodes": [{"id": "demo", "deps": [{"pkg": pkg, "dep_kinds": [{"kind": None}]} for pkg in ("dep", "derive")]}, {"id": "dep", "deps": []}, {"id": "derive", "deps": []}]},
        }
        self.assertEqual([package["name"] for package in p.linked(metadata, {"name": "demo", "version": "1.2.3"})], ["demo", "dep"])

    def test_html_text_skips_what_no_reader_sees(self):
        parser = p.HtmlText()
        parser.feed("<html><head><title>T</title><style>b { x: y }</style></head><body><h1>Notices</h1>\n\n\n\n<pre>a &amp; b\n  indented</pre><script>x()</script></body></html>")
        self.assertEqual(parser.text(), "Notices\n\na & b\n  indented")

    def test_license_ids(self):
        self.assertEqual(p.license_ids("(MIT OR Apache-2.0) AND Unicode-3.0"), ["MIT", "Apache-2.0", "Unicode-3.0"])
        self.assertEqual(p.license_ids("Apache-2.0 / MIT"), ["Apache-2.0", "MIT"])
        self.assertEqual(p.license_ids("GPL-2.0+ OR MIT OR MIT"), ["GPL-2.0+", "MIT"])

    def test_spdx_offline(self):
        p.spdx.cache_clear()
        with patch.object(p.urllib.request, "urlopen", side_effect=AssertionError("unexpected network request")):
            self.assertTrue(p.spdx("MIT").startswith("MIT License\n"))
            self.assertIn("LLVM Exceptions to the Apache 2.0 License", p.spdx("LLVM-exception"))
            self.assertIn("GNU GENERAL PUBLIC LICENSE\nVersion 2, June 1991", p.spdx("GPL-2.0+"))
            with self.assertRaisesRegex(ValueError, "SPDX has no standard text for LicenseRef-unknown"):
                p.spdx("LicenseRef-unknown")
            with self.assertRaisesRegex(ValueError, "not an SPDX license identifier"):
                p.spdx("../MIT")

    def test_zig_env(self):
        env = '.{\n    .zig_exe = "/z/zig",\n    .lib_dir = "/z/lib\\\\x",\n    .std_dir = "/z/lib/std",\n    .version = "0.17.1",\n}\n'
        with patch.object(p, "run", return_value=env) as run:
            self.assertEqual(p.zig({}), (Path("/z/lib\\x"), "0.17.1"))
        self.assertEqual(run.call_args.args, ("python3", "-m", "ziglang", "env"))
        with patch.object(p, "run", return_value="{}"), self.assertRaisesRegex(ValueError, "lib_dir"):
            p.zig({})

    def test_template_name(self):
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/demo", "CALLER_WORKFLOW": "example/demo/.github/workflows/binaries.yml@main"}), patch.object(p, "run", side_effect=["2026-01-01T00:00:00+00:00", "Cargo.toml"]), patch.object(Path, "read_text", return_value='[package]\nname="{{project-name}}"'), patch.object(p, "request") as request:
            self.assertEqual(p.discover(), [])
        request.assert_not_called()

    def test_archive_layout(self):
        metadata = {"target_directory": "target", "packages": [{"name": "demo", "version": "1.2.3", "targets": [{"name": "demo", "kind": ["bin"]}, {"name": "tool", "kind": ["bin"]}, {"name": "demo", "kind": ["lib"]}]}]}
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                for target in ("x86_64-unknown-linux-gnu", "x86_64-unknown-linux-musl", "x86_64-pc-windows-msvc"):
                    exe = ".exe" if "windows" in target else ""
                    release = Path("target", target, "release")
                    release.mkdir(parents=True, exist_ok=True)
                    for binary in ("demo", "tool"):
                        (release / (binary + exe)).write_bytes(elf() + binary.encode())
                    with patch.object(p, "run", return_value=json.dumps(metadata)), patch.object(p, "cargo", return_value=(0, [], "")) as cargo, patch.object(p, "notices", return_value="notices for " + target) as notices:
                        self.assertFalse(p.build(ITEM, target))
                    self.assertEqual(notices.call_args.args[:2], (ITEM, target))
                    # glibc's floor is a zigbuild target suffix; musl links its own libc statically.
                    args = cargo.call_args.args[0]
                    self.assertEqual(args[-1], target + (".2.28" if target.endswith("-gnu") else ""))
                    self.assertEqual(args[args.index("--package") + 1], "demo@1.2.3")
                    # Every failing target is reported, and each diagnostic can be told apart.
                    self.assertLessEqual({"--keep-going", "--color=never", "--message-format=json-diagnostic-rendered-ansi"}, set(args))
                    root = f"demo-{target}-v1.2.3"
                    with tarfile.open(Path("archives", root + ".tgz")) as archive:
                        self.assertEqual(sorted(archive.getnames()), sorted([f"{root}/demo{exe}", f"{root}/tool{exe}", f"{root}/THIRD-PARTY-NOTICES.txt"]))
                        self.assertEqual(archive.extractfile(f"{root}/tool{exe}").read(), elf() + b"tool")
                        self.assertEqual(archive.extractfile(f"{root}/THIRD-PARTY-NOTICES.txt").read(), b"notices for " + target.encode())
                # A crate missing any archive is not attested.
                p.built({**ITEM, "targets": ["x86_64-unknown-linux-gnu", "x86_64-unknown-linux-musl"]}, {})
                with self.assertRaisesRegex(ValueError, "missing archive"):
                    p.built(ITEM, {})
                # A target whose build recorded a skip needs no archive.
                p.built(ITEM, {t: ["m"] for t, _ in p.TARGETS if not Path("archives", p.asset(ITEM, t)).exists()})
            finally:
                os.chdir(cwd)

    def test_release_kind(self):
        for version, prerelease in (("1.0.0+build-5", False), ("1.0.0-rc.1+build-5", True)):
            item = {**ITEM, "version": version}
            with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/demo"}), patch.object(p, "tag", return_value=ITEM["tag"]), patch.object(p, "api", side_effect=[None, {"id": 7}, {"id": 7, "body": None}]) as api, patch.object(p, "run", return_value="[[]]"), patch.object(Path, "is_file", return_value=True):
                p.publish(item)
            self.assertEqual(api.call_args_list[1].kwargs["data"]["prerelease"], prerelease)

    def test_partial_release_recovery(self):
        first = p.asset(ITEM, p.TARGETS[0][0])
        existing = [[{"name": first}, {"name": "unrelated.txt"}]]
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/demo"}), patch.object(p, "tag", return_value=ITEM["tag"]), patch.object(p, "api", return_value={"id": 7}), patch.object(p, "run", return_value=json.dumps(existing)) as run, patch.object(Path, "is_file", return_value=True):
            p.publish(ITEM)
        uploads = [call.args for call in run.call_args_list if call.args[:3] == ("gh", "release", "upload")]
        self.assertEqual(len(uploads), len(p.TARGETS) - 1)
        self.assertNotIn("archives/" + first, [args[4] for args in uploads])

    def discovered(self):
        """Run the real discover() and published() against a crate whose first target is already released."""
        manifest = f'[package]\nname="demo"\nversion="1.2.3"\nrepository="{REPO}"\n[[bin]]\nname="demo"\n'.encode()
        archive = crate({"Cargo.toml": manifest, ".cargo_vcs_info.json": json.dumps({"git": {"sha1": ITEM["sha"]}, "path_in_vcs": ITEM["path"]}).encode()})
        def run(*args):
            if args[:2] == ("git", "log"):
                return "2026-01-01T00:00:00+00:00"
            if args[:2] == ("git", "ls-files"):
                return "Cargo.toml"
            return p.asset(ITEM, p.TARGETS[0][0])
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/demo", "CALLER_WORKFLOW": "example/demo/.github/workflows/binaries.yml@main"}), patch.object(p, "run", side_effect=run), patch.object(Path, "read_text", return_value='[package]\nname="demo"'), patch.object(p, "request", return_value={"crate": {"repository": REPO}, "versions": [{"num": "1.2.3", "created_at": "2026-02-01T00:00:00Z", "yanked": False}, {"num": "0.1.0", "created_at": "2025-01-01T00:00:00Z", "yanked": False}]}), patch.object(p.urllib.request, "urlopen", return_value=archive), patch.object(p, "published", wraps=p.published) as published, patch.object(p, "tag", return_value=ITEM["tag"]), patch.object(p, "api", return_value={"id": 7}):
            items = p.discover()
        self.assertEqual(published.call_count, 1)
        return items

    def test_discovery_missing_targets(self):
        items = self.discovered()
        self.assertEqual(items, [{**ITEM, "targets": [t for t, _ in p.TARGETS[1:]]}])

    def test_build_refuses_a_checkout_that_is_not_the_published_crate(self):
        for packages, error in (
            ([], "does not match"),
            ([{"name": "demo", "version": "9.9.9", "targets": []}], "does not match"),
            ([{"name": "demo", "version": "1.2.3", "targets": [{"name": "demo", "kind": ["lib"]}]}], "no binaries"),
        ):
            metadata = json.dumps({"target_directory": "target", "packages": packages})
            with patch.object(p, "run", return_value=metadata) as run, self.assertRaisesRegex(ValueError, error):
                p.build(ITEM, "x86_64-unknown-linux-gnu")
            # Nothing of the crate's is compiled.
            self.assertEqual(run.call_count, 1)

    def test_publish_refuses_a_moved_tag_or_a_missing_asset(self):
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/demo"}), patch.object(Path, "is_file", return_value=True), patch.object(p, "tag", return_value="v1.2.3"), patch.object(p, "api") as api:
            with self.assertRaisesRegex(ValueError, "tag changed"):
                p.publish(ITEM)
        api.assert_not_called()
        # An asset deleted after the archive check is never replaced by an upload of nothing.
        first = [[{"name": p.asset(ITEM, p.TARGETS[0][0])}]]
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/demo"}), patch.object(Path, "is_file", return_value=False), patch.object(p, "tag", return_value=ITEM["tag"]), patch.object(p, "api", return_value={"id": 7}), patch.object(p, "run", return_value=json.dumps(first)) as run:
            with self.assertRaisesRegex(ValueError, "missing asset"):
                p.publish(ITEM)
        self.assertFalse([call for call in run.call_args_list if call.args[:3] == ("gh", "release", "upload")])

    def outputs(self, mode, items=()):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            env = {"GITHUB_OUTPUT": str(out), "GITHUB_SHA": "c" * 40}
            with patch.dict(os.environ, env), patch.object(p.sys, "argv", ["pipeline.py", mode]), patch.object(p, "discover", return_value=list(items)), patch.object(p, "unpublished", return_value=list(items)):
                p.main()
            return {key: json.loads(value) for key, value in (line.split("=", 1) for line in out.read_text().splitlines())}

    def test_outputs_carry_every_field_the_workflows_read(self):
        def reads(workflow):
            return set(re.findall(r"\bmatrix\.([a-z_]+)", (Path(__file__).parents[1] / ".github/workflows" / workflow).read_text()))
        for mode, items, count in (("fixture", (), len(p.TARGETS) + 3), ("dry-run", self.unpublished(), len(p.TARGETS)), ("discover", self.discovered(), len(p.TARGETS) - 1)):
            found = self.outputs(mode, items)
            self.assertIs(found["any"], True)
            builds = found["builds"]["include"]
            self.assertEqual(len(builds), count)
            for build in builds:
                self.assertLessEqual(reads("crabx-build.yml"), build.keys(), mode)
                self.assertEqual(build["os"], dict(p.TARGETS)[build["target"]])
        # The fixture publishes nothing, so only discovered releases carry a tag.
        for release in found["releases"]["include"]:
            self.assertLessEqual(reads("crabx.yml"), release.keys())
        self.assertEqual(self.outputs("discover"), {"builds": {"include": []}, "releases": {"include": []}, "any": False})

    def unpublished(self, members=None, outside=None):
        """Run the real unpublished() with Cargo on a git workspace whose tracked members, and tracked crates it doesn't list, are given as manifests."""
        members = members or {
            "cli-é": '[package]\nname="demo"\nversion.workspace=true\nrepository.workspace=true\n[[bin]]\nname="demo"\npath="main.rs"\n',
            "lib": '[package]\nname="demo-lib"\nversion="0.1.0"\nrepository.workspace=true\n[lib]\npath="lib.rs"\n',
            "private": '[package]\nname="demo-private"\nversion="0.1.0"\npublish=false\nrepository.workspace=true\n[[bin]]\nname="private"\npath="main.rs"\n',
            "fork": '[package]\nname="demo-fork"\nversion="0.1.0"\nrepository="https://github.com/other/demo"\n[[bin]]\nname="fork"\npath="main.rs"\n',
            "internal": '[package]\nname="demo-internal"\nversion="0.1.0"\npublish=["internal"]\nrepository.workspace=true\n[[bin]]\nname="internal"\npath="main.rs"\n',
        }
        outside = outside if outside is not None else {
            "tests/fixture": f'[package]\nname="demo-fixture"\nversion="0.1.0"\nrepository="{REPO}"\n[[bin]]\nname="fixture"\npath="main.rs"\n',
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = ", ".join(f'"{m}"' for m in [*members, "untracked"])
            (root / "Cargo.toml").write_text(f'[workspace]\nmembers=[{workspace}]\n[workspace.package]\nversion="{ITEM["version"]}"\nrepository="{REPO}"\n')
            untracked = '[package]\nname="demo-untracked"\nversion="0.1.0"\nrepository.workspace=true\n[[bin]]\nname="untracked"\npath="main.rs"\n'
            for member, manifest in {**members, **outside, "untracked": untracked}.items():
                (root / member).mkdir(parents=True)
                (root / member / "Cargo.toml").write_text(manifest)
                for source in ("main.rs", "lib.rs"):
                    (root / member / source).write_text("")
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "add", "Cargo.toml", *(f"{m}/Cargo.toml" for m in [*members, *outside])], check=True)
            cwd = os.getcwd()
            os.chdir(root)
            try:
                with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/demo", "GITHUB_SHA": ITEM["sha"]}):
                    return p.unpublished()
            finally:
                os.chdir(cwd)

    def test_dry_run_plans_this_commits_tracked_binary_crates(self):
        # Only the tracked, publishable binary crate naming this repository, at its inherited version,
        # skipping a crate restricted to another registry and a fixture the workspace doesn't list.
        # A non-ASCII path, which Git quotes unless asked not to, plans as written.
        self.assertEqual(self.unpublished(), [{**{k: v for k, v in ITEM.items() if k != "tag"}, "path": "cli-é"}])
        # Any other Cargo failure could drop a crate from the gate, so it fails the plan.
        with self.assertRaises(subprocess.CalledProcessError):
            self.unpublished(outside={"bad": '[package]\nname="demo-bad"\nversion="0.1.0"\nedition="1999"\n[workspace]\n'})
        # A gate with nothing to build would pass vacuously, so it fails instead.
        with self.assertRaisesRegex(ValueError, "nothing to build"):
            self.unpublished({"lib": '[package]\nname="demo-lib"\nversion="0.1.0"\n[lib]\npath="lib.rs"\n'})

    def test_build_runs_cargo_without_runner_apis(self):
        metadata = json.dumps({"target_directory": "target", "packages": [{"name": "demo", "version": "1.2.3", "targets": [{"name": "demo", "kind": ["bin"]}]}]})
        runner = {name: "secret" for name in p.RUNNER_ENV}
        with patch.dict(os.environ, {**runner, "PATH": "/bin"}), patch.object(p, "run", return_value=metadata) as run, patch.object(p, "cargo", side_effect=RuntimeError("stop")) as cargo, self.assertRaisesRegex(RuntimeError, "stop"):
            p.build(ITEM, "x86_64-unknown-linux-gnu")
        # cargo-auditable wraps cargo-zigbuild, which inherits its rustc wrapper.
        self.assertEqual(cargo.call_args.args[0][:3], ["cargo", "auditable", "zigbuild"])
        for env in [call.kwargs["env"] for call in run.call_args_list] + [cargo.call_args.args[2]]:
            self.assertFalse(p.RUNNER_ENV & env.keys())
            self.assertEqual(env["PATH"], "/bin")

    def test_cargo_auditable_installs_only_its_pinned_digest(self):
        binary = b"\x7fELF auditable"
        tar = io.BytesIO()
        with tarfile.open(fileobj=tar, mode="w:xz") as archive:
            info = tarfile.TarInfo("cargo-auditable-x86_64-unknown-linux-musl/cargo-auditable")
            info.size = len(binary)
            archive.addfile(info, io.BytesIO(binary))
        zipped = io.BytesIO()
        with zipfile.ZipFile(zipped, "w") as archive:
            archive.writestr("cargo-auditable.exe", binary)
        for runner, data, filename in ((("Linux", "X64"), tar.getvalue(), "cargo-auditable"), (("Windows", "X64"), zipped.getvalue(), "cargo-auditable.exe")):
            name = p.AUDITABLE[runner][0]
            with self.subTest(runner), tempfile.TemporaryDirectory() as tmp, patch.object(p.urllib.request, "urlopen", return_value=io.BytesIO(data)) as urlopen:
                with patch.dict(p.AUDITABLE, {runner: (name, hashlib.sha256(data).hexdigest())}):
                    p.install_auditable(*runner, Path(tmp, "bin"))
                self.assertEqual(urlopen.call_args.args[0], f"https://github.com/rust-secure-code/cargo-auditable/releases/download/v{p.AUDITABLE_VERSION}/cargo-auditable-{name}")
                self.assertEqual(Path(tmp, "bin", filename).read_bytes(), binary)
                # The real pin doesn't match this stand-in, so nothing more is written.
                shutil.rmtree(Path(tmp, "bin"))
                urlopen.return_value = io.BytesIO(data)
                with self.assertRaisesRegex(ValueError, "pinned SHA-256"):
                    p.install_auditable(*runner, Path(tmp, "bin"))
                self.assertFalse(Path(tmp, "bin").exists())
        with self.assertRaisesRegex(ValueError, "no pinned cargo-auditable"):
            p.install_auditable("Linux", "X86", Path("unused"))

    def test_uploads_and_downloads_cover_every_target(self):
        root = Path(__file__).parents[1]
        build = (root / ".github/workflows/crabx-build.yml").read_text()
        # The upload's name and path, and the job name the publish job finds, follow artifact() and asset().
        self.assertIn("name: ${{ inputs.upload && inputs.prefix || 'check' }}-${{ matrix.name }}@${{ matrix.version }}@${{ matrix.target }}\n    strategy", build)
        self.assertIn("name: ${{ inputs.prefix }}-${{ matrix.name }}@${{ matrix.version }}@${{ matrix.target }}\n", build)
        # The pipeline's own build keeps the default prefix, which artifact() names.
        self.assertRegex(build, r"\n      prefix:\n(        .*\n)*        default: crabx\n")
        self.assertNotIn("prefix:", (root / ".github/workflows/crabx.yml").read_text())
        self.assertIn("path: |\n            archives/${{ matrix.name }}-${{ matrix.target }}-v${{ matrix.version }}.tgz\n            archives/${{ matrix.name }}-${{ matrix.target }}-v${{ matrix.version }}.skip.json\n", build)
        # The dry run tells a skipped build from a built one by this step's conclusion.
        self.assertIn(f"- name: {p.SKIPPED_STEP}\n        if: steps.build.outputs.skipped == 'true'", build)
        action = (root / ".github/actions/crabx-archives/action.yml").read_text()
        # One download of every artifact the inventory picked, where main() has collect() read them.
        self.assertIn("artifact-ids: ${{ steps.inventory.outputs.ids }}\n        path: ${{ runner.temp }}/crabx/downloads\n        skip-decompress: true\n", action)

    def run_api(self, artifacts, jobs):
        """Answer inventory()'s paginated artifact and job listings."""
        def run(*args, **kwargs):
            path = args[-1]
            if "/artifacts?" in path:
                return json.dumps([{"artifacts": artifacts[:1]}, {"artifacts": artifacts[1:]}])
            if "/jobs?" in path:
                return json.dumps([{"jobs": jobs}])
            raise AssertionError(path)
        return patch.object(p, "run", side_effect=run)

    def inventory(self, item, artifacts, jobs):
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/demo", "GITHUB_RUN_ID": "9"}), self.run_api(artifacts, jobs):
            return p.inventory(item)

    @staticmethod
    def uploaded(item, target, id, digest="sha256:" + "0" * 64, expired=False):
        return {"id": id, "name": p.artifact(item, target), "digest": digest, "expired": expired}

    @staticmethod
    def job(item, target, conclusion="success", attempt=1, caller="build"):
        return {"name": f"{caller} / {p.artifact(item, target)}", "run_attempt": attempt, "status": "completed", "conclusion": conclusion}

    def test_inventory(self):
        all_targets = [t for t, _ in p.TARGETS]
        artifacts = [self.uploaded(ITEM, t, n) for n, t in enumerate(all_targets)]
        jobs = [self.job(ITEM, t) for t in all_targets]
        found = self.inventory(ITEM, artifacts, jobs)
        self.assertEqual({t: e["id"] for t, e in found.items()}, dict(zip(all_targets, range(len(all_targets)))))
        # A backfill of one missing target needs only that target's artifact and job.
        last = {**ITEM, "targets": all_targets[-1:]}
        self.assertEqual(list(self.inventory(last, artifacts[-1:], jobs[-1:])), all_targets[-1:])
        # Another crate's failed build or duplicate artifact holds back only that crate.
        other = {**ITEM, "name": "other"}
        self.assertEqual(len(self.inventory(ITEM, artifacts + [self.uploaded(other, all_targets[0], 50)] * 2, jobs + [self.job(other, all_targets[0], "failure")])), len(all_targets))
        # "Re-run failed jobs" keeps the prior attempt's successful builds and their artifacts.
        rerun = jobs[1:] + [self.job(ITEM, all_targets[0], "failure"), self.job(ITEM, all_targets[0], attempt=2)]
        self.assertEqual(len(self.inventory(ITEM, artifacts, rerun)), len(all_targets))
        # release.yml's pre-publish check of the same targets uploads nothing and is named apart.
        checks = [{**self.job(ITEM, t, "failure", caller="check"), "name": "check / check-" + p.artifact(ITEM, t).removeprefix("crabx-")} for t in all_targets]
        self.assertEqual(len(self.inventory(ITEM, artifacts, jobs + checks)), len(all_targets))
        # An expired artifact is neither a duplicate nor an archive.
        self.assertEqual(len(self.inventory(ITEM, artifacts + [self.uploaded(ITEM, all_targets[0], 60, expired=True)], jobs)), len(all_targets))
        for case, artifacts_, jobs_, error in (
            ("missing artifact", artifacts[1:], jobs, "found 0"),
            ("only an expired artifact", [{**artifacts[0], "expired": True}] + artifacts[1:], jobs, "found 0"),
            ("duplicate artifact", artifacts + [self.uploaded(ITEM, all_targets[0], 70)], jobs, "found 2"),
            ("failed build", artifacts, jobs[1:] + [self.job(ITEM, all_targets[0], "failure")], "did not succeed"),
            ("missing build job", artifacts, jobs[1:], "did not succeed"),
            ("unfinished build job", artifacts, jobs[1:] + [{**jobs[0], "status": "in_progress", "conclusion": None}], "did not succeed"),
            ("ambiguous build job", artifacts, jobs + [self.job(ITEM, all_targets[0], caller="other")], "did not succeed"),
            ("job name suffix only", artifacts, jobs[1:] + [{**jobs[0], "name": "build / x" + p.artifact(ITEM, all_targets[0])}], "did not succeed"),
            # Re-running a build that already uploaded fails its upload, so its latest attempt fails.
            ("re-run uploaded build", artifacts, jobs + [self.job(ITEM, all_targets[0], "failure", attempt=2)], "did not succeed"),
            ("missing digest", [{**artifacts[0], "digest": None}] + artifacts[1:], jobs, "no SHA-256"),
        ):
            with self.subTest(case), self.assertRaisesRegex(ValueError, error):
                self.inventory(ITEM, artifacts_, jobs_)

    def zipped(self, path, members):
        """Write an artifact ZIP holding (name, data, unix mode) members, and return its inventory entry."""
        with zipfile.ZipFile(path, "w") as archive:
            for name, data, mode in members:
                info = zipfile.ZipInfo(name)
                info.external_attr = mode << 16
                archive.writestr(info, data)
        return {"id": 1, "digest": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()}

    def collect(self, item, layout):
        """Run collect() over downloads laid out as download-artifact leaves them, each target's a list of ZIP members or None for no download."""
        with tempfile.TemporaryDirectory() as tmp:
            downloads = Path(tmp, "downloads")
            found = {}
            for target, members in layout.items():
                directory = downloads if len(layout) == 1 else downloads / p.artifact(item, target)
                directory.mkdir(parents=True, exist_ok=True)
                found[target] = self.zipped(directory / "artifact.zip", members) if members is not None else {"id": 1, "digest": "sha256:" + "0" * 64}
            out = Path(tmp, "archives")
            self.skips = p.collect(item, found, downloads, out)
            return {path.name: path.read_bytes() for path in out.iterdir()}

    def test_collect(self):
        target = p.TARGETS[0][0]
        item = {**ITEM, "targets": [target]}
        name = p.asset(item, target)
        regular = stat.S_IFREG | 0o644
        self.assertEqual(self.collect(item, {target: [(name, b"tgz", regular)]}), {name: b"tgz"})
        # A ZIP may record permissions without a file type.
        self.assertEqual(self.collect(item, {target: [(name, b"tgz", 0o644)]}), {name: b"tgz"})
        everything = {t: [(p.asset(ITEM, t), t.encode(), regular)] for t, _ in p.TARGETS}
        self.assertEqual(self.collect(ITEM, everything), {p.asset(ITEM, t): t.encode() for t, _ in p.TARGETS})
        for case, members, error in (
            ("missing archive", None, "one downloaded artifact"),
            ("extra archive", [(name, b"tgz", regular), ("other.tgz", b"x", regular)], "only"),
            ("wrong filename", [(p.asset(item, p.TARGETS[1][0]), b"tgz", regular)], "only"),
            ("traversal", [("../" + name, b"tgz", regular)], "only"),
            ("symlink", [(name, b"/etc/passwd", stat.S_IFLNK | 0o777)], "regular file"),
            ("directory", [(name + "/", b"", stat.S_IFDIR | 0o755)], "only"),
        ):
            with self.subTest(case), self.assertRaisesRegex(ValueError, error):
                self.collect(item, {target: members})
        # Nothing is unpacked from a ZIP whose digest is not the artifact's.
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "downloads").mkdir()
            entry = self.zipped(Path(tmp, "downloads", "artifact.zip"), [(name, b"tgz", regular)])
            with self.assertRaisesRegex(ValueError, "digest"):
                p.collect(item, {target: {**entry, "digest": "sha256:" + "0" * 64}}, Path(tmp, "downloads"), Path(tmp, "archives"))
            self.assertEqual(list(Path(tmp, "archives").iterdir()), [])
            # A staging directory left from before is never added to.
            with self.assertRaises(FileExistsError):
                p.collect(item, {target: entry}, Path(tmp, "downloads"), Path(tmp, "archives"))
        # A second downloaded file beside the artifact is refused.
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "downloads").mkdir()
            entry = self.zipped(Path(tmp, "downloads", "artifact.zip"), [(name, b"tgz", regular)])
            Path(tmp, "downloads", "extra").write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "one downloaded artifact"):
                p.collect(item, {target: entry}, Path(tmp, "downloads"), Path(tmp, "archives"))

    PACKAGE = ("app", "path+file:///work/ws/member#app@0.1.0", "/work/ws", "/work/ws/member")
    STREAMS = json.loads(Path(__file__).with_name("test_streams.json").read_text())["cases"]

    def classify(self, case, stdout=None, stderr=None):
        recorded = self.STREAMS[case]
        return p.skipped(recorded["stdout"] if stdout is None else stdout, recorded["stderr"] if stderr is None else stderr, *self.PACKAGE)

    def test_a_crates_own_compile_error_skips_its_target(self):
        for case, messages in (
            ("direct", ["app does not support unix"]),
            # rustc expands the argument first.
            ("concat", ["app does not support windows"]),
            # A call inside the crate's own macro_rules!, whichever form the call takes, over several lines.
            ("own_macro", ["own macro says no"]),
            ("braces", ["brace form"]),
            ("multiline", ["multi line"]),
        ):
            with self.subTest(case):
                self.assertEqual(self.classify(case), messages)

    def test_any_other_failure_still_fails_the_build(self):
        for case in (
            # Another package's own or macro-borne compile_error! is a dependency failing.
            "dep_err", "dep_macro",
            # Malformed calls report as ordinary errors, however rustc words them.
            "empty", "two_args", "int_arg", "ident_arg", "own_macro_int", "bad_concat", "env_arg", "unknown_macro",
            # The crate's compile_error! beside another error, in the same or another target.
            "plus_type_error", "two_bins",
            "build_script", "linker",
        ):
            with self.subTest(case):
                self.assertIsNone(self.classify(case))

    def test_a_stream_the_classifier_cannot_read_fails_the_build(self):
        stdout = self.STREAMS["direct"]["stdout"]
        message, finished = stdout
        other = json.loads(message)
        other["package_id"] = "path+file:///work/dep#0.1.0"
        for case, lines, stderr in (
            ("truncated", [message], None),
            ("empty", [], None),
            ("successful", [message, finished.replace("false", "true")], None),
            ("two finishes", [message, finished, finished], None),
            ("not json", [message, "warning: build failed", finished], None),
            ("not an object", [message, "[]", finished], None),
            ("no package", [message.replace('"package_id"', '"id"'), finished], None),
            # Another package's error, or any error only Cargo reports.
            ("dependency error", [message, json.dumps(other), finished], None),
            ("build script failed", stdout, "error: failed to run custom build command for `dep v0.1.0`\n"),
            ("build script", [message.replace('"kind":["bin"]', '"kind":["custom-build"]'), finished], None),
            ("killed after the error", stdout, "error: could not compile `app` (bin \"app\") due to 1 previous error\n\nCaused by:\n  process didn't exit successfully (signal: 9)\n"),
            ("crashed rustc", stdout, "error: could not compile `app` (bin \"app\")\n\nCaused by:\n  process didn't exit successfully (signal: 11)\n"),
            ("another package", stdout, "error: could not compile `dep` (lib) due to 1 previous error\n"),
            ("resolver", stdout, "error: failed to select a version for `dep`\n"),
        ):
            with self.subTest(case):
                self.assertIsNone(self.classify("direct", lines, stderr))
        # A build script's warning may mention a cause without being one.
        self.assertEqual(self.classify("direct", stderr=self.STREAMS["direct"]["stderr"] + "warning: dep@0.1.0: Optional probe failed. Caused by: tool missing\n"), ["app does not support unix"])
        # Cargo's own accompanying lines, and rustc's summary of the crate, are not failures.
        summary = json.loads(message)
        summary["message"].update(message="aborting due to 1 previous error", spans=[])
        self.assertEqual(self.classify("direct", [message, json.dumps(summary), finished], "error: could not compile `app` (bin \"app\") due to 1 previous error; 2 warnings emitted\nwarning: build failed, waiting for other jobs to finish...\n"), ["app does not support unix"])

    # Builds run rustc through cargo-auditable's wrapper, so the classifier must agree with what it reports.
    @unittest.skipUnless(shutil.which("cargo-auditable"), "needs cargo-auditable")
    def test_the_classifier_agrees_with_the_compiler_in_use(self):
        gate = "#[cfg(not(any()))]\n"
        for case, source, expected in (
            ("direct", gate + 'compile_error!("no");', ["no"]),
            ("concat", gate + 'compile_error!(concat!("n", "o"));', ["no"]),
            ("macro_rules", 'macro_rules! m { ($m:literal) => { compile_error!($m); }; }\n' + gate + 'm!("no");', ["no"]),
            ("empty", gate + "compile_error!();", None),
            ("two arguments", gate + 'compile_error!("a", "b");', None),
            ("not a string", gate + "compile_error!(5);", None),
            ("unknown macro", gate + "compile_error!(nope!());", None),
            ("type error too", gate + 'compile_error!("no");\nfn f() -> u8 { "" }', None),
            # rustc goes on past the call, so the rest of the crate must compile on the ruled-out target.
            ("ungated platform code", gate + 'compile_error!("no");\nuse std::os::windows::ffi::OsStrExt;', None),
            ("gated platform code", gate + 'compile_error!("no");\n#[cfg(any())]\nmod platform { pub fn run() { let _: u8 = ""; } }\nfn f() {\n    #[cfg(any())]\n    platform::run();\n}', ["no"]),
            ("dependency macro", gate + "dep::no!();", None),
            # A path dependency inside the crate's own directory is still another package.
            ("nested dependency macro", gate + "dep::no!();", None),
        ):
            with self.subTest(case), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp, "ws").resolve()
                (root / "member/src").mkdir(parents=True)
                nested = case == "nested dependency macro"
                dep = root / "member/vendor/dep" if nested else root.parent / "dep"
                (dep / "src").mkdir(parents=True)
                (root / "Cargo.toml").write_text('[workspace]\nresolver = "2"\nmembers = ["member"]\n')
                (root / "member/Cargo.toml").write_text(f'[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n[dependencies]\ndep = {{ path = "{"vendor/dep" if nested else "../../dep"}" }}\n')
                (root / "member/src/main.rs").write_text(source + "\nfn main() {}\n")
                (dep / "Cargo.toml").write_text('[package]\nname = "dep"\nversion = "0.1.0"\nedition = "2021"\n' + ("" if nested else '[workspace]\nresolver = "2"\n'))
                (dep / "src/lib.rs").write_text('#[macro_export]\nmacro_rules! no { () => { compile_error!("no"); }; }\n')
                command = ["cargo", "auditable", "build", "--keep-going", "--color=never", "--message-format=json-diagnostic-rendered-ansi", "--target-dir", str(Path(tmp, "target"))]
                with contextlib.redirect_stderr(io.StringIO()):
                    code, stdout, stderr = p.cargo(command, str(root / "member"), os.environ)
                metadata = json.loads(subprocess.check_output(["cargo", "metadata", "--no-deps", "--format-version=1"], cwd=root / "member", text=True))
                package = metadata["packages"][0]
                self.assertNotEqual(code, 0)
                self.assertEqual(p.skipped(stdout, stderr, "app", package["id"], metadata["workspace_root"], Path(package["manifest_path"]).parent), expected)

    def skip_item(self, targets=None):
        return {**ITEM, "targets": targets or [t for t, _ in p.TARGETS]}

    def test_a_skipping_build_writes_a_record_instead_of_an_archive(self):
        target = "x86_64-pc-windows-msvc"
        recorded = self.STREAMS["direct"]
        package = {"id": self.PACKAGE[1], "name": "demo", "version": "1.2.3", "manifest_path": "/work/ws/member/Cargo.toml", "targets": [{"name": "demo", "kind": ["bin"]}]}
        metadata = json.dumps({"target_directory": "target", "workspace_root": "/work/ws", "packages": [package]})
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                with patch.object(p, "run", return_value=metadata), patch.object(p, "cargo", return_value=(101, recorded["stdout"], recorded["stderr"].replace("`app`", "`demo`"))), patch.object(p, "skipped", wraps=p.skipped) as skipped:
                    self.assertTrue(p.build(ITEM, target))
                self.assertEqual(skipped.call_args.args[3], self.PACKAGE[1])
                self.assertEqual([path.name for path in Path("archives").iterdir()], [p.skip_asset(ITEM, target)])
                self.assertEqual(json.loads(Path("archives", p.skip_asset(ITEM, target)).read_text()), {"crate": "demo", "version": "1.2.3", "target": target, "messages": ["app does not support unix"]})
                # Anything else fails the job, and leaves no record.
                shutil.rmtree("archives")
                with patch.object(p, "run", return_value=metadata), patch.object(p, "cargo", return_value=(101, self.STREAMS["linker"]["stdout"], "")), self.assertRaises(subprocess.CalledProcessError):
                    p.build(ITEM, target)
                self.assertFalse(any(Path("archives").glob("*")))
            finally:
                os.chdir(cwd)

    def test_skip_records_are_bounded_and_single_line(self):
        record = p.skip_record(ITEM, "x86_64-pc-windows-msvc", ["two\n  lines", "", "x" * 1000] + [f"m{n}" for n in range(20)])
        self.assertEqual(len(record["messages"]), p.MAX_SKIP_MESSAGES)
        self.assertEqual(record["messages"][:2], ["two lines", "(no message)"])
        self.assertEqual(len(record["messages"][2]), p.MAX_SKIP_MESSAGE)
        self.assertTrue(p.valid_skip(record))
        # What a build writes always passes the check the publish job makes.
        for message in ("a\x1b[31mb", "soft\u00adhyphen", "zero\u200bwidth", "\U0001f468\u200d\U0001f469", "no\u00a0break", "\ud800", "tab\tand\r\nnewline", "\u2028"):
            self.assertTrue(p.valid_skip(p.skip_record(ITEM, "x86_64-pc-windows-msvc", [message])), repr(message))
        for case, change in (
            ("extra key", {"extra": 1}), ("newline", {"messages": ["a\nb"]}), ("empty", {"messages": [""]}), ("none", {"messages": []}),
            ("long", {"messages": ["x" * 301]}), ("many", {"messages": ["x"] * 9}), ("not text", {"messages": [5]}), ("not a list", {"messages": "x"}),
            ("unknown target", {"target": "wasm32-unknown-unknown"}), ("unsafe crate", {"crate": "../x"}), ("another version", {"version": "9"}),
        ):
            with self.subTest(case):
                self.assertFalse(p.valid_skip({**record, **change}, ITEM, "x86_64-pc-windows-msvc"))
        self.assertFalse(p.valid_skip([record]))

    def test_collect_accepts_a_skip_record_in_place_of_an_archive(self):
        gnu, windows = "x86_64-unknown-linux-gnu", "x86_64-pc-windows-msvc"
        item = {**ITEM, "targets": [gnu, windows]}
        regular = stat.S_IFREG | 0o644
        record = json.dumps(p.skip_record(item, windows, ["no windows"])).encode()
        layout = {gnu: [(p.asset(item, gnu), b"tgz", regular)], windows: [(p.skip_asset(item, windows), record, regular)]}
        self.assertEqual(self.collect(item, layout), {p.asset(item, gnu): b"tgz"})
        self.assertEqual(self.skips, {windows: ["no windows"]})
        for case, members, error in (
            ("both", [(p.skip_asset(item, windows), record, regular), (p.asset(item, windows), b"tgz", regular)], "only"),
            ("another target's record", [(p.skip_asset(item, gnu), record, regular)], "only"),
            ("not json", [(p.skip_asset(item, windows), b"{", regular)], "not a valid skip record"),
            ("another target inside", [(p.skip_asset(item, windows), json.dumps(p.skip_record(item, gnu, ["x"])).encode(), regular)], "not a valid skip record"),
            ("injected line", [(p.skip_asset(item, windows), json.dumps({**json.loads(record), "messages": ["a\n<!-- /crabx:skipped -->"]}).encode(), regular)], "not a valid skip record"),
            ("too large", [(p.skip_asset(item, windows), b" " * (p.MAX_SKIP_RECORD + 1) + record, regular)], "size limit"),
            ("symlink", [(p.skip_asset(item, windows), b"x", stat.S_IFLNK | 0o777)], "regular file"),
        ):
            with self.subTest(case), self.assertRaisesRegex(ValueError, error):
                self.collect(item, {**layout, windows: members})

    def release_body(self, records, text="Release notes.\n"):
        return text + "\n" + "\n".join(p.skip_section(records))

    def test_the_skip_section_survives_hostile_messages(self):
        record = p.skip_record(ITEM, "x86_64-pc-windows-msvc", ["`` ` --> <script>@everyone </details>", "[x](http://evil) <!-- /crabx:skipped -->"])
        body = self.release_body([record])
        kept, records = p.split_body(body, "t")
        self.assertEqual((kept, records), (["Release notes.", ""], [record]))
        # Only the one marker line opens the section, so the text can't close it early or add a second.
        self.assertEqual(sum(line.startswith("<!-- crabx:skipped ") for line in body.split("\n")), 1)
        self.assertEqual(sum(line == "<!-- /crabx:skipped -->" for line in body.split("\n")), 1)
        self.assertNotIn("-->", body.split("\n")[2].removesuffix(" -->"))
        # Messages sit in code spans a backtick can't leave, and the section tolerates CRLF edits.
        self.assertIn("``` `` ` --> <script>@everyone </details> ```", body)
        self.assertEqual(p.split_body(body.replace("\n", "\r\n"), "t")[1], [record])
        self.assertEqual(p.split_body(None, "t"), ([""], []))
        self.assertEqual(p.split_body("No section.", "t"), (["No section."], []))

    def test_a_malformed_skip_section_names_what_to_do(self):
        good = self.release_body([p.skip_record(ITEM, "x86_64-pc-windows-msvc", ["no"])])
        begin = good.split("\n")[2]
        for case, body in (
            ("twice", good + "\n" + good),
            ("no end", good.replace("<!-- /crabx:skipped -->", "")),
            ("no begin", "x\n<!-- /crabx:skipped -->"),
            ("reversed", "<!-- /crabx:skipped -->\n" + begin),
            ("not json", begin.replace("{", "{{") + "\n<!-- /crabx:skipped -->"),
            ("wrong shape", '<!-- crabx:skipped {"skipped":[1]} -->\n<!-- /crabx:skipped -->'),
            ("no records", '<!-- crabx:skipped {} -->\n<!-- /crabx:skipped -->'),
        ):
            with self.subTest(case), self.assertRaisesRegex(ValueError, "release demo-v1.2.3's body has a malformed crabx:skipped section; delete that section"):
                p.split_body(body, "demo-v1.2.3")

    def test_discovery_does_not_plan_a_target_the_release_lists_as_skipped(self):
        windows = "x86_64-pc-windows-msvc"
        other = {**ITEM, "name": "other"}
        body = self.release_body([p.skip_record(ITEM, windows, ["no"]), p.skip_record(other, "aarch64-apple-darwin", ["no"])])
        self.assertEqual(p.skipped_targets({"body": body}, ITEM), {windows})
        self.assertEqual(p.skipped_targets({"body": body}, {**ITEM, "version": "1.2.4"}), set())
        self.assertEqual(p.skipped_targets(None, ITEM), set())
        # The next version of the crate has its own release, whose targets are all planned.
        self.assertEqual(p.skipped_targets({"body": None}, ITEM), set())

    def publishing(self, item, assets, body, archives, skips, latest=False, reread=None):
        """Run publish() in a directory of this run's archives, and return the uploads and the PATCH body, if any."""
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                Path("archives").mkdir()
                for target in archives:
                    Path("archives", p.asset(item, target)).write_bytes(b"tgz")
                Path("skipped.json").write_text(json.dumps(skips))
                calls = []
                def api(path, **kwargs):
                    calls.append((path, kwargs))
                    if path == "releases/latest":
                        return {"id": 7 if latest else 99}
                    # The release as read at publishing, and as read again after the uploads.
                    if path.startswith("releases/tags/") or path == "releases/7":
                        return {"id": 7, "body": reread if path == "releases/7" and reread is not None else body}
                    return {"id": 7, "body": None}
                listing = [[{"name": p.asset(item, t)} for t in assets]]
                with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/demo"}), patch.object(p, "tag", return_value=item["tag"]), patch.object(p, "api", side_effect=api), patch.object(p, "run", return_value=json.dumps(listing)) as run:
                    p.publish(item)
                uploads = [Path(call.args[4]).name for call in run.call_args_list if call.args[:3] == ("gh", "release", "upload")]
                patched = [kwargs["data"]["body"] for path, kwargs in calls if kwargs.get("method") == "PATCH"]
                return uploads, patched, calls
            finally:
                os.chdir(cwd)

    def test_publish_lists_skipped_targets_without_touching_the_rest(self):
        all_targets = [t for t, _ in p.TARGETS]
        windows = [t for t in all_targets if "windows" in t]
        others = [t for t in all_targets if t not in windows]
        other = {**ITEM, "name": "other"}
        theirs = p.skip_record(other, "aarch64-apple-darwin", ["theirs"])
        retired = p.skip_record(ITEM, "x86_64-apple-darwin", ["no Intel macOS"])
        prior = [theirs, retired]
        body = self.release_body(prior, "Hand-written notes.\n")
        item = self.skip_item(others + windows)
        uploads, patched, calls = self.publishing(item, [], body, others, {t: ["no windows"] for t in windows})
        self.assertEqual(sorted(uploads), sorted(p.asset(item, t) for t in others))
        # Backfilling an old release's body neither makes it the latest, nor demotes the latest.
        self.assertEqual([kwargs["data"]["make_latest"] for _, kwargs in calls if kwargs.get("method") == "PATCH"], ["false"])
        *_, calls = self.publishing(item, [], body, others, {t: ["no windows"] for t in windows}, latest=True)
        self.assertEqual([kwargs["data"]["make_latest"] for _, kwargs in calls if kwargs.get("method") == "PATCH"], ["true"])
        kept, records = p.split_body(patched[0], "t")
        self.assertEqual(kept, ["Hand-written notes.", ""])
        self.assertEqual(records, prior + [p.skip_record(item, t, ["no windows"]) for t in windows])
        # Rerunning with the same records changes nothing, as with a skip-only backfill of what already has archives.
        uploads, patched, _ = self.publishing(self.skip_item(windows), others, patched[0], [], {t: ["no windows"] for t in windows})
        self.assertEqual((uploads, patched), ([], []))
        # A later archive for a skipped target replaces its record, and the other crates' stay.
        uploads, patched, _ = self.publishing(self.skip_item(windows[:1]), others, self.release_body(records), windows[:1], {})
        self.assertEqual(uploads, [p.asset(item, windows[0])])
        self.assertEqual(p.split_body(patched[0], "t")[1], prior + [p.skip_record(item, windows[1], ["no windows"])])

    def test_publish_keeps_notes_edited_during_the_uploads(self):
        windows = [t for t, _ in p.TARGETS if "windows" in t]
        others = [t for t, _ in p.TARGETS if t not in windows]
        item = self.skip_item(others + windows)
        _, patched, _ = self.publishing(item, [], "Old notes.", others, {t: ["no"] for t in windows}, reread="Old notes.\n\nEdited while uploading.")
        self.assertIn("Edited while uploading.", patched[0])
        self.assertEqual(len(p.split_body(patched[0], "t")[1]), 2)

    def test_a_skip_only_backfill_uploads_and_attests_nothing_but_a_crate_with_no_archive_fails(self):
        all_targets = [t for t, _ in p.TARGETS]
        musl = [t for t in all_targets if "musl" in t]
        item = self.skip_item(musl)
        uploads, patched, calls = self.publishing(item, [t for t in all_targets if t not in musl], None, [], {t: ["no musl"] for t in musl})
        self.assertEqual(uploads, [])
        self.assertEqual(len(p.split_body(patched[0], "t")[1]), 2)
        # Another crate's assets in a shared tag don't count as this crate's archive.
        other = {**ITEM, "name": "other"}
        with self.assertRaisesRegex(ValueError, r"demo@1\.2\.3: no target has an archive"):
            self.publishing(self.skip_item(), [p.asset(other, t) for t in all_targets], None, [], {t: ["no"] for t in all_targets})
        # Nothing was created or patched before the failure.
        calls = []
        with patch.object(p, "api", side_effect=lambda *a, **k: calls.append(a) or None):
            with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/demo"}), patch.object(p, "tag", return_value=ITEM["tag"]), patch.object(p, "read_skipped", return_value={t: ["no"] for t in all_targets}), self.assertRaisesRegex(ValueError, "no target has an archive"):
                p.publish(self.skip_item())
        self.assertEqual(len(calls), 1)

    def test_a_dry_run_needs_an_archive_for_each_crate(self):
        all_targets = [t for t, _ in p.TARGETS]
        other = {**ITEM, "name": "other"}
        def job(item, target, skipped):
            steps = [{"name": "Build every binary and archive", "conclusion": "success"}, {"name": p.SKIPPED_STEP, "conclusion": "success" if skipped else "skipped"}]
            return {"name": "check / build / " + p.artifact(item, target, "check"), "run_attempt": 1, "status": "completed", "conclusion": "success", "steps": steps}
        def verify(items, jobs):
            with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/demo", "GITHUB_RUN_ID": "9"}), patch.object(p, "run", return_value=json.dumps([{"jobs": jobs}])):
                p.verify(items)
        jobs = [job(ITEM, t, "musl" in t) for t in all_targets] + [job(other, t, True) for t in all_targets]
        # One crate with some targets skipped passes, and another with every target skipped fails.
        verify([ITEM], jobs)
        with self.assertRaisesRegex(ValueError, r"other@1\.2\.3: its compile_error! rules out every target"):
            verify([ITEM, other], jobs)
        with self.assertRaisesRegex(ValueError, "did not succeed"):
            verify([ITEM], jobs[1:])
        # The workflow passes the plan's `releases` output, a matrix.
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/demo", "GITHUB_RUN_ID": "9", "RELEASES": json.dumps({"include": [ITEM]})}), patch.object(p.sys, "argv", ["pipeline.py", "verify"]), patch.object(p, "run", return_value=json.dumps([{"jobs": jobs}])):
            p.main()

    def test_a_backfill_past_the_matrix_limit_fails(self):
        items = [{**ITEM, "version": f"1.0.{n}"} for n in range(256 // len(p.TARGETS) + 1)]
        with self.assertRaisesRegex(ValueError, "256-job matrix"):
            self.outputs("discover", items)
        self.outputs("discover", items[:-1])


if __name__ == "__main__":
    unittest.main()
