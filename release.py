"""Publish crabx to crates.io and npm from release.yml, pack its npm packages, and plan e2e.yml's nightly build."""

import importlib.util
import json
import math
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
# The licenses of everything in a release archive's binaries, beside them, as the pipeline names it.
NOTICES = "THIRD-PARTY-NOTICES.txt"
# npm's names for each release target, as the launcher maps them.
NPM_TARGETS = {
    "x86_64-unknown-linux-gnu": ("linux", "x64"),
    "aarch64-unknown-linux-gnu": ("linux", "arm64"),
    "x86_64-apple-darwin": ("darwin", "x64"),
    "aarch64-apple-darwin": ("darwin", "arm64"),
    "x86_64-pc-windows-msvc": ("win32", "x64"),
    "aarch64-pc-windows-msvc": ("win32", "arm64"),
}
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?")


def fetch(url, accept="*/*", timeout=60):
    """The response body, or None when the server has no such resource."""
    request = urllib.request.Request(url, headers={"User-Agent": f"crabx-release (github.com/{REPO})", "Accept": accept})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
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


def targets():
    """The pipeline's release targets and the GitHub runner that builds each."""
    spec = importlib.util.spec_from_file_location("pipeline", HERE / "pipeline/pipeline.py")
    pipeline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pipeline)
    if not set(NPM_TARGETS) <= {target for target, _ in pipeline.TARGETS}:
        raise ValueError("an npm package's target is missing from the pipeline")
    return pipeline.TARGETS


def bare_tags():
    """Every version the repository tags bare, as vX.Y.Z, rather than per crate."""
    out = subprocess.run(["git", "ls-remote", "--tags", f"https://github.com/{REPO}", "refs/tags/v*"], capture_output=True, text=True, check=True).stdout
    return {line.split()[1].removeprefix("refs/tags/v").removesuffix("^{}") for line in out.splitlines()}


def checkout_version():
    """The crabx version this checkout's Cargo.toml declares."""
    return tomllib.loads((HERE / "Cargo.toml").read_text())["package"]["version"]


def builds(version):
    """The pipeline's build of this commit's crabx on every target, as crabx-build.yml's matrix."""
    item = {"name": "crabx", "version": version, "sha": os.environ["GITHUB_SHA"], "path": "."}
    return {"include": [{**item, "target": target, "os": runner} for target, runner in targets()]}


def crate():
    """Decide whether this commit's crabx version is new to crates.io."""
    version = checkout_version()
    versions = published()
    # The pipeline releases a version under a bare vX.Y.Z tag naming its published commit
    # instead of crabx-vX.Y.Z, where npm and the installers would never find it. The
    # binaries job also backfills published versions, so check those too.
    clash = bare_tags() & (set(versions) | {version})
    if clash:
        raise SystemExit(f"bare tags {', '.join(f'v{v}' for v in sorted(clash))} name crabx versions, so the pipeline could release crabx under them; delete them")
    # Fail before publishing if the pipeline would not build one of the npm packages' targets.
    targets()
    if version in versions:
        output(publish="false")
        return
    output(publish="true")


def nightly():
    """What e2e.yml builds and runs: this commit's crabx on every target, and runs on all but musl, whatever crates.io holds."""
    version = checkout_version()
    everything = builds(version)
    # A musl crabx compiles every crate, which e2e.sh, run without a toolchain, refuses.
    runs = {"include": [build for build in everything["include"] if build["target"] in NPM_TARGETS]}
    output(version=version, builds=everything, e2e=runs)


# npm refuses the unscoped `crabx` as too similar to `rax`.
LAUNCHER_NAME = "@kixel/crabx"


def package_names():
    """Each npm package crabx publishes, in publish order: the launcher's dependencies first."""
    return [platform_name(target) for target in NPM_TARGETS] + [LAUNCHER_NAME]


def platform_name(target):
    platform, arch = NPM_TARGETS[target]
    return f"@kixel/crabx-{platform}-{arch}{'-gnu' if platform == 'linux' else ''}"


def missing(version):
    """The packages npm lacks at this version."""
    # npm publishes a version without its build metadata, so look it up that way.
    stored = version.split("+", 1)[0]
    return [name for name in package_names() if fetch(f"{NPM}/{name}/{stored}") is None]


# The Accept headers npm install asks for a package's versions with: the full document, as npm 11
# resolves a new dependency, and the abbreviated one, as it reads a lockfile and older npm resolves.
# The CDN caches each separately.
INSTALL_ACCEPTS = ("application/json", "application/vnd.npm.install-v1+json; q=1.0, application/json; q=0.8, */*")
# How long npm may take to serve a published version. It said "a few minutes" while crabx
# 0.2.0's packument took 76 seconds to list it.
SERVE_BOUND = 600
SERVE_POLL = 10


def unserved(version, deadline=math.inf):
    """The packages whose versions, in either form npm install fetches, lack version.

    Each request gets only the time left before deadline, a time.monotonic() value, and a
    package left unchecked at the deadline counts as unserved.
    """
    stored = version.split("+", 1)[0]

    def served(name, accept):
        timeout = min(60, deadline - time.monotonic())
        if timeout <= 0:
            return False
        body = fetch(f"{NPM}/{name.replace('/', '%2f')}", accept, timeout)
        return body is not None and stored in json.loads(body).get("versions", {})

    return [name for name in package_names() if not all(served(name, accept) for accept in INSTALL_ACCEPTS)]


