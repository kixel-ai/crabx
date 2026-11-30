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


def archives(directory, version, notices=True):
    directory.mkdir(parents=True, exist_ok=True)
    for target in r.NPM_TARGETS:
        filename = "crabx.exe" if "windows" in target else "crabx"
        members = {f"crabx-{target}-v{version}/{filename}": target.encode()}
        if notices:
            members[f"crabx-{target}-v{version}/{r.NOTICES}"] = b"notices for " + target.encode()
        archive(directory / f"crabx-{target}-v{version}.tgz", members)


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

    def run_crate(self, versions, bare=frozenset()):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "out"
            env = {"GITHUB_OUTPUT": str(out), "GITHUB_SHA": "c" * 40}
            with patch.dict(os.environ, env), patch.object(r, "fetch", return_value=index(*versions)), patch.object(r, "bare_tags", return_value=bare):
                r.crate()
            return dict(line.split("=", 1) for line in out.read_text().splitlines())

    def test_crate_skips_a_published_version_even_yanked(self):
        version = r.checkout_version()
        self.assertEqual(self.run_crate([(version, True)]), {"publish": "false"})

    def test_crate_publishes_a_new_version(self):
        self.assertEqual(self.run_crate([("0.0.1", False)]), {"publish": "true"})

    def test_nightly_builds_every_target(self):
        with patch.dict(os.environ, {"GITHUB_SHA": "c" * 40}):
            builds = r.builds(r.checkout_version())["include"]
        self.assertEqual({b["target"] for b in builds}, {t for t, _ in r.targets()})
        self.assertLess(set(r.NPM_TARGETS), {b["target"] for b in builds})
        self.assertTrue(all(b["sha"] == "c" * 40 and b["path"] == "." and b["os"] for b in builds))
        # The build workflow reads these fields from each entry, as it does from the pipeline's.
        reads = set(re.findall(r"\bmatrix\.([a-z_]+)", (HERE / ".github/workflows/crabx-build.yml").read_text()))
        self.assertTrue(all(reads <= b.keys() for b in builds), reads)

    def test_nightly_builds_this_checkout_whatever_crates_io_holds(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "out"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(out), "GITHUB_SHA": "c" * 40}), patch.object(r, "fetch", side_effect=AssertionError("queried crates.io")):
                r.nightly()
                expected = r.builds(r.checkout_version())
            result = dict(line.split("=", 1) for line in out.read_text().splitlines())
        # e2e.yml reads these outputs: the version names the archive each e2e leg downloads.
        self.assertEqual(result["version"], r.checkout_version())
        self.assertEqual(json.loads(result["builds"]), expected)
        # Every e2e leg runs a build that crabx runs prebuilt binaries on.
        self.assertEqual({b["target"] for b in json.loads(result["e2e"])["include"]}, set(r.NPM_TARGETS))

    def test_crate_refuses_bare_tags_on_new_or_published_versions(self):
        # The pipeline would release under them, where npm and the installers never look.
        version = r.checkout_version()
        self.assertEqual(self.run_crate([("0.0.1", False)], {"9.9.9"})["publish"], "true")
        for bare in ({version}, {"0.0.1"}):
            with self.assertRaisesRegex(SystemExit, "delete them"):
                self.run_crate([("0.0.1", False)], bare)

    def run_npm_plan(self, lagging, newest="0.3.1"):
        """npm_plan's outputs when crates.io's newest is newest, npm has it for every package, and install resolves all but lagging."""

        def fetch(url, accept="*/*", timeout=60):
            if url == r.INDEX:
                return index(("0.1.0", False), (newest, False))
            name = url.removeprefix(f"{r.NPM}/").replace("%2f", "/")
            return json.dumps({"versions": {} if name in lagging else {newest: {}}}).encode()

        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "out"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(out)}), patch.object(r, "fetch", side_effect=fetch):
                r.npm_plan()
            return out.read_text()

    def test_npm_plan_publishes_until_npm_install_resolves_every_package(self):
        # A package npm lacks, or one it has but does not serve yet, needs the npm job, which waits.
        self.assertEqual(self.run_npm_plan({"@kixel/crabx-win32-arm64"}), "version=0.3.1\npublish=true\ninstall=true\n")
        self.assertEqual(self.run_npm_plan(set()), "version=0.3.1\npublish=false\ninstall=true\n")

    def test_npm_plan_checks_install_from_the_first_version_that_installs_crabx_by_name(self):
        self.assertEqual(self.run_npm_plan(set(), "0.3.0"), "version=0.3.0\npublish=false\ninstall=false\n")

    def test_missing_looks_up_the_version_npm_stores(self):
        # npm drops build metadata on publish, so 0.2.0+build-5 is stored as 0.2.0.
        with patch.object(r, "fetch", side_effect=lambda url: b"{}" if url.endswith("/0.2.0") else None):
            self.assertEqual(r.missing("0.2.0+build-5"), [])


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

    def wait(self, listed_after, latency=0):
        """Run wait_served("0.2.0+build-5"), where each package, in each form, lists 0.2.0 from its time in listed_after on, and each request takes latency seconds."""
        clock = self.clock = Clock()
        polls = []

        def fetch(url, accept="*/*", timeout=60):
            self.assertIn(accept, r.INSTALL_ACCEPTS)
            # The deadline bounds each request, as urlopen's timeout would cut it short.
            self.assertGreater(timeout, 0)
            self.assertLessEqual(clock.now + timeout, r.SERVE_BOUND + r.SERVE_POLL)
            clock.now += min(latency, timeout)
            if latency > timeout:
                raise TimeoutError("timed out")
            name = url.removeprefix(f"{r.NPM}/").replace("%2f", "/")
            polls.append(name)
            versions = {"0.1.0": {}}
            if clock.now >= listed_after.get((name, accept), listed_after.get(name, 0)):
                versions["0.2.0"] = {}
            return json.dumps({"name": name, "versions": versions}).encode()

        with patch.object(r, "time", clock), patch.object(r, "fetch", side_effect=fetch):
            r.wait_served("0.2.0+build-5")
        return clock.now, polls

    def test_returns_at_once_when_npm_serves_every_package(self):
        now, polls = self.wait({})
        self.assertEqual(now, 0)
        self.assertEqual(sorted(set(polls)), sorted(r.package_names()))

    def test_waits_until_every_package_is_served(self):
        self.assertEqual(self.wait({"@kixel/crabx": 25, "@kixel/crabx-win32-arm64": 5})[0], 30)

    def test_waits_for_each_form_npm_install_fetches(self):
        # The full and abbreviated documents are cached apart, so one can lag the other.
        for accept in r.INSTALL_ACCEPTS:
            self.assertEqual(self.wait({("@kixel/crabx-linux-x64-gnu", accept): 15})[0], 20)

    def test_fails_naming_the_packages_still_missing_at_the_bound(self):
        with self.assertRaisesRegex(SystemExit, r"^npm still lacks @kixel/crabx at 0.2.0\+build-5 after 600 seconds$"):
            self.wait({"@kixel/crabx": r.SERVE_BOUND + 1})

    def test_a_version_listed_in_the_last_interval_passes(self):
        # Polls fall at 590 and 600 seconds, so a version listed between them is seen at the bound.
        self.assertEqual(self.wait({"@kixel/crabx": r.SERVE_BOUND - 5})[0], r.SERVE_BOUND)

    def test_slow_requests_stay_within_the_bound(self):
        # A poll makes up to 14 requests, so slow ones would overrun the bound unless each gets
        # only what is left of it, plus the last poll's SERVE_POLL to answer.
        with self.assertRaisesRegex(SystemExit, r"^npm still lacks @kixel/crabx at 0.2.0\+build-5 after 600 seconds$"):
            self.wait({"@kixel/crabx": r.SERVE_BOUND + r.SERVE_POLL}, latency=6)
        self.assertLessEqual(self.clock.now, r.SERVE_BOUND + r.SERVE_POLL)
        # A request the deadline cuts short fails the wait as a registry error.
        with self.assertRaises(TimeoutError):
            self.wait({"@kixel/crabx": r.SERVE_BOUND + r.SERVE_POLL}, latency=59)
        self.assertEqual(self.clock.now, r.SERVE_BOUND + r.SERVE_POLL)

    def test_an_absent_package_is_unserved(self):
        with patch.object(r, "fetch", return_value=None):
            self.assertEqual(r.unserved("0.2.0"), r.package_names())


