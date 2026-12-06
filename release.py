"""Publish crabx to crates.io and npm from release.yml, pack its npm packages, and plan release-checks.yml's build."""

import ast
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.error
import urllib.request

REPO = "kixel-ai/crabx"
# The reusable pipeline that builds and attests every release archive.
SIGNER = f"{REPO}/.github/workflows/crabx.yml"
# The ref every release run starts from. The signer check names only the pipeline's path,
# which a run dispatched from any branch also carries, and only a merge reaches main.
SOURCE_REF = "refs/heads/main"
INDEX = "https://index.crates.io/cr/ab/crabx"
NPM = "https://registry.npmjs.org"
HERE = Path(__file__).resolve().parent
WORKFLOW = HERE / ".github/workflows/release.yml"
# The reusable pipeline, for its release targets and the name of its archives' notices file.
_spec = importlib.util.spec_from_file_location("pipeline", HERE / "pipeline/pipeline.py")
pipeline = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pipeline)
NOTICES = pipeline.NOTICES
# The files that decide what the pinned pipeline builds. Release checks build with this checkout's,
# so a new version is planned only while they match the pin's, and the checks test what ships.
PIPELINE_FILES = ("pipeline/pipeline.py", "pipeline/requirements.txt", ".github/workflows/crabx-build.yml", ".github/workflows/crabx.yml", ".github/actions/crabx-archives/")
PIN = re.compile(r"\n    uses: kixel-ai/crabx/\.github/workflows/crabx\.yml@([0-9a-f]{40}) # pipeline-v\S+\n")
# npm's names for each release target, as the launcher maps them. npm publishing reads them, as
# every file it ships, from the version's own source commit; see Source.
NPM_TARGETS = {
    "x86_64-unknown-linux-gnu": ("linux", "x64"),
    "aarch64-unknown-linux-gnu": ("linux", "arm64"),
    "x86_64-apple-darwin": ("darwin", "x64"),
    "aarch64-apple-darwin": ("darwin", "arm64"),
    "x86_64-pc-windows-msvc": ("win32", "x64"),
    "aarch64-pc-windows-msvc": ("win32", "arm64"),
}
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?")


def fetch(url, accept="*/*"):
    """The response body, or None when the server has no such resource."""
    request = urllib.request.Request(url, headers={"User-Agent": f"crabx-release (github.com/{REPO})", "Accept": accept})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def published():
    """Every crabx version on crates.io, yanked included, mapped to whether it is yanked."""
    body = fetch(INDEX)
    if body is None:
        raise SystemExit("crabx is not on crates.io: publish its first version by hand, since trusted publishing cannot create a crate")
    versions = {}
    for line in body.decode().splitlines():
        entry = json.loads(line)
        versions[entry["vers"]] = entry["yanked"]
    return versions


def newest_stable(versions):
    """The highest version that is neither yanked nor a prerelease."""
    stable = []
    for version, yanked in versions.items():
        match = VERSION.fullmatch(version)
        if not match:
            raise ValueError(f"unparsable crates.io version {version!r}")
        if not yanked and not match[4]:
            stable.append((tuple(int(part) for part in match.group(1, 2, 3)), version))
    if not stable:
        raise SystemExit("crabx has no stable, unyanked version on crates.io")
    return max(stable)[1]


