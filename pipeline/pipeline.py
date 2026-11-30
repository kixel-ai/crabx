"""Build crates.io releases and publish binstall-compatible archives."""

import datetime
import functools
import hashlib
import html.parser
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import threading
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import zipfile

TARGETS = [
    ("x86_64-unknown-linux-gnu", "ubuntu-24.04"),
    ("aarch64-unknown-linux-gnu", "ubuntu-24.04-arm"),
    ("x86_64-unknown-linux-musl", "ubuntu-24.04"),
    ("aarch64-unknown-linux-musl", "ubuntu-24.04-arm"),
    ("x86_64-apple-darwin", "macos-15"),
    ("aarch64-apple-darwin", "macos-15"),
    ("x86_64-pc-windows-msvc", "windows-latest"),
    ("aarch64-pc-windows-msvc", "windows-11-arm"),
]

# What the runner gives a step to reach its artifact, cache, OIDC, and step-output
# APIs. A crate's build script or proc-macro runs without them.
RUNNER_ENV = {
    "ACTIONS_RUNTIME_TOKEN", "ACTIONS_RUNTIME_URL", "ACTIONS_RESULTS_URL", "ACTIONS_CACHE_URL", "ACTIONS_CACHE_SERVICE_V2",
    "ACTIONS_ID_TOKEN_REQUEST_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_URL",
    "GITHUB_OUTPUT", "GITHUB_ENV", "GITHUB_PATH", "GITHUB_STATE", "GITHUB_STEP_SUMMARY",
}
# GitHub's largest release asset; no verified archive is staged past it.
MAX_ASSET = 2 * 1024**3
# The file beside each archive's binaries naming the licenses of everything compiled into them.
NOTICES = "THIRD-PARTY-NOTICES.txt"
# A package's root files and directories that hold its license texts, and those that hold its other
# notices, matched by uppercase name prefix.
LICENSE_TEXTS = ("LICENSE", "LICENCE", "COPYING")
LICENSE_FILES = LICENSE_TEXTS + ("NOTICE", "COPYRIGHT")
# Standard license texts, for a package that ships none, from SPDX's license list v3.29.0.
SPDX_TEXT = "https://raw.githubusercontent.com/spdx/license-list-data/31ba1a50e5397e00a304dbadc76531740e89ee48/text/"
# What a glibc source says to grant unlimited permission to link and distribute it, so its object needs no notice.
GLIBC_EXCEPTION = "unlimited permission to link the compiled version of this file with other programs, and to distribute those programs"
# A skipped target's record is shown in the release body, so it is small and single-line.
# GitHub caps a release body at 125000 characters.
MAX_SKIP_MESSAGES = 8
MAX_SKIP_MESSAGE = 300
MAX_SKIP_RECORD = 64 * 1024
MAX_BODY = 100_000
# The build step a skipped target runs after its build, which a dry run reads from the jobs API.
SKIPPED_STEP = "Target skipped"


def run(*args, cwd=None, env=None):
    return subprocess.check_output(args, cwd=cwd, env=env, text=True).strip()