class Pack(unittest.TestCase):
    def test_packages_select_by_platform_and_carry_the_binary(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            archives(temp / "archives", "1.2.3")
            r.pack("1.2.3", temp / "archives", temp / "packages")
            main = json.loads((temp / "packages/@kixel/crabx/package.json").read_text())
            self.assertEqual(main["bin"], {"crabx": "crabx.js"})
            self.assertEqual(main["optionalDependencies"], {r.platform_name(t): "1.2.3" for t in r.NPM_TARGETS})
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
            # Releases from before the pipeline carried notices hold only the binary.
            archives(temp / "old", "1.0.0", notices=False)
            r.pack("1.0.0", temp / "old", temp / "old-packages")
            self.assertFalse((temp / "old-packages/@kixel/crabx-darwin-arm64" / r.NOTICES).exists())
            spec = importlib.util.spec_from_file_location("pipeline", HERE / "pipeline/pipeline.py")
            pipeline = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(pipeline)
            self.assertEqual(r.NOTICES, pipeline.NOTICES)

    def test_archive_with_another_layout_is_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            for members in (
                {"crabx-x86_64-apple-darwin-v1.0.0/crabx": b"", "crabx-x86_64-apple-darwin-v1.0.0/extra": b""},
                {"crabx-x86_64-apple-darwin-v1.0.0/THIRD-PARTY-NOTICES.txt": b""},
                {"crabx-x86_64-apple-darwin-v1.0.0/crabx": b"", "crabx-x86_64-apple-darwin-v1.0.0/LICENSE": b""},
                {"../crabx": b""},
                {"crabx-x86_64-apple-darwin-v1.0.1/crabx": b""},
            ):
                archive(temp / "a.tgz", members)
                with self.assertRaises(ValueError):
                    r.extract(temp / "a.tgz", "x86_64-apple-darwin", "1.0.0", temp / "out")

    def test_launcher_names_the_packages_release_publishes(self):
        script = f"const l = require({json.dumps(str(LAUNCHER))}); console.log(JSON.stringify(Object.fromEntries(Object.entries(l.TARGETS).map(([k, t]) => [t, l.packageName(...k.split(' '))]))))"
        names = json.loads(subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True).stdout)
        self.assertEqual(names, {target: r.platform_name(target) for target in r.NPM_TARGETS})

    def test_attestation_must_name_this_crate_and_version(self):
        def attested(crate, version):
            parameters = {"crate": crate, "version": version}
            out = [{"verificationResult": {"statement": {"predicate": {"buildDefinition": {"externalParameters": parameters}}}}}]
            return subprocess.CompletedProcess([], 0, json.dumps(out), "")

        with patch.object(r.subprocess, "run", return_value=attested("crabx", "1.0.0")) as run:
            r.verify(Path("crabx-x86_64-apple-darwin-v1.0.0.tgz"), "1.0.0")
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
                r.download("1.0.0", Path(temp))
        self.assertEqual(verify.call_count, len(r.NPM_TARGETS) - 1)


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
        self.package = self.root / r.platform_name(next(t for t, p in r.NPM_TARGETS.items() if p == (platform, arch)))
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
        self.serve_crabx("0.1.0", '[ "$#" -eq 0 ] || exit 1\necho crabx 0.1.0\n')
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
        for version in ("0.0.0", "1.2.3-0", "1.2.3-1a", "1.2.3-rc.1.x-y", "1.2.3+001", "1.2.3-rc.1+build-5.7"):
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

    def test_a_crabx_without_install_cannot_install_crates(self):
        result = self.install("a", CRABX_VERSION="0.1.0")
        self.assertIn("cannot install crates", result.stderr)
        self.assertFalse((self.temp / "curl.log").exists())

    def test_an_interruption_removes_every_staging_file_and_keeps_the_installed_binary(self):
        dir = self.temp / "dir"
        dir.mkdir()
        (dir / "crabx").write_text("old")
        for name, code in (("TERM", 143), ("INT", 130), ("HUP", 129)):
            with self.subTest(signal=name):
                # chmod runs once the binary is staged in the install directory.
                self.fake("chmod", f'kill -{name} "$PPID"')
                result = self.install(CRABX_VERSION="0.1.0", CRABX_INSTALL_DIR=str(dir))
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

    def test_pinned_0_1_0_self_installs_without_the_install_subcommand(self):
        dir = self.temp / "dir"
        result = self.install(CRABX_VERSION="0.1.0", CRABX_INSTALL_DIR=str(dir))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"add {dir} to PATH", result.stderr)
        self.assertEqual(subprocess.run([dir / "crabx"], capture_output=True, text=True).stdout, "crabx 0.1.0\n")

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
        for system, machine, target in (("Linux", "aarch64", "aarch64-unknown-linux-gnu"), ("Darwin", "x86_64", "x86_64-apple-darwin"), ("Darwin", "arm64", "aarch64-apple-darwin")):
            self.fake("uname", f'case $1 in -s) echo {system} ;; -m) echo {machine} ;; esac')
            self.fake("sysctl", "echo 0")
            self.assertIn(f"for {target}", self.install(CRABX_VERSION="0.10.0").stderr)
        # A shell under Rosetta still installs the native build.
        self.fake("sysctl", "echo 1")
        self.assertIn("for aarch64-apple-darwin", self.install(CRABX_VERSION="0.10.0").stderr)
        self.fake("uname", "case $1 in -s) echo MINGW64_NT-10.0 ;; -m) echo x86_64 ;; esac")
        self.assertIn("install.ps1", self.install().stderr)