def output(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a") as file:
        for key, value in values.items():
            print(f"{key}={value if isinstance(value, str) else json.dumps(value, separators=(',', ':'))}", file=file)


def checkout_version():
    """The crabx version this checkout's Cargo.toml declares."""
    return tomllib.loads((HERE / "Cargo.toml").read_text())["package"]["version"]


def builds(version):
    """The pipeline's build of this commit's crabx on every target, as crabx-build.yml's matrix.

    The crate comes from the pipeline's dry-run discovery, so a manifest the pipeline won't find
    once published, such as one naming another repository, fails here before crates.io holds it."""
    item = {"name": "crabx", "version": version, "sha": os.environ["GITHUB_SHA"], "path": "."}
    with contextlib.chdir(HERE):
        found = pipeline.unpublished()
    if found != [item]:
        raise SystemExit(f"the pipeline's dry run plans {found}, not only {item}: Cargo.toml's package must name https://github.com/{REPO} as its repository and stay publishable")
    return {"include": [{**item, "target": target, "os": runner} for target, runner in pipeline.TARGETS]}


def git(*args):
    # Only stdout is captured, so a failing command's own message reaches the log.
    return subprocess.run(["git", *args], cwd=HERE, check=True, stdout=subprocess.PIPE).stdout


def unpinned():
    """The pin release.yml's binaries job calls, and the PIPELINE_FILES this commit changes from it."""
    pin = PIN.search(WORKFLOW.read_text())[1]
    git("fetch", "--quiet", "--no-tags", "origin", pin)
    return pin, git("diff", "--name-only", pin, "HEAD", "--", *PIPELINE_FILES).decode().splitlines()


def crate():
    """Decide whether this commit's crabx version is new to crates.io, refusing one the pinned pipeline would build differently than its checks."""
    if checkout_version() in published():
        output(publish="false")
        return
    pin, changed = unpinned()
    if changed:
        raise SystemExit(f"{', '.join(changed)} differ from the pinned pipeline {pin}, so the release checks would not test what binaries builds: pin a main commit carrying them in release.yml, src/binaries.yml, and pipeline/README.md, as pipeline/README.md's release flow says (tag it pipeline-v* last), before releasing")
    output(publish="true")


def nightly():
    """What release-checks.yml builds and runs: this commit's crabx on every target, and runs on all but musl, whatever crates.io holds."""
    version = checkout_version()
    everything = builds(version)
    # A musl crabx compiles every crate, which e2e.sh, run without a toolchain, refuses.
    runs = {"include": [build for build in everything["include"] if build["target"] in NPM_TARGETS]}
    output(version=version, builds=everything, e2e=runs)


def complete(version, archives):
    """Refuse a release check missing any target's archive: crabx builds on every one, so a build's skip record fails it too."""
    item = {"name": "crabx", "version": version}
    lacking = [target for target, _ in pipeline.TARGETS if not (archives / pipeline.asset(item, target)).is_file()]
    if lacking:
        raise SystemExit(f"no crabx {version} archive for {', '.join(lacking)}")


# npm refuses the unscoped `crabx` as too similar to `rax`.
LAUNCHER_NAME = "@kixel/crabx"


# The files the npm packages ship beside the binaries.
NPM_FILES = ("LICENSE", "README.md", "npm/crabx.js")


class Source:
    """The npm targets and NPM_FILES of the commit a version's packages come from."""

    def __init__(self, targets, files):
        self.targets = targets
        self.files = files

    @classmethod
    def checkout(cls):
        """This commit's, which release checks pack before its version is published."""
        return cls(NPM_TARGETS, {path: (HERE / path).read_bytes() for path in NPM_FILES})

    @classmethod
    def published(cls, version):
        """The published version's, from the commit crates.io records for it, which that version's release checks ran on.

        So a backfill ships what its checks packed, even after this checkout changes the target list.
        crates.io's record can't change, unlike the version's crabx-v tag, which names the same commit."""
        sha = pipeline.published("crabx", version, f"https://github.com/{REPO}")["sha"]
        git("fetch", "--quiet", "--no-tags", "origin", sha)
        files = {path: git("show", f"{sha}:{path}") for path in (*NPM_FILES, "release.py")}
        return cls(npm_targets(files.pop("release.py").decode()), files)


def npm_targets(code):
    """The NPM_TARGETS a release.py assigns, read without running it."""
    for node in ast.parse(code).body:
        if isinstance(node, ast.Assign) and [getattr(target, "id", None) for target in node.targets] == ["NPM_TARGETS"]:
            return ast.literal_eval(node.value)
    raise ValueError("release.py assigns no NPM_TARGETS")


def package_names(source):
    """Each npm package crabx publishes, in publish order: the launcher's dependencies first."""
    return [platform_name(source, target) for target in source.targets] + [LAUNCHER_NAME]


def platform_name(source, target):
    platform, arch = source.targets[target]
    return f"@kixel/crabx-{platform}-{arch}{'-gnu' if platform == 'linux' else ''}"


def missing(version, source):
    """The packages npm lacks at this version."""
    # npm publishes a version without its build metadata, so look it up that way.
    stored = version.split("+", 1)[0]
    return [name for name in package_names(source) if fetch(f"{NPM}/{name}/{stored}") is None]


# The Accept headers npm install asks for a package's versions with: the full document, as npm 11
# resolves a new dependency, and the abbreviated one, as it reads a lockfile and older npm resolves.
# The CDN caches each separately.
INSTALL_ACCEPTS = ("application/json", "application/vnd.npm.install-v1+json; q=1.0, application/json; q=0.8, */*")
SERVE_POLL = 10


def unserved(version, source):
    """The packages whose versions, in either form npm install fetches, lack version."""
    stored = version.split("+", 1)[0]

    def served(name, accept):
        body = fetch(f"{NPM}/{name.replace('/', '%2f')}", accept)
        return body is not None and stored in json.loads(body).get("versions", {})

    return [name for name in package_names(source) if not all(served(name, accept) for accept in INSTALL_ACCEPTS)]


def wait_served(version, source):
    """Return once npm install resolves every package at version; the npm job's timeout-minutes bounds the wait."""
    while unserved(version, source):
        time.sleep(SERVE_POLL)


def npm_plan():
    """Pick the newest stable crates.io version, and whether npm install cannot yet resolve any of its packages."""
    version = newest_stable(published())
    # Unserved rather than missing, so a rerun during npm's propagation still runs the npm
    # job, which publishes nothing then and waits, before npm-check installs.
    output(version=version, publish="true" if unserved(version, Source.published(version)) else "false")


def verify(archive, version):
    """Check the archive's attestation names the pipeline run from main, this repository, and this crabx version."""
    result = subprocess.run(
        ["gh", "attestation", "verify", str(archive), "--repo", REPO, "--signer-workflow", SIGNER, "--source-ref", SOURCE_REF, "--deny-self-hosted-runners", "--format", "json"],
        check=True,
        capture_output=True,
        text=True,
    )
    for attestation in json.loads(result.stdout):
        parameters = attestation["verificationResult"]["statement"]["predicate"]["buildDefinition"]["externalParameters"]
        if parameters.get("crate") == "crabx" and parameters.get("version") == version:
            return
    raise ValueError(f"{archive.name}'s attestations name another crate or version")


def extract(archive, target, version, destination):
    """Copy the archive's crabx binary to destination/bin and its notices file to destination, refusing any other layout."""
    filename = "crabx.exe" if "windows" in target else "crabx"
    root = f"crabx-{target}-v{version}/"
    with tarfile.open(archive, "r:gz") as tar:
        files = [member for member in tar.getmembers() if member.isfile()]
        members = {member.name: member for member in files}
        if len(members) != len(files) or set(members) != {root + filename, root + NOTICES}:
            raise ValueError(f"{archive.name} holds {sorted(members)}, not {root + filename} and {root + NOTICES}")
        (destination / "bin").mkdir(parents=True)
        for name, path in ((filename, destination / "bin" / filename), (NOTICES, destination / NOTICES)):
            with tar.extractfile(members[root + name]) as source, open(path, "wb") as dest:
                shutil.copyfileobj(source, dest)
    (destination / "bin" / filename).chmod(0o755)
    (destination / NOTICES).chmod(0o644)


def manifest(name, version, description, **fields):
    return {
        "name": name,
        "version": version,
        "description": description,
        "repository": {"type": "git", "url": f"git+https://github.com/{REPO}.git"},
        "homepage": "https://crabx.kixel.me",
        "license": "GPL-3.0-only",
        "publishConfig": {"access": "public"},
        **fields,
    }


def write(directory, data, source, files=("LICENSE",)):
    """Write the package's manifest and copy its files from source, readable by everyone wherever it installs."""
    (directory / "package.json").write_text(json.dumps(data, indent=2) + "\n")
    (directory / "package.json").chmod(0o644)
    for file in files:
        (directory / Path(file).name).write_bytes(source.files[file])
        (directory / Path(file).name).chmod(0o644)


def pack(version, archives, out, source):
    """Write each npm package for version into out, from the release archives in archives and the files in source."""
    if not VERSION.fullmatch(version):
        raise ValueError(f"invalid version {version!r}")
    for target, (platform, arch) in source.targets.items():
        name = platform_name(source, target)
        directory = out / name
        extract(archives / f"crabx-{target}-v{version}.tgz", target, version, directory)
        fields = {"os": [platform], "cpu": [arch]}
        if platform == "linux":
            fields["libc"] = ["glibc"]
        write(directory, manifest(name, version, f"The crabx binary for {target}", **fields, preferUnplugged=True), source)
    directory = out / LAUNCHER_NAME
    directory.mkdir()
    write(
        directory,
        manifest(
            LAUNCHER_NAME,
            version,
            "Run a Rust CLI from its author's release, without compiling",
            bin={"crabx": "crabx.js"},
            optionalDependencies={platform_name(source, target): version for target in source.targets},
            engines={"node": ">=18"},
        ),
        source,
        NPM_FILES,
    )


def download(version, directory, source):
    """Download and verify the release archive of crabx at version for every npm target."""
    subprocess.run(
        ["gh", "release", "download", f"crabx-v{version}", "--repo", REPO, "--dir", str(directory), "--pattern", f"crabx-*-v{version}.tgz"],
        check=True,
    )
    for target in source.targets:
        archive = directory / f"crabx-{target}-v{version}.tgz"
        if not archive.is_file():
            raise ValueError(f"crabx-v{version} has no {archive.name}")
        verify(archive, version)


def publish(version):
    """Publish each package npm lacks at version, the launcher last, then wait until npm install finds them all."""
    source = Source.published(version)
    with tempfile.TemporaryDirectory() as temp:
        temp = Path(temp)
        download(version, temp / "archives", source)
        pack(version, temp / "archives", temp / "packages", source)
        for name in missing(version, source):
            # An absolute path, since npm reads a relative `a/b` as a GitHub repository.
            subprocess.run(["npm", "publish", str(temp.resolve() / "packages" / name)], check=True)
    # npm accepts a publish minutes before install can resolve it, so npm-check, the next
    # job, would fail on every new version.
    wait_served(version, source)


def main():
    match sys.argv[1:]:
        case ["crate"]:
            crate()
        case ["nightly"]:
            nightly()
        case ["npm-plan"]:
            npm_plan()
        case ["publish", version]:
            publish(version)
        case ["complete", version, archives]:
            complete(version, Path(archives))
        case ["pack", version, archives, out]:
            pack(version, Path(archives), Path(out), Source.checkout())
        case _:
            raise SystemExit("usage: release.py crate | nightly | complete VERSION ARCHIVES | npm-plan | publish VERSION | pack VERSION ARCHIVES OUT")


if __name__ == "__main__":
    main()
