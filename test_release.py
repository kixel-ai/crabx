"""Exercise crabx's release planning, crate and npm packages, launcher, installer, and publish job offline."""

from html import unescape
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("release", HERE / "release.py")
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)
LAUNCHER = HERE / "npm/crabx.js"
# Node and Bun exec the binary; "old node" lacks process.execve and runs it as a child.
RUNTIMES = ("node", "bun", "old node")
WORKFLOW = HERE / ".github/workflows/release.yml"


def index(*entries, reverse=False):
    # The index's own compact form, which install.sh reads with awk; its keys may come in any order.
    entries = ({"name": "crabx", "vers": v, "deps": [{"name": "dep", "req": "^1"}], "cksum": "0", "features": {}, "yanked": y} for v, y in entries)
    if reverse:
        entries = (dict(reversed(e.items())) for e in entries)
    return "\n".join(json.dumps(e, separators=(",", ":")) for e in entries).encode()


def archive(path, members, *, mode=0o755):
    with tarfile.open(path, "w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            tar.addfile(info, io.BytesIO(data))


def archives(directory, version, targets=r.NPM_TARGETS):
    directory.mkdir(parents=True, exist_ok=True)
    for target in targets:
        filename = "crabx.exe" if "windows" in target else "crabx"
        members = {f"crabx-{target}-v{version}/{filename}": target.encode(), f"crabx-{target}-v{version}/{r.NOTICES}": b"notices for " + target.encode()}
        archive(directory / f"crabx-{target}-v{version}.tgz", members)


CHECKOUT = r.Source.checkout()
# The repository and commit release-checks.yml's plan runs with.
PLAN_ENV = {"GITHUB_SHA": "c" * 40, "GITHUB_REPOSITORY": r.REPO}


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def repository(temp, files):
    """A Git repository at temp holding files in one commit, its own origin, as release.py's checkout fetches from GitHub."""
    temp.mkdir(parents=True, exist_ok=True)
    git(temp, "init", "--quiet", "--initial-branch=main")
    git(temp, "remote", "add", "origin", str(temp))
    return commit(temp, files)


def commit(temp, files):
    for name, data in files.items():
        (temp / name).parent.mkdir(parents=True, exist_ok=True)
        (temp / name).write_bytes(data if isinstance(data, bytes) else data.encode())
    git(temp, "add", "--all")
    git(temp, "commit", "--quiet", "--allow-empty", "-m", "commit")
    return git(temp, "rev-parse", "HEAD")


class Plan(unittest.TestCase):
    def test_newest_stable_skips_yanked_and_prereleases(self):
        versions = {"0.9.0": False, "0.10.0": False, "0.11.0": True, "1.0.0-rc.1": False, "0.10.1+build-5": False}
        self.assertEqual(r.newest_stable(versions), "0.10.1+build-5")

    def test_newest_stable_refuses_garbage_and_nothing(self):
        with self.assertRaises(ValueError):
            r.newest_stable({"1.0": False})
        with self.assertRaises(SystemExit):
            r.newest_stable({"1.0.0": True, "2.0.0-beta": False})

    def test_unpublished_crate_needs_a_manual_first_publish(self):
        with patch.object(r, "fetch", return_value=None), self.assertRaisesRegex(SystemExit, "by hand"):
            r.published()

    def run_crate(self, versions, changed=()):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "out"
            env = {"GITHUB_OUTPUT": str(out), "GITHUB_SHA": "c" * 40}
            unpinned = patch.object(r, "unpinned", return_value=("p" * 40, list(changed)))
            with patch.dict(os.environ, env), patch.object(r, "fetch", return_value=index(*versions)), unpinned as check:
                r.crate()
            return dict(line.split("=", 1) for line in out.read_text().splitlines()), check.called

    def test_crate_skips_a_published_version_even_yanked(self):
        version = r.checkout_version()
        # A published version needs no pin check, so a backfill still runs while the pin lags.
        self.assertEqual(self.run_crate([(version, True)], ["pipeline/pipeline.py"]), ({"publish": "false"}, False))

    def test_crate_publishes_a_new_version(self):
        self.assertEqual(self.run_crate([("0.0.1", False)]), ({"publish": "true"}, True))

    def test_crate_refuses_a_new_version_the_pinned_pipeline_would_build_differently(self):
        with self.assertRaisesRegex(SystemExit, "pipeline/pipeline.py differ from the pinned pipeline p{40}.*pin a main commit carrying them.*pipeline/README.md's release flow"):
            self.run_crate([("0.0.1", False)], ["pipeline/pipeline.py"])

    def test_unpinned_names_the_pipeline_files_changed_since_the_pin(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            files = {path.rstrip("/") + ("/action.yml" if path.endswith("/") else ""): "v1" for path in r.PIPELINE_FILES}
            pin = repository(temp, {**files, "src/main.rs": "v1", "pipeline/test_pipeline.py": "v1", "pipeline/README.md": "v1"})
            workflow = temp / ".github/workflows/release.yml"
            commit(temp, {workflow.relative_to(temp).as_posix(): f"jobs:\n  binaries:\n    uses: kixel-ai/crabx/.github/workflows/crabx.yml@{pin} # pipeline-v9.9.9\n"})
            with patch.object(r, "HERE", temp), patch.object(r, "WORKFLOW", workflow):
                # Neither the crate, the pipeline's tests, nor the README naming the pin build anything.
                commit(temp, {"src/main.rs": "v2", "pipeline/test_pipeline.py": "v2", "pipeline/README.md": "v2"})
                self.assertEqual(r.unpinned(), (pin, []))
                commit(temp, {"pipeline/spdx.zip": "v2"})
                self.assertEqual(r.unpinned(), (pin, ["pipeline/spdx.zip"]))
                commit(temp, {"pipeline/pipeline.py": "v2", ".github/actions/crabx-archives/action.yml": "v2"})
                self.assertEqual(r.unpinned(), (pin, [".github/actions/crabx-archives/action.yml", "pipeline/pipeline.py", "pipeline/spdx.zip"]))

    def test_nightly_builds_every_target(self):
        with patch.dict(os.environ, PLAN_ENV):
            builds = r.builds(r.checkout_version())["include"]
        self.assertEqual({b["target"] for b in builds}, {t for t, _ in r.pipeline.TARGETS})
        self.assertLess(set(r.NPM_TARGETS), {b["target"] for b in builds})
        self.assertTrue(all(b["sha"] == "c" * 40 and b["path"] == "." and b["os"] for b in builds))
        # The build workflow reads these fields from each entry, as it does from the pipeline's.
        reads = set(re.findall(r"\bmatrix\.([a-z_]+)", (HERE / ".github/workflows/crabx-build.yml").read_text()))
        self.assertTrue(all(reads <= b.keys() for b in builds), reads)

    def test_nightly_plans_only_what_the_pipeline_discovers(self):
        # A manifest the pipeline won't find once published, or a second crate, fails the plan.
        item = {"name": "crabx", "version": r.checkout_version(), "sha": "c" * 40, "path": "."}
        for found in ([], [{**item, "version": "0.0.1"}], [item, {**item, "name": "other"}]):
            with patch.dict(os.environ, PLAN_ENV), patch.object(r.pipeline, "unpublished", return_value=found), self.assertRaisesRegex(SystemExit, "repository"):
                r.builds(item["version"])
        with patch.dict(os.environ, {**PLAN_ENV, "GITHUB_REPOSITORY": "someone/else"}), self.assertRaisesRegex(ValueError, "no tracked binary crate"):
            r.builds(item["version"])

    def test_nightly_builds_this_checkout_whatever_crates_io_holds(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "out"
            with patch.dict(os.environ, {**PLAN_ENV, "GITHUB_OUTPUT": str(out)}), patch.object(r, "fetch", side_effect=AssertionError("queried crates.io")):
                r.nightly()
                expected = r.builds(r.checkout_version())
            result = dict(line.split("=", 1) for line in out.read_text().splitlines())
        # release-checks.yml reads these outputs: the version names the archive each e2e leg downloads.
        self.assertEqual(result["version"], r.checkout_version())
        self.assertEqual(json.loads(result["builds"]), expected)
        # Every e2e leg runs a build that crabx runs prebuilt binaries on.
        self.assertEqual({b["target"] for b in json.loads(result["e2e"])["include"]}, set(r.NPM_TARGETS))

    def run_npm_plan(self, lagging):
        """npm_plan's outputs when crates.io's newest is 0.3.1, npm has it for every package, and install resolves all but lagging."""

        def fetch(url, accept="*/*"):
            if url == r.INDEX:
                return index(("0.1.0", False), ("0.3.1", False))
            name = url.removeprefix(f"{r.NPM}/").replace("%2f", "/")
            return json.dumps({"versions": {} if name in lagging else {"0.3.1": {}}}).encode()

        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "out"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(out)}), patch.object(r, "fetch", side_effect=fetch), patch.object(r.Source, "published", return_value=CHECKOUT) as published:
                r.npm_plan()
            # The packages come from 0.3.1's own commit.
            published.assert_called_once_with("0.3.1")
            return out.read_text()

    def test_npm_plan_publishes_until_npm_install_resolves_every_package(self):
        # A package npm lacks, or one it has but does not serve yet, needs the npm job, which waits.
        self.assertEqual(self.run_npm_plan({"@kixel/crabx-win32-arm64"}), "version=0.3.1\npublish=true\n")
        self.assertEqual(self.run_npm_plan(set()), "version=0.3.1\npublish=false\n")

    def test_missing_looks_up_the_version_npm_stores(self):
        # npm drops build metadata on publish, so 0.2.0+build-5 is stored as 0.2.0.
        with patch.object(r, "fetch", side_effect=lambda url: b"{}" if url.endswith("/0.2.0") else None):
            self.assertEqual(r.missing("0.2.0+build-5", CHECKOUT), [])


class Clock:
    """A fake time module whose sleep advances its monotonic clock."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class WaitServed(unittest.TestCase):
    """publish returns only once npm install resolves every package at the version."""

    def wait(self, listed_after):
        """Run wait_served("0.2.0+build-5"), where each package, in each form, lists 0.2.0 from its time in listed_after on."""
        clock = Clock()
        polls = []

        def fetch(url, accept="*/*"):
            self.assertIn(accept, r.INSTALL_ACCEPTS)
            name = url.removeprefix(f"{r.NPM}/").replace("%2f", "/")
            polls.append(name)
            versions = {"0.1.0": {}}
            if clock.now >= listed_after.get((name, accept), listed_after.get(name, 0)):
                versions["0.2.0"] = {}
            return json.dumps({"name": name, "versions": versions}).encode()

        with patch.object(r, "time", clock), patch.object(r, "fetch", side_effect=fetch):
            r.wait_served("0.2.0+build-5", CHECKOUT)
        return clock.now, polls

    def test_returns_at_once_when_npm_serves_every_package(self):
        now, polls = self.wait({})
        self.assertEqual(now, 0)
        self.assertEqual(sorted(set(polls)), sorted(r.package_names(CHECKOUT)))

    def test_waits_until_every_package_is_served(self):
        self.assertEqual(self.wait({"@kixel/crabx": 25, "@kixel/crabx-win32-arm64": 5})[0], 30)

    def test_waits_for_each_form_npm_install_fetches(self):
        # The full and abbreviated documents are cached apart, so one can lag the other.
        for accept in r.INSTALL_ACCEPTS:
            self.assertEqual(self.wait({("@kixel/crabx-linux-x64-gnu", accept): 15})[0], 20)

    def test_an_absent_package_is_unserved(self):
        with patch.object(r, "fetch", return_value=None):
            self.assertEqual(r.unserved("0.2.0", CHECKOUT), r.package_names(CHECKOUT))


class Pack(unittest.TestCase):
    def test_npm_launcher_refuses_intel_macos(self):
        with tempfile.TemporaryDirectory() as temp:
            platform = Path(temp) / "intel-mac.cjs"
            platform.write_text("""
Object.defineProperty(process, "platform", { value: "darwin" });
Object.defineProperty(process, "arch", { value: "x64" });
""")
            for args in (["install"], ["--version"]):
                with self.subTest(args=args):
                    result = subprocess.run(["node", "--require", platform, LAUNCHER, *args], capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stdout, "")
                    self.assertIn("on Apple silicon, use arm64 Node or install.sh", result.stderr)
                    self.assertIn("On an Intel Mac, use `cargo install crabx`", result.stderr)

    def test_packages_select_by_platform_and_carry_the_binary(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            archives(temp / "archives", "1.2.3")
            r.pack("1.2.3", temp / "archives", temp / "packages", CHECKOUT)
            main = json.loads((temp / "packages/@kixel/crabx/package.json").read_text())
            self.assertEqual(main["bin"], {"crabx": "crabx.js"})
            self.assertEqual(main["optionalDependencies"], {r.platform_name(CHECKOUT, t): "1.2.3" for t in r.NPM_TARGETS})
            self.assertEqual((temp / "packages/@kixel/crabx/crabx.js").read_bytes(), LAUNCHER.read_bytes())
            linux = json.loads((temp / "packages/@kixel/crabx-linux-arm64-gnu/package.json").read_text())
            self.assertEqual((linux["os"], linux["cpu"], linux["libc"]), (["linux"], ["arm64"], ["glibc"]))
            windows = json.loads((temp / "packages/@kixel/crabx-win32-x64/package.json").read_text())
            self.assertNotIn("libc", windows)
            self.assertEqual((temp / "packages/@kixel/crabx-win32-x64/bin/crabx.exe").read_text(), "x86_64-pc-windows-msvc")
            # npm keeps the executable bit, so the launcher can run the binary as installed.
            packed = subprocess.run(
                ["npm", "pack", "--dry-run", "--json", str(temp / "packages/@kixel/crabx-darwin-arm64")],
                check=True, capture_output=True, text=True, cwd=temp,
            )
            files = {f["path"]: f["mode"] for f in json.loads(packed.stdout)[0]["files"]}
            self.assertEqual(files, {"bin/crabx": 0o755, "LICENSE": 0o644, r.NOTICES: 0o644, "package.json": 0o644})
            self.assertEqual((temp / "packages/@kixel/crabx-darwin-arm64" / r.NOTICES).read_text(), "notices for aarch64-apple-darwin")

    def test_archive_with_another_layout_is_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            for members in (
                {"crabx-aarch64-apple-darwin-v1.0.0/crabx": b"", "crabx-aarch64-apple-darwin-v1.0.0/extra": b""},
                {"crabx-aarch64-apple-darwin-v1.0.0/THIRD-PARTY-NOTICES.txt": b""},
                {"crabx-aarch64-apple-darwin-v1.0.0/crabx": b"", "crabx-aarch64-apple-darwin-v1.0.0/LICENSE": b""},
                {"../crabx": b""},
                {"crabx-aarch64-apple-darwin-v1.0.1/crabx": b""},
            ):
                archive(temp / "a.tgz", members)
                with self.assertRaises(ValueError):
                    r.extract(temp / "a.tgz", "aarch64-apple-darwin", "1.0.0", temp / "out")

    def test_launcher_names_the_packages_release_publishes(self):
        script = f"const l = require({json.dumps(str(LAUNCHER))}); console.log(JSON.stringify(Object.fromEntries(Object.entries(l.TARGETS).map(([k, t]) => [t, l.packageName(...k.split(' '))]))))"
        names = json.loads(subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True).stdout)
        self.assertEqual(names, {target: r.platform_name(CHECKOUT, target) for target in r.NPM_TARGETS})

    def test_attestation_must_name_this_crate_and_version(self):
        def attested(crate, version):
            parameters = {"crate": crate, "version": version}
            out = [{"verificationResult": {"statement": {"predicate": {"buildDefinition": {"externalParameters": parameters}}}}}]
            return subprocess.CompletedProcess([], 0, json.dumps(out), "")

        with patch.object(r.subprocess, "run", return_value=attested("crabx", "1.0.0")) as run:
            r.verify(Path("crabx-aarch64-apple-darwin-v1.0.0.tgz"), "1.0.0")
        argv = run.call_args.args[0]
        self.assertEqual(argv[argv.index("--signer-workflow") + 1], r.SIGNER)
        # The signer names only the pipeline's path, so a run from another branch passes it.
        self.assertEqual(argv[argv.index("--source-ref") + 1], "refs/heads/main")
        self.assertIn("--deny-self-hosted-runners", argv)
        for crate, version in (("crabx-pipeline-fixture", "1.0.0"), ("crabx", "1.0.1")):
            with patch.object(r.subprocess, "run", return_value=attested(crate, version)), self.assertRaises(ValueError):
                r.verify(Path("a.tgz"), "1.0.0")

    def test_download_refuses_a_release_missing_an_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            archives(Path(temp), "1.0.0")
            (Path(temp) / "crabx-aarch64-pc-windows-msvc-v1.0.0.tgz").unlink()
            with patch.object(r.subprocess, "run"), patch.object(r, "verify") as verify, self.assertRaisesRegex(ValueError, "has no crabx-aarch64-pc-windows-msvc"):
                r.download("1.0.0", Path(temp), CHECKOUT)
        self.assertEqual(verify.call_count, len(r.NPM_TARGETS) - 1)

    def test_this_release_py_reads_its_own_targets(self):
        self.assertEqual(r.npm_targets((HERE / "release.py").read_text()), r.NPM_TARGETS)
        with self.assertRaises(ValueError):
            r.npm_targets("TARGETS = {}\n")

    def test_publish_ships_the_version_source_commit_not_this_checkout(self):
        # The old commit shipped Intel macOS. Its package and dependency survive a backfill.
        older = {"x86_64-unknown-linux-gnu": ("linux", "x64"), "x86_64-apple-darwin": ("darwin", "x64")}
        code = (HERE / "release.py").read_text()
        start = code.index("NPM_TARGETS = {")
        code = code[:start] + f"NPM_TARGETS = {older!r}\n" + code[code.index("\n}\n", start) + 3 :]
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            files = {"LICENSE": "old license", "README.md": "old readme", "npm/crabx.js": "old launcher", "release.py": code}
            sha = repository(temp / "repo", files)
            commit(temp / "repo", {"LICENSE": "new license", "README.md": "new readme", "npm/crabx.js": "new launcher", "release.py": (HERE / "release.py").read_text()})
            # A fresh clone of main's tip, as the npm job's checkout is.
            git(temp, "clone", "--quiet", "--no-tags", "--depth=1", f"file://{temp / 'repo'}", "checkout")
            # crates.io records 1.0.0's commit.
            item = {"name": "crabx", "version": "1.0.0", "sha": sha, "path": ""}
            with patch.object(r, "HERE", temp / "checkout"), patch.object(r.pipeline, "published", return_value=item) as lookup:
                source = r.Source.published("1.0.0")
            lookup.assert_called_once_with("crabx", "1.0.0", f"https://github.com/{r.REPO}")
            self.assertEqual(source.targets, older)
            self.assertEqual(source.files, {"LICENSE": b"old license", "README.md": b"old readme", "npm/crabx.js": b"old launcher"})

            archives(temp / "archives", "1.0.0", older)
            published = []

            def run(argv, **kwargs):
                if argv[0] == "npm":
                    published.append(Path(argv[2]))
                    package = json.loads((Path(argv[2]) / "package.json").read_text())
                    files = sorted(p.relative_to(argv[2]).as_posix() for p in Path(argv[2]).rglob("*") if p.is_file())
                    published[-1] = (package["name"], package.get("optionalDependencies"), files, (Path(argv[2]) / "LICENSE").read_text())
                return subprocess.CompletedProcess(argv, 0)

            def download(version, directory, source):
                shutil.copytree(temp / "archives", directory)

            with patch.object(r.Source, "published", return_value=source), patch.object(r, "download", side_effect=download), patch.object(r, "fetch", return_value=None), patch.object(r, "wait_served") as wait, patch.object(r.subprocess, "run", side_effect=run):
                r.publish("1.0.0")
        wait.assert_called_once_with("1.0.0", source)
        self.assertEqual(
            published,
            [
                ("@kixel/crabx-linux-x64-gnu", None, ["LICENSE", r.NOTICES, "bin/crabx", "package.json"], "old license"),
                ("@kixel/crabx-darwin-x64", None, ["LICENSE", r.NOTICES, "bin/crabx", "package.json"], "old license"),
                ("@kixel/crabx", {"@kixel/crabx-linux-x64-gnu": "1.0.0", "@kixel/crabx-darwin-x64": "1.0.0"}, ["LICENSE", "README.md", "crabx.js", "package.json"], "old license"),
            ],
        )

    def test_release_checks_need_every_target_archive(self):
        version = "1.0.0"
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            for target, _ in r.pipeline.TARGETS:
                (temp / f"crabx-{target}-v{version}.tgz").write_bytes(b"")
            r.complete(version, temp)
            # A build whose target the crate ruled out leaves a skip record in its archive's place.
            (temp / f"crabx-x86_64-unknown-linux-musl-v{version}.tgz").unlink()
            (temp / f"crabx-x86_64-unknown-linux-musl-v{version}.skip.json").write_text("{}")
            with self.assertRaisesRegex(SystemExit, "no crabx 1.0.0 archive for x86_64-unknown-linux-musl"):
                r.complete(version, temp)


class Crate(unittest.TestCase):
    def test_the_package_holds_every_file_the_code_reads(self):
        # cargo package builds no tests, so a file only a test reads would be missing unnoticed.
        listed = subprocess.run(["cargo", "package", "--list", "--locked", "--offline", "--allow-dirty"], cwd=HERE, check=True, capture_output=True, text=True).stdout.splitlines()
        reads = set()
        for source in sorted((HERE / "src").rglob("*.rs")) + sorted((HERE / "tests").rglob("*.rs")) + sorted((HERE / "vendor").rglob("*.rs")):
            text = source.read_text()
            for path in re.findall(r'(?:include_str!|include_bytes!|#\[path =) ?\(?"([^"]+)"', text):
                reads.add((source.parent / path).resolve().relative_to(HERE).as_posix())
            reads.update(re.findall(r'env!\("CARGO_MANIFEST_DIR"\), "/([^"]+)"', text))
        self.assertIn("pipeline/README.md", reads)
        self.assertLessEqual(reads, set(listed))
        self.assertNotIn("pipeline/spdx.zip", listed)


@unittest.skipIf(sys.platform == "win32", "the fake binary is a shell script")
class Launcher(unittest.TestCase):
    """Install the launcher beside a platform package whose binary is a shell script."""

    def setUp(self):
        self.temp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.temp)
        self.root = self.temp / "node_modules"
        (self.root / r.LAUNCHER_NAME).mkdir(parents=True)
        shutil.copy(LAUNCHER, self.root / r.LAUNCHER_NAME / "crabx.js")
        arch = {"x86_64": "x64", "aarch64": "arm64", "arm64": "arm64"}[os.uname().machine]
        platform = {"linux": "linux", "darwin": "darwin"}[sys.platform]
        target = next((t for t, p in r.NPM_TARGETS.items() if p == (platform, arch)), None)
        if target is None:
            self.skipTest(f"no prebuilt crabx for {platform} {arch}")
        self.package = self.root / r.platform_name(CHECKOUT, target)
        (self.package / "bin").mkdir(parents=True)
        (self.package / "package.json").write_text("{}")
        # A Node without process.execve, to reach the child-process fallback.
        self.old_node = self.temp / "old-node.js"
        self.old_node.write_text("process.execve = undefined;\n")

    def binary(self, body):
        path = self.package / "bin/crabx"
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    def command(self, runtime):
        """The launcher under one of the runtimes RUNTIMES names."""
        launcher = str(self.root / r.LAUNCHER_NAME / "crabx.js")
        return ["node", "--require", str(self.old_node), launcher] if runtime == "old node" else [runtime, launcher]

    def launch(self, runtime, *args):
        return subprocess.run([*self.command(runtime), *args], capture_output=True, text=True, timeout=30)

    def test_arguments_streams_and_exit_code_pass_through(self):
        self.binary('printf "%s|" "$@"; echo err >&2; exit 7\n')
        for runtime in RUNTIMES:
            result = self.launch(runtime, "moq-cli", "--flag", "two words", "")
            self.assertEqual((result.returncode, result.stdout, result.stderr), (7, "moq-cli|--flag|two words||", "err\n"), runtime)

    def test_death_by_signal_passes_through(self):
        for runtime in RUNTIMES:
            self.binary("kill -TERM $$\n")
            self.assertEqual(self.launch(runtime).returncode, -signal.SIGTERM, runtime)
            # exec resets the runtime's ignored SIGPIPE; a child dies of it, but Node survives it,
            # so the shell's code for it stands in.
            self.binary("kill -PIPE $$\n")
            expected = 128 + signal.SIGPIPE if runtime == "old node" else -signal.SIGPIPE
            self.assertEqual(self.launch(runtime).returncode, expected, runtime)

    def test_exec_replaces_the_launcher(self):
        self.binary("echo $$\n")
        for runtime in ("node", "bun"):
            child = subprocess.Popen(self.command(runtime), stdout=subprocess.PIPE, text=True)
            self.assertEqual(child.communicate(timeout=30)[0], f"{child.pid}\n", runtime)

    def test_signals_reach_the_binary(self):
        # One process that handles the signal itself: a shell waiting on a background sleep
        # leaks it when the trap's kill lands before the sleep execs, and the orphan holds
        # the caller's stderr open. Blocking the signals before "ready" keeps one sent at any
        # point pending until sigwait takes it; a handler and pause() lose one that lands
        # between Python's last signal check and the pause. The alarm ends a run whose signal
        # never arrives, before the caller's own timeout would leave it behind.
        self.binary("""exec python3 -I -c '
import signal, sys
codes = {signal.SIGINT: 2, signal.SIGTERM: 3}
# sigwait would also take a signal the launcher left blocked, which crabx itself could not handle.
if blocked := signal.pthread_sigmask(signal.SIG_BLOCK, codes) & codes.keys():
    sys.exit(f"inherited blocked {sorted(s.name for s in blocked)}")
print("ready", flush=True)
signal.alarm(20)
sig = signal.sigwait(codes)
print("got", sig.name[3:])
sys.exit(codes[sig])
'
""")
        # The fallback ignores SIGINT, which a terminal already sends the binary through the group.
        cases = [(r, s) for r in ("node", "bun") for s in (signal.SIGINT, signal.SIGTERM)] + [("old node", signal.SIGTERM)]
        for runtime, sig in cases:
            child = subprocess.Popen(self.command(runtime), stdout=subprocess.PIPE, text=True)
            self.assertEqual(child.stdout.readline(), "ready\n")
            child.send_signal(sig)
            name = "INT" if sig == signal.SIGINT else "TERM"
            self.assertEqual(child.communicate(timeout=30), (f"got {name}\n", None), (runtime, name))
            self.assertEqual(child.returncode, 2 if sig == signal.SIGINT else 3, (runtime, name))

    def test_missing_platform_package_fails_loudly(self):
        shutil.rmtree(self.package)
        result = self.launch("node")
        self.assertEqual(result.returncode, 1)
        self.assertIn("is not installed; reinstall crabx without omitting optional dependencies", result.stderr)

    def test_signal_during_spawn_reaches_the_binary(self):
        self.binary("exit 7\n")
        # Deliver a real signal while spawn returns its child, before the launcher can
        # take its next step. The stand-in child exits only once it receives that signal.
        self.old_node.write_text('''process.execve = undefined;
const { EventEmitter } = require("node:events");
require("node:child_process").spawn = () => {
    const child = new EventEmitter();
    child.kill = (signal) => {
        process.stdout.write(`forwarded ${signal}\\n`);
        child.emit("exit", 7, null);
        return true;
    };
    // Keep one event-loop turn alive so Node dispatches the pending OS signal.
    setImmediate(() => {});
    process.kill(process.pid, "SIGTERM");
    return child;
};
''')
        result = self.launch("old node")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (7, "forwarded SIGTERM\n", ""))


@unittest.skipIf(sys.platform == "win32", "install.sh is for Unix")
class Install(unittest.TestCase):
    """Run install.sh against fake curl, uname, and getconf commands."""

    def setUp(self):
        self.temp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.temp)
        self.bin = self.temp / "fakes"
        self.bin.mkdir()
        self.served = self.temp / "served"
        self.served.mkdir()
        self.tmp = self.temp / "tmp"
        self.tmp.mkdir()
        (self.served / "index").write_bytes(index(("0.9.0", False), ("0.10.0", False), ("0.11.0", True), ("1.0.0-rc.1", False)))
        self.installs = self.temp / "installs.log"
        self.serve_current_crabx("0.10.0")
        self.fake("uname", 'case $1 in -s) echo Linux ;; -m) echo x86_64 ;; esac')
        self.fake("getconf", "echo glibc 2.28")
        self.fake("curl", f"""
echo "$*" >> {self.temp}/curl.log
for arg; do
	case $arg in https://*) url=$arg ;; esac
	[ "$prev" = -o ] && out=$arg
	prev=$arg
done
case $url in
https://index.crates.io/cr/ab/crabx) cat {self.served}/index ;;
https://github.com/kixel-ai/crabx/releases/download/crabx-v*/*) cp "{self.served}/${{url##*/}}" "$out" 2>/dev/null || exit 22 ;;
*) exit 22 ;;
esac""")

    def serve_crabx(self, version, script, *, mode=0o755):
        name = f"crabx-x86_64-unknown-linux-gnu-v{version}"
        archive(self.served / f"{name}.tgz", {f"{name}/crabx": f"#!/bin/sh\n{script}".encode()}, mode=mode)

    def serve_current_crabx(self, version, *, mode=0o755):
        self.serve_crabx(version, f"""