UNIX_INSTALL = "curl --proto '=https' --tlsv1.2 -fsSL https://crabx.kixel.me/install.sh | sh"
WINDOWS_INSTALL = """powershell -ExecutionPolicy Bypass -c "curl.exe --proto '=https' --tlsv1.2 -fsSL https://crabx.kixel.me/install.ps1 | Out-String | iex\""""


class PublishedCommands(unittest.TestCase):
    """The bootstrap commands, which run unverified code from the network, carry their hardening everywhere."""

    def test_readme_installers_and_e2e_carry_the_commands(self):
        for path, command in (("README.md", UNIX_INSTALL), ("README.md", WINDOWS_INSTALL), ("install.sh", UNIX_INSTALL), ("install.ps1", WINDOWS_INSTALL), (".github/workflows/e2e.yml", UNIX_INSTALL), (".github/workflows/e2e.yml", WINDOWS_INSTALL)):
            self.assertIn(command, (HERE / path).read_text(), path)

    def test_the_site_shows_the_commands_and_the_preview_names_none(self):
        html = (HERE / "site/index.html").read_text()
        text = unescape(re.sub(r"<[^>]+>", "", html))
        self.assertIn(UNIX_INSTALL, text)
        self.assertIn(WINDOWS_INSTALL, text)
        # og.png no longer shows a command, so its alt text must not either.
        self.assertNotIn("curl", re.search(r'og:image:alt" content="([^"]*)"', html)[1])

    def test_no_unhardened_command_remains(self):
        for path in ("README.md", "site/index.html", ".github/workflows/e2e.yml", "install.sh", "install.ps1"):
            text = (HERE / path).read_text()
            self.assertNotIn("curl -fsSL", text, path)
            self.assertNotIn("irm ", text, path)