def wait_served(version):
    """Return once npm install resolves every package at version, or fail after SERVE_BOUND seconds.

    The last poll starts at the bound, so a version npm lists by then passes; its requests get
    one more SERVE_POLL to answer.
    """
    deadline = time.monotonic() + SERVE_BOUND
    while names := unserved(version, deadline + SERVE_POLL):
        left = deadline - time.monotonic()
        if left <= 0:
            raise SystemExit(f"npm still lacks {', '.join(names)} at {version} after {SERVE_BOUND} seconds")
        time.sleep(min(SERVE_POLL, left))


def npm_plan():
    """Pick the newest stable crates.io version, whether npm install cannot yet resolve any of its packages, and whether it has `crabx install` to check."""
    version = newest_stable(published())
    has_install = tuple(int(part) for part in VERSION.fullmatch(version).group(1, 2, 3)) >= (0, 3, 1)
    # Unserved rather than missing, so a rerun during npm's propagation still runs the npm
    # job, which publishes nothing then and waits, before npm-check installs.
    output(version=version, publish="true" if unserved(version) else "false", install="true" if has_install else "false")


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
    """Copy the archive's crabx binary to destination/bin and its notices file, when it has one, to destination, refusing any other layout."""
    filename = "crabx.exe" if "windows" in target else "crabx"
    root = f"crabx-{target}-v{version}/"
    # Archives built before the pipeline carried notices hold only the binary.
    with tarfile.open(archive, "r:gz") as tar:
        files = [member for member in tar.getmembers() if member.isfile()]
        members = {member.name: member for member in files}
        if len(members) != len(files) or root + filename not in members or set(members) - {root + filename, root + NOTICES}:
            raise ValueError(f"{archive.name} holds {sorted(members)}, not {root + filename} and optionally {root + NOTICES}")
        (destination / "bin").mkdir(parents=True)
        for name, path in ((filename, destination / "bin" / filename), (NOTICES, destination / NOTICES)):
            if root + name in members:
                with tar.extractfile(members[root + name]) as source, open(path, "wb") as dest:
                    shutil.copyfileobj(source, dest)
    (destination / "bin" / filename).chmod(0o755)
    if (destination / NOTICES).exists():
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


def write(directory, data, files=("LICENSE",)):
    """Write the package's manifest and copy its files, readable by everyone wherever it installs."""
    (directory / "package.json").write_text(json.dumps(data, indent=2) + "\n")
    (directory / "package.json").chmod(0o644)
    for file in files:
        (directory / Path(file).name).write_bytes((HERE / file).read_bytes())
        (directory / Path(file).name).chmod(0o644)


def pack(version, archives, out):
    """Write each npm package for version into out, from the release archives in archives."""
    if not VERSION.fullmatch(version):
        raise ValueError(f"invalid version {version!r}")
    for target, (platform, arch) in NPM_TARGETS.items():
        name = platform_name(target)
        directory = out / name
        extract(archives / f"crabx-{target}-v{version}.tgz", target, version, directory)
        fields = {"os": [platform], "cpu": [arch]}
        if platform == "linux":
            fields["libc"] = ["glibc"]
        write(directory, manifest(name, version, f"The crabx binary for {target}", **fields, preferUnplugged=True))
    directory = out / LAUNCHER_NAME
    directory.mkdir()
    write(
        directory,
        manifest(
            LAUNCHER_NAME,
            version,
            "Run a Rust CLI from its author's release, without compiling",
            bin={"crabx": "crabx.js"},
            optionalDependencies={platform_name(target): version for target in NPM_TARGETS},
            engines={"node": ">=18"},
        ),
        ("LICENSE", "README.md", "npm/crabx.js"),
    )


def download(version, directory):
    """Download and verify the release archive of crabx at version for every npm target."""
    subprocess.run(
        ["gh", "release", "download", f"crabx-v{version}", "--repo", REPO, "--dir", str(directory), "--pattern", f"crabx-*-v{version}.tgz"],
        check=True,
    )
    for target in NPM_TARGETS:
        archive = directory / f"crabx-{target}-v{version}.tgz"
        if not archive.is_file():
            raise ValueError(f"crabx-v{version} has no {archive.name}")
        verify(archive, version)


def publish(version):
    """Publish each package npm lacks at version, the launcher last, then wait until npm install finds them all."""
    with tempfile.TemporaryDirectory() as temp:
        temp = Path(temp)
        download(version, temp / "archives")
        pack(version, temp / "archives", temp / "packages")
        for name in missing(version):
            # An absolute path, since npm reads a relative `a/b` as a GitHub repository.
            subprocess.run(["npm", "publish", str(temp.resolve() / "packages" / name)], check=True)
    # npm accepts a publish minutes before install can resolve it, so npm-check, the next
    # job, would fail on every new version.
    wait_served(version)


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
        case ["pack", version, archives, out]:
            pack(version, Path(archives), Path(out))
        case _:
            raise SystemExit("usage: release.py crate | nightly | npm-plan | publish VERSION | pack VERSION ARCHIVES OUT")


if __name__ == "__main__":
    main()