set -eu
if [ "${{1:-}}" != install ]; then
    echo crabx {version}
    exit
fi
echo "$*" >> "{self.installs}"
dir=${{CRABX_INSTALL_DIR:-$HOME/.local/bin}}
if [ "$#" -eq 1 ]; then
    root=${{BOOTSTRAP_ROOT:-$TMPDIR}}
    case $0 in "$root"/*/crabx) ;; *) exit 2 ;; esac
    mkdir -p "$dir"
    cp "$0" "$dir/crabx"
else
    [ "$0" = "$dir/crabx" ]
    [ "$2" != bad ]
fi
""", mode=mode)

    def fake(self, name, body):
        (self.bin / name).write_text("#!/bin/sh\n" + body + "\n")
        (self.bin / name).chmod(0o755)

    def install(self, *args, cwd=None, **env):
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.temp / "home"), **env}
        env = {"TMPDIR": str(self.tmp), **env}
        return subprocess.run(["sh", str(HERE / "install.sh"), *args], capture_output=True, text=True, env=env, cwd=cwd, timeout=30)

    def test_installs_the_newest_stable_release(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        installed = self.temp / "home/.local/bin/crabx"
        self.assertEqual(subprocess.run([installed], capture_output=True, text=True).stdout, "crabx 0.10.0\n")
        self.assertEqual(self.installs.read_text().splitlines(), ["install"])

    def test_a_hyphen_in_build_metadata_is_stable(self):
        (self.served / "index").write_bytes(index(("0.10.0", False), ("0.10.1+build-5", False), ("0.11.0-rc.1", False)))
        self.serve_current_crabx("0.10.1+build-5")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(subprocess.run([self.temp / "home/.local/bin/crabx"], capture_output=True, text=True).stdout, "crabx 0.10.1+build-5\n")

    def test_the_index_may_order_its_keys_any_way(self):
        (self.served / "index").write_bytes(index(("0.9.0", False), ("0.10.0", False), ("0.11.0", True), ("1.0.0-rc.1", False), reverse=True))
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(subprocess.run([self.temp / "home/.local/bin/crabx"], capture_output=True, text=True).stdout, "crabx 0.10.0\n")

    def test_every_curl_refuses_plaintext_and_old_tls(self):
        self.assertEqual(self.install().returncode, 0)
        calls = (self.temp / "curl.log").read_text().splitlines()
        self.assertEqual(len(calls), 2, calls)  # The index, then the archive.
        for call in calls:
            self.assertIn("--proto =https --tlsv1.2", call)

    def test_only_strict_semver_is_installed(self):
        for version in ("1.2.3-01", "1.2.3+a..b", ".", "..", "01.2.3", "1.02.3", "1.2", "1.2.3.4", "1.2.3-", "1.2.3+", "1.2.3-.a", "1.2.3-a.", "1.2.3-a..b", "v1.2.3", "1.2.3\n", "1.2.3 "):
            with self.subTest(version=version):
                result = self.install(CRABX_VERSION=version)
                self.assertEqual(result.returncode, 1)
                self.assertIn("invalid version", result.stderr)
        self.assertFalse((self.temp / "curl.log").exists(), "an invalid version reached the network")
        # Valid ones pass validation and reach the download, which fails because they are unreleased.
        for version in ("1.0.0", "1.2.3-0", "1.2.3-1a", "1.2.3-rc.1.x-y", "1.2.3+001", "1.2.3-rc.1+build-5.7"):
            with self.subTest(version=version):
                self.assertIn("may not be released yet", self.install(CRABX_VERSION=version).stderr)

    def test_crates_install_one_at_a_time_after_crabx(self):
        result = self.install("a", "b@1.2.3", CRABX_INSTALL="c  d\te", CRABX_INSTALL_DIR=str(self.temp / "dir"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.installs.read_text().splitlines(), ["install", "install a", "install b@1.2.3", "install c", "install d", "install e"])

    def test_failed_self_install_stops_before_installing_crates(self):
        self.serve_crabx("0.10.0", 'if [ "$#" -eq 1 ] && [ "$1" = install ]; then exit 2; fi\n')
        result = self.install("a")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("crabx install failed", result.stderr)
        self.assertEqual(list((self.temp / "home/.local/bin").glob("*")), [])
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_failed_version_probe_stops_before_self_install(self):
        self.serve_crabx("0.10.0", f'[ "$1" = --version ] || touch "{self.installs}"\necho probe-failed >&2\nexit 2\n')
        result = self.install()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("probe-failed", result.stderr)
        self.assertIn("crabx --version failed (exit 2)", result.stderr)
        self.assertFalse(self.installs.exists())
        self.assertFalse((self.temp / "home/.local/bin").exists())
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_the_first_failing_crate_is_named_and_stops_the_rest(self):
        result = self.install("a", "bad", "c", CRABX_INSTALL_DIR=str(self.temp / "dir"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("crabx install bad failed", result.stderr)
        self.assertEqual(self.installs.read_text().splitlines(), ["install", "install a", "install bad"])
        self.assertTrue((self.temp / "dir/crabx").exists())

    def test_a_crate_is_never_an_option_or_a_command(self):
        for spec in ("--build", "-x", "", "a b", "a;b", "$(id)", "a`id`", "a\nb", "1a", "a/b", "*"):
            with self.subTest(spec=spec):
                result = self.install("ok", spec)
                self.assertEqual(result.returncode, 1)
                self.assertIn("invalid crate", result.stderr)
        self.assertFalse((self.temp / "curl.log").exists(), "an invalid crate reached the network")
        # CRABX_INSTALL's words are never globbed into file names.
        (self.temp / "x").write_text("")
        result = self.install(CRABX_INSTALL="*", cwd=self.temp)
        self.assertIn("invalid crate '*'", result.stderr)

    def test_an_interruption_removes_every_staging_file_and_keeps_the_installed_binary(self):
        dir = self.temp / "dir"
        dir.mkdir()
        (dir / "crabx").write_text("old")
        # A binary tmp can't run is staged in the install directory, then made executable.
        self.serve_current_crabx("0.10.0", mode=0o644)
        for name, code in (("TERM", 143), ("INT", 130), ("HUP", 129)):
            with self.subTest(signal=name):
                self.fake("chmod", f'kill -{name} "$PPID"')
                result = self.install(CRABX_VERSION="0.10.0", CRABX_INSTALL_DIR=str(dir))
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual([p.name for p in dir.iterdir()], ["crabx"])
                self.assertEqual((dir / "crabx").read_text(), "old")
                self.assertEqual(list(self.tmp.iterdir()), [])

    def test_a_pinned_version_and_directory(self):
        version = "0.2.0"
        self.serve_current_crabx(version)
        dir = self.temp / "dir with spaces"
        result = self.install(CRABX_VERSION=version, CRABX_INSTALL_DIR=str(dir))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([path.name for path in dir.iterdir()], ["crabx"])
        self.assertEqual(subprocess.run([dir / "crabx"], capture_output=True, text=True).stdout, f"crabx {version}\n")
        self.assertEqual(self.installs.read_text().splitlines(), ["install"])

    def test_bootstrap_moves_to_the_install_directory_when_it_cannot_run_in_tmp(self):
        version = "0.2.0"
        tmp = self.tmp
        if mount := os.environ.get("CRABX_TEST_NOEXEC_DIR"):
            # Verify the mount really denies execution even with the execute bit set.
            scratch = tempfile.TemporaryDirectory(dir=mount)
            self.addCleanup(scratch.cleanup)
            tmp = Path(scratch.name)
            probe = tmp / "probe"
            probe.write_text("#!/bin/sh\nexit 0\n")
            probe.chmod(0o755)
            with self.assertRaises(PermissionError):
                subprocess.run([probe], check=True)
            probe.unlink()
            self.serve_current_crabx(version)
        else:
            self.serve_current_crabx(version, mode=0o644)
        dir = self.temp / "dest"
        result = self.install(CRABX_VERSION=version, CRABX_INSTALL_DIR=str(dir), BOOTSTRAP_ROOT=str(dir), TMPDIR=str(tmp))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"-o {tmp}/", (self.temp / "curl.log").read_text())
        self.assertEqual(self.installs.read_text().splitlines(), ["install"])
        self.assertEqual([path.name for path in dir.iterdir()], ["crabx"])
        self.assertEqual(list(tmp.iterdir()), [])

    def test_unreleased_binaries_and_bad_versions_fail(self):
        result = self.install(CRABX_VERSION="0.11.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("may not be released yet", result.stderr)
        self.assertIn("invalid version", self.install(CRABX_VERSION="1.0.0/../x").stderr)
        self.assertIn("invalid version", self.install(CRABX_VERSION="1.0.0\n2.0.0").stderr)

    def test_musl_and_old_glibc_fail(self):
        self.fake("getconf", "exit 1")
        self.assertIn("has none", self.install().stderr)
        self.fake("getconf", "echo glibc 2.17")
        self.assertIn("not glibc 2.17", self.install().stderr)
        self.assertFalse((self.temp / "home/.local/bin/crabx").exists())

    def test_targets(self):
        self.fake("getconf", "echo glibc 2.39")
        for system, machine, arm64, target in (
            ("Linux", "aarch64", 0, "aarch64-unknown-linux-gnu"),
            ("Darwin", "arm64", 0, "aarch64-apple-darwin"),
            # A shell under Rosetta still installs the native build.
            ("Darwin", "x86_64", 1, "aarch64-apple-darwin"),
        ):
            self.fake("uname", f'case $1 in -s) echo {system} ;; -m) echo {machine} ;; esac')
            self.fake("sysctl", f"echo {arm64}")
            self.assertIn(f"for {target}", self.install(CRABX_VERSION="0.10.0").stderr)
        self.fake("uname", "case $1 in -s) echo MINGW64_NT-10.0 ;; -m) echo x86_64 ;; esac")
        self.assertIn("install.ps1", self.install().stderr)

    def test_intel_macos_refuses_before_downloading(self):
        self.fake("uname", "case $1 in -s) echo Darwin ;; -m) echo x86_64 ;; esac")
        self.fake("sysctl", "exit 1")
        result = self.install()
        self.assertEqual(result.returncode, 1)
        self.assertIn("no prebuilt crabx for macOS x86_64; install it with `cargo install crabx`", result.stderr)
        self.assertFalse((self.temp / "curl.log").exists())


UNIX_INSTALL = "curl --proto '=https' --tlsv1.2 -fsSL https://crabx.kixel.me/install.sh | sh"
WINDOWS_INSTALL = """powershell -ExecutionPolicy Bypass -c "curl.exe --proto '=https' --tlsv1.2 -fsSL https://crabx.kixel.me/install.ps1 | Out-String | iex\""""


class PublishedCommands(unittest.TestCase):
    """The bootstrap commands, which run unverified code from the network, carry their hardening everywhere."""

    def test_readme_installers_and_nightly_checks_carry_the_commands(self):
        for path, command in (("README.md", UNIX_INSTALL), ("README.md", WINDOWS_INSTALL), ("install.sh", UNIX_INSTALL), ("install.ps1", WINDOWS_INSTALL), ("tests/deployed.sh", UNIX_INSTALL), (".github/workflows/e2e.yml", WINDOWS_INSTALL)):
            self.assertIn(command, (HERE / path).read_text(), path)

    def test_the_site_shows_the_commands_and_the_preview_names_none(self):
        html = (HERE / "site/index.html").read_text()
        text = unescape(re.sub(r"<[^>]+>", "", html))
        self.assertIn(UNIX_INSTALL, text)
        self.assertIn(WINDOWS_INSTALL, text)


CHECKS = HERE / ".github/workflows/release-checks.yml"


def jobs(workflow=WORKFLOW):
    """Each job's lines in a workflow, release.yml by default, by name."""
    text = workflow.read_text()
    body = text.split("\njobs:\n", 1)[1]
    return {match[1]: match[0] for match in re.finditer(r"(?ms)^  ([a-z-]+):\n.*?(?=^  [a-z-]+:\n|\Z)", body)}


class Workflow(unittest.TestCase):
    def test_npm_job_is_pinned(self):
        # Changing the one job that can publish to npm means changing this test too.
        self.assertEqual(jobs()["npm"], """  npm:
    needs: npm-plan
    if: ${{ !cancelled() && needs.npm-plan.result == 'success' && needs.npm-plan.outputs.publish == 'true' }}
    runs-on: ubuntu-24.04
    # Bounds the wait for npm install to resolve the version, which npm says takes a few minutes.
    timeout-minutes: 20
    environment: npm
    permissions:
      contents: read
      attestations: read
      id-token: write
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      # Trusted publishing needs npm 11.5.1 or later.
      - uses: actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce # v7.2.0
        with:
          node-version: '24'
      - name: Publish
        env:
          GH_TOKEN: ${{ github.token }}
          VERSION: ${{ needs.npm-plan.outputs.version }}
        run: python3 release.py publish "$VERSION"
""")

    def test_binaries_call_the_pipeline_crabx_init_pins(self):
        # GitHub can't resolve the pipeline's own ./ call to its build workflow through an
        # annotated tag, so the release pins the tag's commit, as every caller does.
        pin = re.search(r"\n    uses: (\S+@[0-9a-f]{40} # pipeline-v\S+)\n", (HERE / "src/binaries.yml").read_text())[1]
        self.assertIn(f"\n    uses: {pin}\n", jobs()["binaries"] + "\n")
        # The pin release.py compares this commit's pipeline files against.
        self.assertEqual(r.PIN.search(WORKFLOW.read_text())[0].strip(), f"uses: {pin}")
        # The README's two examples: the caller and the dry run.
        examples = re.findall(r"\n    uses: (kixel-ai/crabx/\S+@.*)\n", (HERE / "pipeline/README.md").read_text())
        self.assertEqual(examples, [pin, pin.replace("/crabx.yml@", "/crabx-dry-run.yml@")])

    def test_release_checks_gate_every_new_version(self):
        found = jobs()
        self.assertIn("    uses: ./.github/workflows/release-checks.yml\n", found["checks"])
        self.assertIn("    if: needs.plan.outputs.publish == 'true'\n", found["checks"])
        self.assertIn("    needs: [plan, checks, package]\n", found["crate"])
        self.assertNotIn("crabx-dry-run", WORKFLOW.read_text())
        # Every publishing job follows crate, which needs the checks: the pipeline's through binaries,
        # and npm's through binaries too, so a version whose checks failed never reaches either.
        self.assertIn("    needs: [plan, crate]\n", found["binaries"])
        self.assertIn("    needs: binaries\n", found["npm-plan"])
        self.assertIn("    needs: npm-plan\n", found["npm"])

    def test_binaries_backfill_only_after_a_successful_plan_on_main(self):
        # A failed plan skips crate, so crate's result alone would backfill after plan refused.
        self.assertIn(
            "    if: ${{ !cancelled() && github.ref == 'refs/heads/main' && needs.plan.result == 'success' && (needs.crate.result == 'success' || needs.crate.result == 'skipped') }}\n",
            jobs()["binaries"],
        )

    def test_checks_and_publishing_check_out_the_workflow_commit(self):
        # No job picks a ref at run time, so the commit the checks pass is the one crates.io publishes.
        for workflow, names in ((WORKFLOW, ("plan", "package", "crate")), (CHECKS, tuple(jobs(CHECKS)))):
            for name in names:
                job = jobs(workflow)[name]
                if "uses: ./.github/workflows/" in job:
                    continue
                self.assertIn("actions/checkout@", job, name)
                self.assertNotRegex(job, r"\n +ref:", name)

    def test_release_checks_upload_under_names_the_pipeline_never_reads(self):
        # crabx-build.yml names its jobs and artifacts with this prefix; test_pipeline.py pins that.
        checks = jobs(CHECKS)
        self.assertIn("      prefix: release-check\n", checks["build"])
        self.assertNotRegex(CHECKS.read_text(), r"(name|pattern): crabx-")
        head = CHECKS.read_text().split("\njobs:\n", 1)[0]
        self.assertIn("  workflow_dispatch:\n", head)
        self.assertIn("permissions:\n  contents: read\n", head)
        self.assertNotIn("permissions:", CHECKS.read_text().split("\njobs:\n", 1)[1])

    def test_publishing_rights_stay_in_their_jobs(self):
        found = jobs()
        self.assertEqual({name for name, job in found.items() if "id-token: write" in job}, {"crate", "binaries", "npm"})
        self.assertEqual({name for name, job in found.items() if "environment:" in job}, {"crate", "npm"})
        self.assertIn("environment: crates-io\n", found["crate"])
        # Build scripts run only where no OIDC credentials can be requested.
        self.assertIn("cargo package --locked", found["package"])
        self.assertNotIn("cargo package", found["crate"])
        self.assertIn("cargo publish --locked --no-verify", found["crate"])
        head = WORKFLOW.read_text().split("\njobs:\n", 1)[0]
        self.assertNotIn("pull_request", head)
        self.assertIn("permissions:\n  contents: read\n", head)

    def test_site_urls_are_deployed(self):
        # Every crabx.kixel.me URL outside quest/, and every file the page loads, names a file
        # the Pages job publishes: site/, which it copies whole, or a file it copies beside it.
        site = (HERE / ".github/workflows/site.yml").read_text()
        self.assertRegex(site, r"\n +cp -rL site _site\n")
        deployed = {p.relative_to(HERE / "site").as_posix() for p in (HERE / "site").rglob("*") if p.is_file()}
        for sources, dest in re.findall(r"(?m)^ +cp ([^\n]*) _site/(\S*)$", site):
            sources = sources.split()
            self.assertTrue(all((HERE / src).is_file() for src in sources), sources)
            deployed |= {dest} if dest else {Path(src).name for src in sources}
        tracked = subprocess.run(["git", "ls-files", "-z"], cwd=HERE, check=True, capture_output=True).stdout
        paths = [HERE / p for p in tracked.decode().split("\0") if p and not p.startswith("quest/")]
        text = "".join(p.read_bytes().decode(errors="ignore") for p in paths if p.is_file())
        urls = {u.rstrip(".") for u in re.findall(r"https://crabx\.kixel\.me/?([^\s\"'|<>)`#?]*)", text)}
        self.assertTrue({"install.sh", "install.ps1"} <= urls)
        for name in urls:
            self.assertIn(name or "index.html", deployed)
        page = (HERE / "site/index.html").read_text()
        refs = [ref for _, ref in re.findall(r"""(?:href|src)=(["'])(.*?)\1""", page)]
        refs += [u for css in (HERE / "site").glob("*.css") for u in re.findall(r"url\(\"?([^\")]+)", css.read_text())]
        for ref in refs:
            if "://" not in ref and not ref.startswith("#"):
                self.assertIn(ref, deployed)


if __name__ == "__main__":
    unittest.main()