def jobs():
    """Each job's lines in release.yml, by name."""
    text = WORKFLOW.read_text()
    body = text.split("\njobs:\n", 1)[1]
    return {match[1]: match[0] for match in re.finditer(r"(?ms)^  ([a-z-]+):\n.*?(?=^  [a-z-]+:\n|\Z)", body)}


class Workflow(unittest.TestCase):
    def test_npm_job_is_pinned(self):
        # Changing the one job that can publish to npm means changing this test too.
        self.assertEqual(jobs()["npm"], """  npm:
    needs: npm-plan
    if: ${{ !cancelled() && needs.npm-plan.result == 'success' && needs.npm-plan.outputs.publish == 'true' }}
    runs-on: ubuntu-24.04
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
      - uses: actions/setup-node@949feb2413d6458794dcd2491c4babbbce0c15c1 # v7.1.0
        with:
          node-version: '24'
      - name: Publish
        env:
          GH_TOKEN: ${{ github.token }}
          VERSION: ${{ needs.npm-plan.outputs.version }}
        run: python3 release.py publish "$VERSION"
""")

    def test_npm_jobs_run_after_a_skipped_crate(self):
        # A retry skips crate once crates.io has the version; npm must still catch up.
        found = jobs()
        for name, needs in (("npm-plan", "binaries"), ("npm", "npm-plan")):
            self.assertIn(f"if: ${{{{ !cancelled() && needs.{needs}.result == 'success'", found[name], name)

    def test_binaries_call_the_pipeline_crabx_init_pins(self):
        # GitHub can't resolve the pipeline's own ./ call to its build workflow through an
        # annotated tag, so the release pins the tag's commit, as every caller does.
        pin = re.search(r"\n    uses: (\S+@[0-9a-f]{40} # pipeline-v\S+)\n", (HERE / "src/binaries.yml").read_text())[1]
        self.assertIn(f"\n    uses: {pin}\n", jobs()["binaries"] + "\n")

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
        self.assertEqual(text.count("raw.githubusercontent.com/" + "kixel-ai/crabx"), 0)
        # The retired domain serves nothing; the name is split so this file doesn't match itself.
        self.assertEqual(text.count("crabx.kixel" + ".ai"), 0)


if __name__ == "__main__":
    unittest.main()