def request(url, data=None, missing=False, method=None):
    headers = {"User-Agent": "crabx-release-pipeline (github.com/kixel-ai/crabx)"}
    if url.startswith("https://api.github.com/"):
        headers["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
        headers["Accept"] = "application/vnd.github+json"
    body = None if data is None else json.dumps(data).encode()
    if body is not None:
        headers["Content-Type"] = "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body, headers, method=method), timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if missing and error.code == 404:
            return None
        raise


def api(path, **kwargs):
    return request("https://api.github.com/repos/" + os.environ["GITHUB_REPOSITORY"] + "/" + path, **kwargs)


def safe(value):
    if not re.fullmatch(r"[A-Za-z0-9_.+-]+", value) or value in (".", ".."):
        raise ValueError(f"unsafe name: {value!r}")
    return value


def asset(item, target):
    return f"{safe(item['name'])}-{target}-v{safe(item['version'])}.tgz"


def skip_asset(item, target):
    """The record that takes an archive's place in a target's artifact when the crate rules the target out."""
    return asset(item, target).removesuffix(".tgz") + ".skip.json"


def artifact(item, target, prefix="crabx"):
    """Name both a target's build job and the artifact it uploads; a dry run's jobs take another prefix."""
    return f"{prefix}-{safe(item['name'])}@{safe(item['version'])}@{target}"


def targets(item):
    return item.get("targets", [t for t, _ in TARGETS])


def tag(item):
    # A crate's own tag must name its published commit. A bare version tag on another
    # commit belongs to another crate of the workspace, or to none, so the crate's own
    # tag is used instead.
    found = []
    for name in (f"{item['name']}-v{item['version']}", f"v{item['version']}"):
        ref = api("git/ref/tags/" + urllib.parse.quote(name, safe=""), missing=True)
        if ref is None:
            continue
        obj = ref["object"]
        seen = set()
        while obj["type"] == "tag":
            if obj["sha"] in seen:
                raise ValueError("cyclic annotated tag")
            seen.add(obj["sha"])
            obj = api("git/tags/" + obj["sha"])["object"]
        if obj["type"] != "commit" or obj["sha"] != item["sha"]:
            if name == f"v{item['version']}":
                continue
            raise ValueError(f"{name} does not point to published commit {item['sha']}")
        found.append(name)
    return found[0] if found else f"{item['name']}-v{item['version']}"


def same_repo(url, repo):
    return (url or "").removesuffix("/").removesuffix(".git").lower() == repo.lower()


def published(name, version, repo):
    # Stream the archive, never extract paths supplied by the registry.
    url = f"https://static.crates.io/crates/{name}/{name}-{version}.crate"
    req = urllib.request.Request(url, headers={"User-Agent": "crabx-release-pipeline"})
    wanted = {f"{name}-{version}/Cargo.toml", f"{name}-{version}/.cargo_vcs_info.json"}
    files = {}
    implicit_bin = False
    with urllib.request.urlopen(req, timeout=60) as response, tarfile.open(fileobj=response, mode="r|gz") as archive:
        for member in archive:
            relative = member.name.removeprefix(f"{name}-{version}/")
            if member.isfile() and (relative == "src/main.rs" or (relative.startswith("src/bin/") and (relative.count("/") == 2 and relative.endswith(".rs") or relative.count("/") == 3 and relative.endswith("/main.rs")))):
                implicit_bin = True
            if member.name in wanted:
                if not member.isfile() or member.name in files:
                    raise ValueError("invalid or duplicate crate metadata")
                files[member.name] = archive.extractfile(member).read()
    manifest = tomllib.loads(files[f"{name}-{version}/Cargo.toml"].decode())
    if not manifest.get("bin") and implicit_bin and manifest["package"].get("autobins", True):
        manifest["bin"] = [{"name": name}]
    # Only a release of this repository's binaries needs its published source.
    if not manifest.get("bin"):
        return None
    if not same_repo(manifest["package"].get("repository"), repo):
        print(f"{name}@{version}: its published manifest names another repository", file=sys.stderr)
        return None
    if f"{name}-{version}/.cargo_vcs_info.json" not in files:
        raise ValueError(f"{name}@{version}: published without its git commit; yank it to skip it")
    vcs = json.loads(files[f"{name}-{version}/.cargo_vcs_info.json"])
    if vcs["git"].get("dirty", False) or not re.fullmatch(r"[0-9a-f]{40}", vcs["git"]["sha1"]):
        raise ValueError(f"{name}@{version}: dirty or invalid published commit; yank it to skip it")
    path = PurePosixPath(vcs.get("path_in_vcs", ""))
    if path.is_absolute() or ".." in path.parts or "\\" in str(path):
        raise ValueError("invalid published crate path")
    if manifest["package"]["name"] != name or manifest["package"]["version"] != version:
        raise ValueError("registry archive identity mismatch")
    return {"name": safe(name), "version": safe(version), "sha": vcs["git"]["sha1"], "path": str(path)}


def releasable(package):
    """Whether a manifest's package is one crates.io could hold, as discovery looks it up."""
    publish = package.get("publish")
    # Workspace inheritance is a table until Cargo resolves the manifest.
    if publish is False or (isinstance(publish, list) and "crates-io" not in publish):
        return False
    # A name crates.io cannot hold, such as a template's, is no release to look up.
    return bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", package.get("name", "")))


def manifests():
    """Every tracked Cargo.toml, unquoted, as Git would otherwise escape a non-ASCII path."""
    return [path for path in run("git", "ls-files", "-z", "**/Cargo.toml", "Cargo.toml").split("\0") if path]


def discover():
    workflow = os.environ["CALLER_WORKFLOW"].split("/.github/", 1)[1].split("@", 1)[0]
    added = run("git", "log", "--follow", "--diff-filter=A", "--format=%cI", "--", ".github/" + workflow).splitlines()
    if not added:
        raise ValueError("cannot find when caller workflow was added")
    since = datetime.datetime.fromisoformat(added[-1])
    names = set()
    for path in manifests():
        package = tomllib.loads(Path(path).read_text()).get("package", {})
        if releasable(package):
            names.add(package["name"])
    items = []
    repo = "https://github.com/" + os.environ["GITHUB_REPOSITORY"]
    for name in sorted(names):
        info = request(f"https://crates.io/api/v1/crates/{name}", missing=True)
        if info is None or not same_repo(info["crate"].get("repository"), repo):
            print(f"{name}: no crates.io crate names {repo} as its repository", file=sys.stderr)
            continue
        for version in info["versions"]:
            if version["yanked"] or datetime.datetime.fromisoformat(version["created_at"]) < since:
                continue
            item = published(name, safe(version["num"]), repo)
            if item is None:
                continue
            item["tag"] = tag(item)
            release = api("releases/tags/" + urllib.parse.quote(item["tag"], safe=""), missing=True)
            item["targets"] = [target for target, _ in TARGETS]
            if release is not None:
                assets = run("gh", "api", "--paginate", f"repos/{os.environ['GITHUB_REPOSITORY']}/releases/{release['id']}/assets", "--jq", ".[].name").splitlines()
                # A target the release lists as ruled out has no archive to fill.
                ruled_out = skipped_targets(release, item)
                item["targets"] = [target for target, _ in TARGETS if asset(item, target) not in assets and target not in ruled_out]
                if not item["targets"]:
                    continue
            items.append(item)
    return items


def unpublished():
    """Plan this commit's binary crates at their manifest versions, as discovery would find them once published."""
    repo = "https://github.com/" + os.environ["GITHUB_REPOSITORY"]
    root = Path.cwd().resolve()
    tracked = {(root / path).resolve() for path in manifests()}
    env = {key: value for key, value in os.environ.items() if key not in RUNNER_ENV}
    seen = set()
    items = []
    for manifest in sorted(tracked):
        # A workspace's metadata lists every member, so one call covers its tracked manifests.
        if manifest in seen or not releasable(tomllib.loads(manifest.read_text()).get("package", {})):
            continue
        # Cargo resolves inherited fields, such as `version.workspace = true`, without building anything.
        cargo = subprocess.run(["cargo", "metadata", "--no-deps", "--format-version=1", "--manifest-path", str(manifest)], cwd=manifest.parent, env=env, capture_output=True, text=True)
        sys.stderr.write(cargo.stderr)
        # Cargo can't publish a fixture inside a workspace that doesn't list it either. Any other
        # failure could drop a crate from the gate, so it fails the plan.
        if cargo.returncode and "believes it's in a workspace when it's not" in cargo.stderr:
            continue
        cargo.check_returncode()
        metadata = json.loads(cargo.stdout)
        for package in metadata["packages"]:
            path = Path(package["manifest_path"]).resolve()
            if path in seen or path not in tracked:
                continue
            seen.add(path)
            # Cargo reports `publish = false` as an empty registry list, and no list as null.
            if (package["publish"] is not None and "crates-io" not in package["publish"]) or not any("bin" in t["kind"] for t in package["targets"]):
                continue
            if not same_repo(package.get("repository"), repo):
                print(f"{package['name']}: its manifest does not name {repo} as its repository", file=sys.stderr)
                continue
            items.append({"name": safe(package["name"]), "version": safe(package["version"]), "sha": os.environ["GITHUB_SHA"], "path": path.parent.relative_to(root).as_posix()})
    if not items:
        raise ValueError(f"no tracked binary crate names {repo} as its repository, so a dry run has nothing to build")
    return items


# A call of rustc's `compile_error!`, as its diagnostic highlights it.
COMPILE_ERROR = re.compile(r"(?:(?:::)?(?:std|core)::)?compile_error!\s*[(\[{]")


def highlighted(span):
    """The source text a diagnostic span highlights, possibly over several lines."""
    lines = span["text"]
    parts = [line["text"] for line in lines]
    parts[-1] = parts[-1][: lines[-1]["highlight_end"] - 1]
    parts[0] = parts[0][lines[0]["highlight_start"] - 1 :]
    return "\n".join(parts)


def rules_out(message, root, package_dir):
    """Whether a diagnostic is the message of a valid `compile_error!` call in the package's own source."""
    spans = message["spans"]
    # A valid call carries no error code, label, or note. rustc highlights a malformed call's
    # argument instead of the call, except `compile_error!()` and a second argument, whose
    # message below stands in for them.
    if len(spans) != 1 or not spans[0]["is_primary"] or message["children"] or message["code"] or message["message"] == "compile_error! takes 1 argument":
        return False
    if not COMPILE_ERROR.match(highlighted(spans[0])):
        return False

    def own(file):
        # A path relative to the workspace root, or absolute, as rustc reports it. A package nested
        # in the crate's directory, such as an internal path dependency, is not the crate itself.
        path = Path(os.path.normpath(os.path.join(root, file)))
        return path.is_relative_to(package_dir) and not any((parent / "Cargo.toml").is_file() for parent in path.parents if parent.is_relative_to(package_dir) and parent != package_dir)

    # The call and every macro it expands from must be the package's own, so a dependency's
    # macro or `#[derive]` calling `compile_error!` on the crate's behalf does not qualify.
    span = spans[0]
    while span:
        expansion = span["expansion"]
        if not own(span["file_name"]) or (expansion and (expansion["def_site_span"] is None or not own(expansion["def_site_span"]["file_name"]))):
            return False
        span = expansion["span"] if expansion else None
    return True


def skipped(stdout, stderr, name, package_id, root, package_dir):
    """The `compile_error!` messages that rule a failed build's target out, or None when anything else went wrong."""
    root, package_dir = os.path.normpath(root), Path(os.path.normpath(package_dir))
    messages = []
    finished = []
    try:
        for line in stdout:
            event = json.loads(line)
            if event["reason"] == "build-finished":
                finished.append(event["success"])
            elif event["reason"] == "compiler-message" and event["message"]["level"].startswith("error"):
                message = event["message"]
                # Every error must be the crate's own `compile_error!`, or rustc's summary of it. A
                # build script is built for the runner, so its cfg says nothing about the target.
                if event["package_id"] != package_id or "custom-build" in event["target"]["kind"]:
                    return None
                if rules_out(message, root, package_dir):
                    messages.append(message["message"])
                elif not message["message"].startswith("aborting due to"):
                    return None
    except (ValueError, KeyError, TypeError, IndexError):
        return None
    if finished != [False] or not messages:
        return None
    # A failure with no diagnostic, such as a build script, a linker, a resolver, or a crashed
    # rustc, shows only in Cargo's output. The sole error it may show is this package failing.
    # Cargo's cause block, as when rustc was killed after reporting; a warning may only mention it.
    if "Caused by:" in stderr.splitlines():
        return None
    failed = re.compile(rf"error: could not compile `{re.escape(name)}` \([^)]*\) due to \d+ previous errors?(; \d+ warnings? emitted)?")
    if any(line.startswith("error") and not failed.fullmatch(line) for line in stderr.splitlines()):
        return None
    return list(dict.fromkeys(messages))


def one_line(message):
    """A compile_error! message as a skip record holds it: on one line and bounded."""
    # A control, format, or non-ASCII space character would fail the record's own check.
    message = " ".join("".join(c if c.isprintable() else " " for c in message).split()) or "(no message)"
    return message if len(message) <= MAX_SKIP_MESSAGE else message[: MAX_SKIP_MESSAGE - 1] + "…"


def skip_record(item, target, messages):
    return {"crate": item["name"], "version": item["version"], "target": target, "messages": [one_line(m) for m in messages[:MAX_SKIP_MESSAGES]]}


def valid_skip(record, item=None, target=None):
    """Check a skip record from a build job or a release body, which are untrusted."""
    if not isinstance(record, dict) or set(record) != {"crate", "version", "target", "messages"}:
        return False
    messages = record["messages"]
    return (
        all(isinstance(record[key], str) and re.fullmatch(r"[A-Za-z0-9_.+-]+", record[key]) for key in ("crate", "version", "target"))
        and record["target"] in [t for t, _ in TARGETS]
        and (item is None or (record["crate"], record["version"], record["target"]) == (item["name"], item["version"], target))
        and isinstance(messages, list)
        and 1 <= len(messages) <= MAX_SKIP_MESSAGES
        and all(isinstance(m, str) and 0 < len(m) <= MAX_SKIP_MESSAGE and m.isprintable() for m in messages)
    )


def code_span(text):
    ticks = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    return f"{ticks} {text} {ticks}"


def skip_section(records):
    """The release body section that lists skipped targets, whose JSON is all that discovery trusts."""
    data = json.dumps({"skipped": records}, separators=(",", ":")).replace("<", "\\u003c").replace(">", "\\u003e")
    lines = [
        f"<!-- crabx:skipped {data} -->",
        "### Skipped targets",
        "",
        "These crates rule a target out with their own `compile_error!`, so it has no prebuilt archive. A user on it compiles the crate from crates.io and sees the message.",
        "",
    ]
    lines += [f"- {code_span(r['crate'] + '@' + r['version'])} on {code_span(r['target'])}: {'; '.join(code_span(m) for m in r['messages'])}" for r in records]
    return lines + ["<!-- /crabx:skipped -->"]


def split_body(body, tag):
    """A release body without its skipped-targets section, and that section's records."""
    lines = re.split(r"\r?\n", body or "")
    begins = [i for i, line in enumerate(lines) if line.startswith("<!-- crabx:skipped ")]
    ends = [i for i, line in enumerate(lines) if line.strip() == "<!-- /crabx:skipped -->"]
    if not begins and not ends:
        return lines, []
    fix = f"release {tag}'s body has a malformed crabx:skipped section; delete that section from the release and rerun the pipeline"
    if len(begins) != 1 or len(ends) != 1 or begins[0] > ends[0]:
        raise ValueError(fix)
    try:
        records = json.loads(lines[begins[0]].strip().removeprefix("<!-- crabx:skipped ").removesuffix(" -->"))["skipped"]
    except (ValueError, KeyError, TypeError):
        raise ValueError(fix) from None
    if not isinstance(records, list) or not all(valid_skip(r) for r in records):
        raise ValueError(fix)
    return lines[: begins[0]] + lines[ends[0] + 1 :], records


def crate_records(records, item):
    """The records of the crate's version, by target."""
    return {r["target"]: r for r in records if (r["crate"], r["version"]) == (item["name"], item["version"])}


def skipped_targets(release, item):
    """The targets a release lists as ruled out for the crate's version."""
    if release is None:
        return set()
    return set(crate_records(split_body(release.get("body"), item["tag"])[1], item))


def with_skips(body, item, skips, published):
    """BODY with the crate's records brought up to date, or None when they already are.

    SKIPS are the targets this run skipped and PUBLISHED the assets its release holds, whose targets need no record."""
    kept, records = split_body(body, item["tag"])
    mine = crate_records(records, item)
    mine.update({t: skip_record(item, t, m) for t, m in skips.items()})
    # Only this crate's records change; the rest of the body and other crates' records stay.
    updated = [r for r in records if r["target"] not in mine or (r["crate"], r["version"]) != (item["name"], item["version"])]
    updated += [mine[t] for t, _ in TARGETS if t in mine and asset(item, t) not in published]
    if updated == records:
        return None
    text = "\n".join(kept).rstrip("\n")
    if updated:
        text += ("\n\n" if text else "") + "\n".join(skip_section(updated))
    if len(text) > MAX_BODY:
        raise ValueError(f"release {item['tag']}'s body would pass {MAX_BODY} characters with its skipped targets")
    return text


def read_skipped(path=Path("skipped.json")):
    """The targets this run's artifacts record as skipped, written by `collect`."""
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def cargo(args, cwd, env):
    """Run Cargo, echoing its output as it arrives, so a build that hangs still leaves its log."""
    err = []
    with subprocess.Popen(args, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace") as process:

        def drain():
            for line in process.stderr:
                sys.stderr.write(line)
                err.append(line)

        thread = threading.Thread(target=drain)
        thread.start()
        out = []
        for line in process.stdout:
            out.append(line)
            try:
                event = json.loads(line)
                if event["reason"] == "compiler-message" and event["message"]["rendered"]:
                    sys.stderr.write(event["message"]["rendered"])
            except (ValueError, KeyError, TypeError):
                pass
        thread.join()
        code = process.wait()
    return code, out, "".join(err)


# Each build runs Cargo through cargo-auditable, which embeds the binaries' dependency list for
# `cargo audit bin`. Its pinned release has no attestations, so each runner's asset is checked
# against the SHA-256 its sha256.sum listed when pinned.
AUDITABLE_VERSION = "0.7.8"
AUDITABLE = {
    ("Linux", "X64"): ("x86_64-unknown-linux-musl.tar.xz", "6de0005fc0d414551da45d679bca258565d521ff8ee51c9da10ceed6b957a033"),
    ("Linux", "ARM64"): ("aarch64-unknown-linux-musl.tar.xz", "3a84e9242f1309e519e7eeb941e08c7857ca62ce663913c222a73481120461a5"),
    ("macOS", "ARM64"): ("aarch64-apple-darwin.tar.xz", "1bbebe331e6e3f97e9dbfdf9394b2604c725b80aafa66c5c991b89478f92f3c7"),
    ("Windows", "X64"): ("x86_64-pc-windows-msvc.zip", "c6c104a0f9d9ca84d907eff894a07ac8d21072fd30b243b989849548da46904f"),
    ("Windows", "ARM64"): ("aarch64-pc-windows-msvc.zip", "ad556313642a13e4f883b86f137299873f304fbd0bcfe25daee3860c25b3193d"),
}


def install_auditable(runner_os, arch, directory):
    """Download this runner's pinned cargo-auditable into directory, failing on any other digest."""
    if (runner_os, arch) not in AUDITABLE:
        raise ValueError(f"no pinned cargo-auditable for {runner_os} {arch}")
    name, digest = AUDITABLE[runner_os, arch]
    url = f"https://github.com/rust-secure-code/cargo-auditable/releases/download/v{AUDITABLE_VERSION}/cargo-auditable-{name}"
    with urllib.request.urlopen(url) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"cargo-auditable-{name} does not match its pinned SHA-256")
    if name.endswith(".zip"):
        binary = zipfile.ZipFile(io.BytesIO(data)).read("cargo-auditable.exe")
        path = directory / "cargo-auditable.exe"
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as archive:
            binary = archive.extractfile(f"cargo-auditable-{name.removesuffix('.tar.xz')}/cargo-auditable").read()
        path = directory / "cargo-auditable"
    directory.mkdir(parents=True, exist_ok=True)
    path.write_bytes(binary)
    path.chmod(0o755)


def build(item, target):
    """Build and archive the crate for a target, or record that its own `compile_error!` rules the target out; returns whether it did."""
    safe(item["name"])
    safe(item["version"])
    manifest = str((Path("source") / item["path"] / "Cargo.toml").resolve())
    env = {key: value for key, value in os.environ.items() if key not in RUNNER_ENV}
    metadata = json.loads(run("cargo", "metadata", "--locked", "--no-deps", "--format-version=1", "--manifest-path", manifest, cwd=str(Path(manifest).parent), env=env))
    packages = [p for p in metadata["packages"] if p["name"] == item["name"] and p["version"] == item["version"]]
    if len(packages) != 1:
        raise ValueError("published crate does not match checked-out commit")
    bins = [safe(t["name"]) for t in packages[0]["targets"] if "bin" in t["kind"]]
    if not bins:
        raise ValueError("crate has no binaries")
    # cargo-auditable runs `cargo zigbuild` or `cargo build` with itself as the rustc wrapper, which
    # cargo-zigbuild's own Cargo inherits.
    command = ["cargo", "auditable", "zigbuild" if "linux" in target else "build"]
    build_target = target + ".2.28" if target.endswith("-linux-gnu") else target
    # A workspace root's manifest would otherwise build its default members. Keeping going reports
    # every failing target, so whether the crate's `compile_error!` stands alone doesn't depend on
    # which target Cargo scheduled first.
    command += ["--locked", "--release", "--package", f"{item['name']}@{item['version']}", "--bins", "--all-features", "--keep-going", "--color=never", "--message-format=json-diagnostic-rendered-ansi", "--manifest-path", manifest, "--target", build_target]
    code, stdout, stderr = cargo(command, str(Path(manifest).parent), env)
    out = Path("archives")
    out.mkdir(exist_ok=True)
    if code:
        messages = skipped(stdout, stderr, item["name"], packages[0]["id"], metadata["workspace_root"], Path(packages[0]["manifest_path"]).parent)
        if messages is None:
            raise subprocess.CalledProcessError(code, command)
        record = skip_record(item, target, messages)
        print(f"{item['name']}@{item['version']} rules out {target} with compile_error!, so it is skipped: {'; '.join(record['messages'])}", file=sys.stderr)
        (out / skip_asset(item, target)).write_text(json.dumps(record))
        return True
    release = Path(metadata["target_directory"]) / target / "release"
    files = [binary + (".exe" if "windows" in target else "") for binary in bins]
    # A crate's build script or Cargo config can link a musl build dynamically, which then
    # runs only where musl's loader is installed.
    if target.endswith("-linux-musl"):
        for filename in files:
            if interpreter(release / filename, target):
                raise ValueError(f"{filename} for {target} links dynamically; a musl build must be static, so drop whatever links it dynamically")
    text = notices(item, target, manifest, env).encode()
    root = asset(item, target).removesuffix(".tgz")
    with tarfile.open(out / asset(item, target), "w:gz") as archive:
        for filename in files:
            archive.add(release / filename, arcname=root + "/" + filename)
        info = tarfile.TarInfo(root + "/" + NOTICES)
        info.size, info.mode, info.mtime = len(text), 0o644, int(datetime.datetime.now().timestamp())
        archive.addfile(info, io.BytesIO(text))
    return False


def notices(item, target, manifest, env):
    """The notices file for target's binaries: every package linked into them, the standard library, and libc."""
    cwd = str(Path(manifest).parent)
    # The resolve the build used, with the target's dependencies and every feature. Features unify
    # across the workspace here, so a package only another member's features enable is listed too.
    metadata = json.loads(run("cargo", "metadata", "--locked", "--all-features", "--format-version=1", "--filter-platform", target, "--manifest-path", manifest, cwd=cwd, env=env))
    sections = [f"Licenses and notices for {item['name']} {item['version']}'s binaries for {target}: the crate, each package\ncompiled into them, Rust's standard library, and the C library code they link statically.\n"]
    sections += [package_notice(package) for package in linked(metadata, item)]
    sections.append(stdlib_notice(Path(run("rustc", "--print", "sysroot", cwd=cwd, env=env))))
    if "linux" in target:
        sections.append(libc_notice(target, *zig(env)))
    return "\n".join(section for section in sections if section)


def linked(metadata, item):
    """The crate's package and each package its binaries link: normal dependencies, never build dependencies or proc-macros."""
    packages = {package["id"]: package for package in metadata["packages"]}
    roots = [id for id in metadata["workspace_members"] if packages[id]["name"] == item["name"] and packages[id]["version"] == item["version"]]
    if len(roots) != 1:
        raise ValueError("published crate does not match checked-out commit")
    # --filter-platform has already dropped dependencies of other targets.
    deps = {node["id"]: [dep["pkg"] for dep in node["deps"] if any(kind["kind"] is None for kind in dep["dep_kinds"])] for node in metadata["resolve"]["nodes"]}
    # A proc-macro runs in the compiler, so neither it nor its dependencies link, though the
    # crate itself may export one beside its binaries.
    proc_macro = {id for id, package in packages.items() if any("proc-macro" in t["kind"] for t in package["targets"])}
    seen, queue = set(), list(roots)
    while queue:
        id = queue.pop()
        if id not in seen:
            seen.add(id)
            queue += [dep for dep in deps[id] if dep not in proc_macro]
    return sorted((packages[id] for id in seen), key=lambda package: (package["name"], package["version"]))


def package_notice(package):
    """A package's license expression and the license and notice files it ships, plus its licenses' standard texts if none is a license."""
    name = f"{package['name']} {package['version']}"
    if not package.get("license") and not package.get("license_file"):
        raise ValueError(f"{name} declares neither license nor license-file, so its binaries can't carry its notices")
    root = Path(package["manifest_path"]).parent
    # Root files and directories, such as a REUSE LICENSES/ or a LICENSE-THIRD-PARTY/, by their path in the package.
    files = {}
    for entry in root.iterdir():
        if entry.name.upper().startswith(LICENSE_FILES):
            for path in [entry] if entry.is_file() else sorted(entry.rglob("*")):
                if path.is_file():
                    files[path.relative_to(root).as_posix()] = path
    if package.get("license_file"):
        path = root / package["license_file"]
        if not path.is_file():
            raise ValueError(f"{name}'s license-file {package['license_file']} is missing")
        files[Path(os.path.normpath(package["license_file"])).as_posix()] = path
    lines = [f"{'=' * 80}\n{name}"]
    if package.get("license"):
        lines.append(f"License: {package['license']}")
    if package.get("repository"):
        lines.append(f"Repository: {package['repository']}")
    # A license template, such as a REUSE LICENSES/MIT.txt, may leave its copyright holders blank.
    if package.get("authors"):
        lines.append(f"Authors: {', '.join(package['authors'])}")
    texts = [(title, text(files[title].read_bytes())) for title in sorted(files)]
    # A NOTICE or COPYRIGHT file attributes code but doesn't hold the license it names, and a
    # directory named for third parties, such as LICENSE-THIRD-PARTY/, holds others' licenses.
    own = [title for title in files if title.upper().startswith(LICENSE_TEXTS) and "THIRD" not in title.split("/", 1)[0].upper()]
    if not package.get("license_file") and not own:
        lines.append(f"{package['name']} ships no license text, so each of its licenses' standard texts follows.")
        texts += [(f"{id} (standard text)", spdx(id)) for id in license_ids(package["license"])]
    return "\n".join(lines) + "\n" + "".join(f"\n{'-' * 8} {title}\n\n{body.rstrip()}\n" for title, body in texts)


def text(data):
    # Old license files are sometimes Latin-1, which decodes any byte.
    try:
        return data.decode()
    except UnicodeDecodeError:
        return data.decode("latin-1")


def license_ids(expression):
    """Each license and exception an SPDX expression names, in order, reading Cargo's old `/` as OR."""
    ids = []
    for token in re.split(r"[\s()/]+", expression):
        if token and token not in ("AND", "OR", "WITH") and token not in ids:
            ids.append(token)
    return ids


@functools.cache
def spdx(id):
    """SPDX's standard text of a license or exception, which may be a deprecated identifier."""
    if not re.fullmatch(r"[A-Za-z0-9.+-]+", id):
        raise ValueError(f"{id!r} is not an SPDX license identifier, and its package ships no license text")
    for path in (id, "deprecated_" + id):
        try:
            with urllib.request.urlopen(urllib.request.Request(SPDX_TEXT + path + ".txt", headers={"User-Agent": "crabx-release-pipeline"}), timeout=60) as response:
                return text(response.read())
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
    raise ValueError(f"SPDX has no standard text for {id}, and its package ships no license text")


def stdlib_notice(sysroot):
    """The standard library's notices, as the toolchain that built the binaries ships them."""
    path = sysroot / "share/doc/rust/COPYRIGHT-library.html"
    if not path.is_file():
        raise ValueError(f"{path} is missing; build with Rust 1.85 or later, whose rustc ships the standard library's notices")
    parser = HtmlText()
    parser.feed(path.read_text())
    return f"{'=' * 80}\nRust standard library\n\n{parser.text()}\n"


class HtmlText(html.parser.HTMLParser):
    """An HTML document's text, kept as laid out in its source, as Rust's notices preformat license texts."""

    SKIP = {"title", "style", "script"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self.skipping = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping.append(tag)

    def handle_endtag(self, tag):
        if self.skipping and self.skipping[-1] == tag:
            self.skipping.pop()

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(data)

    def text(self):
        lines = [line.rstrip() for line in "".join(self.parts).splitlines()]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def zig(env):
    """The library directory and version of the zig cargo-zigbuild links with, which it finds as `python3 -m ziglang` first."""
    output = run("python3", "-m", "ziglang", "env", env=env)
    found = [re.search(rf'^\s*\.{key} = ("[^"\n]*"),$', output, re.M) for key in ("lib_dir", "version")]
    if not all(found):
        raise ValueError("`python3 -m ziglang env` names no lib_dir and version")
    return Path(json.loads(found[0][1])), json.loads(found[1][1])


def libc_notice(target, lib, version):
    """Notices for the C library code a Linux binary links statically: all of musl, or glibc's startup files."""
    if target.endswith("-musl"):
        return f"{'=' * 80}\nmusl libc\nLicense: MIT\n\n{(lib / 'libc/musl/COPYRIGHT').read_text().rstrip()}\n"
    # Zig ships only the glibc sources it compiles into a binary's startup objects, Scrt1.o and
    # libc_nonshared.a, so each is checked but other architectures' entry points. The rest of glibc
    # links dynamically.
    glibc = lib / "libc/glibc"
    arch = target.split("-", 1)[0]
    sources = sorted(path for path in glibc.rglob("*") if path.suffix in (".c", ".S", ".s") and path.is_file())
    sources = [path for path in sources if not (path.relative_to(glibc).parts[0] == "sysdeps" and path.name.startswith("start") and path.relative_to(glibc).parts[1] != arch)]
    if not any(path.name.startswith("start") for path in sources):
        raise ValueError(f"zig's lib has no glibc entry point for {arch}")
    uncovered = [(path.relative_to(glibc).as_posix(), path.read_text()) for path in sources if GLIBC_EXCEPTION not in " ".join(path.read_text().split())]
    if not uncovered:
        return ""
    names = ", ".join(source for source, _ in uncovered)
    body = "".join(f"\n{'-' * 8} {source}\n\n{content.rstrip()}\n" for source, content in uncovered)
    return (
        f"{'=' * 80}\nGNU C Library startup code\nLicense: LGPL-2.1-or-later\n\n"
        f"The binaries may link {names} from the GNU C Library as zig {version} ships it,\n"
        f"under LGPL-2.1-or-later without glibc's linking exception. Each one's complete source follows; zig\n"
        f"ships it in lib/libc/glibc (https://codeberg.org/ziglang/zig), from https://sourceware.org/glibc/.\n{body}"
        f"\n{'-' * 8} LGPL-2.1-or-later (standard text)\n\n{spdx('LGPL-2.1-or-later').rstrip()}\n"
    )


def interpreter(path, target):
    """Whether a 64-bit ELF executable for target's machine names a program interpreter, so it links dynamically."""
    machine = {"x86_64": 62, "aarch64": 183}[target.split("-", 1)[0]]
    data = path.read_bytes()
    if len(data) < 64 or data[:6] != b"\x7fELF\x02\x01":
        raise ValueError(f"{path.name} is not 64-bit little-endian ELF")
    if struct.unpack_from("<H", data, 0x12)[0] != machine:
        raise ValueError(f"{path.name} is not built for {target}")
    (offset,) = struct.unpack_from("<Q", data, 0x20)
    size, count = struct.unpack_from("<HH", data, 0x36)
    # Linux's loader requires exactly its own entry size and at least one entry.
    if size != 56 or count == 0 or offset + size * count > len(data):
        raise ValueError(f"{path.name} has malformed or truncated ELF program headers")
    PT_INTERP = 3
    return any(struct.unpack_from("<I", data, offset + index * size)[0] == PT_INTERP for index in range(count))


def built(item, skips):
    for target in targets(item):
        if target not in skips and not (Path("archives") / asset(item, target)).is_file():
            raise ValueError(f"missing archive for {target}")


def run_jobs():
    run_path = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    return run_path, [j for page in json.loads(run("gh", "api", "--paginate", "--slurp", run_path + "/jobs?filter=all&per_page=100")) for j in page["jobs"]]


def build_job(jobs, name):
    """The one job named NAME in the latest attempt, which must have succeeded."""
    # A called workflow's job is named after its caller's job, as in "build / NAME".
    builds = [j for j in jobs if j["name"] == name or j["name"].endswith(" / " + name)]
    attempt = max((j["run_attempt"] for j in builds), default=None)
    latest = [j for j in builds if j["run_attempt"] == attempt]
    if len(latest) != 1 or latest[0]["status"] != "completed" or latest[0]["conclusion"] != "success":
        raise ValueError(f"{name}: its build job's latest attempt did not succeed")
    return latest[0]


def inventory(item):
    """Pick each target's artifact from this run, refusing any but exactly one built by a job whose latest attempt succeeded."""
    # download-artifact keeps only the newest of same-named artifacts, so duplicates
    # show only in the unfiltered list. Artifacts carry no run attempt, so one rule
    # covers reruns: re-running a build that already uploaded either fails its upload
    # or leaves a duplicate, and both hold back this crate.
    run_path, jobs = run_jobs()
    artifacts = [a for page in json.loads(run("gh", "api", "--paginate", "--slurp", run_path + "/artifacts?per_page=100")) for a in page["artifacts"]]
    found = {}
    for target in targets(item):
        name = artifact(item, target)
        matches = [a for a in artifacts if a["name"] == name and not a["expired"]]
        if len(matches) != 1:
            raise ValueError(f"{name}: expected one artifact in this run, found {len(matches)}")
        build_job(jobs, name)
        digest = matches[0].get("digest") or ""
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError(f"{name}: artifact has no SHA-256 digest")
        found[target] = {"id": matches[0]["id"], "digest": digest}
    return found


def verify(items):
    """Fail a dry run in which a crate has no archive to publish, as skipped builds succeed too."""
    _, jobs = run_jobs()
    for item in items:
        skips = []
        for target in targets(item):
            # The step runs only when the build skipped its target.
            job = build_job(jobs, artifact(item, target, "check"))
            if any(step["name"] == SKIPPED_STEP and step["conclusion"] == "success" for step in job["steps"]):
                skips.append(target)
        if skips:
            print(f"{item['name']}@{item['version']}: skipped {', '.join(skips)}, which the crate rules out with compile_error!", file=sys.stderr)
        if len(skips) == len(targets(item)):
            raise ValueError(f"{item['name']}@{item['version']}: its compile_error! rules out every target, so it has no archive to publish")


def collect(item, found, downloads, out=Path("archives")):
    """Stage each target's verified archive from its downloaded artifact ZIP, never through a general extractor.

    Returns the targets whose artifact holds a skip record instead, with its messages."""
    # Only archives verified here are attested and published.
    out.mkdir()
    skips = {}
    for target in targets(item):
        name = artifact(item, target)
        files = list((downloads / target).iterdir()) if (downloads / target).is_dir() else []
        if len(files) != 1 or files[0].is_symlink() or not files[0].is_file():
            raise ValueError(f"{name}: expected one downloaded artifact file")
        with files[0].open("rb") as file:
            if "sha256:" + hashlib.file_digest(file, "sha256").hexdigest() != found[target]["digest"]:
                raise ValueError(f"{name}: downloaded artifact does not match its digest")
        expected, record = asset(item, target), skip_asset(item, target)
        with zipfile.ZipFile(files[0]) as archive:
            members = archive.infolist()
            if [(m.filename, m.orig_filename) for m in members] not in ([(expected, expected)], [(record, record)]):
                raise ValueError(f"{name}: artifact must hold only {expected} or {record}")
            member = members[0]
            limit = MAX_ASSET if member.filename == expected else MAX_SKIP_RECORD
            # A ZIP may record no file type, but never a link or device.
            if member.is_dir() or stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG) or member.file_size > limit:
                raise ValueError(f"{name}: {member.filename} is not a regular file within its size limit")
            if member.filename == record:
                # A record only removes its target, but its text reaches the release body.
                with archive.open(member) as source:
                    data = source.read(MAX_SKIP_RECORD + 1)
                try:
                    parsed = json.loads(data)
                except ValueError:
                    parsed = None
                if len(data) > MAX_SKIP_RECORD or not valid_skip(parsed, item, target):
                    raise ValueError(f"{name}: {record} is not a valid skip record")
                skips[target] = parsed["messages"]
                continue
            with archive.open(member) as source, (out / expected).open("xb") as dest:
                shutil.copyfileobj(source, dest)
    return skips


def publish(item):
    # This job executes only pipeline code, never the crate's code or Cargo.
    skips = read_skipped()
    built(item, skips)
    name = tag(item)
    if name != item["tag"]:
        raise ValueError("release tag changed since discovery")
    release = api("releases/tags/" + urllib.parse.quote(name, safe=""), missing=True)
    existing = {}
    if release is not None:
        pages = json.loads(run("gh", "api", "--paginate", "--slurp", f"repos/{os.environ['GITHUB_REPOSITORY']}/releases/{release['id']}/assets"))
        existing = {a["name"]: a for page in pages for a in page}
    # A skip-only backfill adds nothing, but a crate with no archive anywhere has nothing to publish.
    # The crate's archives are named for it, so a tag shared by several crates counts only its own.
    ruled_out = skipped_targets(release, item) | set(skips)
    uploads = [Path("archives") / asset(item, t) for t, _ in TARGETS if asset(item, t) not in existing and (Path("archives") / asset(item, t)).is_file()]
    if not uploads and not any(asset(item, t) in existing for t, _ in TARGETS):
        raise ValueError(f"{item['name']}@{item['version']}: no target has an archive; the crate rules out every target or none built")
    for target, _ in TARGETS:
        if asset(item, target) not in existing and not (Path("archives") / asset(item, target)).is_file() and target not in ruled_out:
            raise ValueError(f"missing asset: {asset(item, target)}")
    published = set(existing) | {path.name for path in uploads}
    # Fail on a body that can't take the records before anything uploads.
    with_skips((release or {}).get("body"), item, skips, published)
    if release is None:
        release = api("releases", data={"tag_name": name, "target_commitish": item["sha"], "name": name, "prerelease": "-" in item["version"].split("+", 1)[0], "make_latest": "false"})
    for path in uploads:
        run("gh", "release", "upload", name, str(path), "--repo", os.environ["GITHUB_REPOSITORY"])
    # Uploads take long enough for someone to edit the notes, so update the body as it is now.
    update = with_skips(api(f"releases/{release['id']}").get("body"), item, skips, published)
    if update is not None:
        # Updating a release can make it the latest, so keep whichever one is.
        latest = api("releases/latest", missing=True)
        api(f"releases/{release['id']}", data={"body": update, "make_latest": "true" if latest and latest["id"] == release["id"] else "false"}, method="PATCH")


def provenance(item):
    repo = os.environ["GITHUB_REPOSITORY"]
    workflow = os.environ["PIPELINE_WORKFLOW"]
    # GitHub's attestation API accepts only its own build types, so this follows workflow/v1's shape.
    caller, ref = os.environ["GITHUB_WORKFLOW_REF"].split("@", 1)
    owner, name, path = caller.split("/", 2)
    if f"{owner}/{name}" != repo:
        raise ValueError(f"workflow {caller} is not in {repo}")
    return {
        "buildDefinition": {
            "buildType": "https://actions.github.io/buildtypes/workflow/v1",
            "externalParameters": {
                "workflow": {"ref": ref, "repository": f"https://github.com/{repo}", "path": path},
                "crate": item["name"],
                "version": item["version"],
                "path": item["path"],
            },
            "internalParameters": {
                "github": {
                    "event_name": os.environ["GITHUB_EVENT_NAME"],
                    "repository_id": os.environ["GITHUB_REPOSITORY_ID"],
                    "repository_owner_id": os.environ["GITHUB_REPOSITORY_OWNER_ID"],
                    "runner_environment": os.environ["RUNNER_ENVIRONMENT"],
                },
            },
            "resolvedDependencies": [
                # GitHub's attestation API checks the first dependency against the signing certificate's
                # source ref and commit, so the caller workflow's own commit leads; a backfilled crate's differs.
                {"uri": f"git+https://github.com/{repo}@{ref}", "digest": {"gitCommit": os.environ["GITHUB_SHA"]}},
                {"uri": f"git+https://github.com/{repo}", "digest": {"gitCommit": item["sha"]}},
                {"uri": "https://github.com/" + workflow.split("@", 1)[0], "digest": {"gitCommit": os.environ["PIPELINE_SHA"]}},
            ],
        },
        "runDetails": {
            "builder": {"id": "https://github.com/" + workflow},
            "metadata": {"invocationId": f"https://github.com/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}/attempts/{os.environ['GITHUB_RUN_ATTEMPT']}"},
        },
    }


def main():
    mode = sys.argv[1]
    if mode in ("discover", "dry-run", "fixture"):
        if mode == "discover":
            items = discover()
        elif mode == "dry-run":
            items = unpublished()
        else:
            sha = os.environ["GITHUB_SHA"]
            items = [
                {"name": "crabx-pipeline-fixture", "version": "0.0.0", "sha": sha, "path": "pipeline/fixture"},
                # Builds on glibc Linux, and skips musl through cargo-zigbuild and Windows through cargo.
                {"name": "crabx-pipeline-fixture-skip", "version": "0.0.0", "sha": sha, "path": "pipeline/fixture-skip", "targets": ["x86_64-unknown-linux-gnu", "x86_64-unknown-linux-musl", "x86_64-pc-windows-msvc"]},
            ]
        matrix = [{**item, "target": target, "os": runner} for item in items for target, runner in TARGETS if target in targets(item)]
        # GitHub's matrix has a hard limit. Do not silently omit old releases.
        if len(matrix) > 256:
            raise ValueError("backfill exceeds GitHub's 256-job matrix; publish older versions in batches")
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            for key, value in {"builds": {"include": matrix}, "releases": {"include": items}, "any": bool(items)}.items():
                print(f"{key}={json.dumps(value, separators=(',', ':'))}", file=output)
    elif mode == "build":
        ruled_out = build(json.loads(os.environ["ITEM"]), os.environ["TARGET"])
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print(f"skipped={json.dumps(ruled_out)}", file=output)
    elif mode == "cargo-auditable":
        directory = Path(os.environ["RUNNER_TEMP"], "cargo-auditable")
        install_auditable(os.environ["RUNNER_OS"], os.environ["RUNNER_ARCH"], directory)
        with open(os.environ["GITHUB_PATH"], "a") as path:
            print(directory, file=path)
    elif mode == "verify":
        # The plan job outputs the releases as a matrix.
        verify(json.loads(os.environ["RELEASES"])["include"])
    elif mode == "inventory":
        found = inventory(json.loads(os.environ["ITEM"]))
        # A fresh directory, so nothing left from an earlier step is mistaken for a download.
        downloads = Path(os.environ["RUNNER_TEMP"], "crabx")
        downloads.mkdir()
        (downloads / "inventory.json").write_text(json.dumps(found))
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            for target, entry in found.items():
                print(f"{target}={entry['id']}", file=output)
    elif mode == "collect":
        downloads = Path(os.environ["RUNNER_TEMP"], "crabx")
        skips = collect(json.loads(os.environ["ITEM"]), json.loads((downloads / "inventory.json").read_text()), downloads)
        Path("skipped.json").write_text(json.dumps(skips))
    elif mode == "provenance":
        # A crate missing any archive, as when one of its builds failed, is neither attested nor published.
        built(json.loads(os.environ["ITEM"]), read_skipped())
        Path("predicate.json").write_text(json.dumps(provenance(json.loads(os.environ["ITEM"]))))
    elif mode == "publish":
        publish(json.loads(os.environ["ITEM"]))
    else:
        raise ValueError(f"unknown mode: {mode}")


if __name__ == "__main__":
    main()
