"""Vendor the text/ tree of spdx/license-list-data v3.29.0 for offline notices.

Each license and exception retains its own terms and notices, verbatim. See
https://github.com/spdx/license-list-data#licensing-information.

In the pinned Nix dev shell, run `just verify-spdx` to compare against upstream.
To refresh, update the version and commit here, then run `python3 -I pipeline/vendor_spdx.py --write`.
"""

import argparse
import io
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

SOURCE = "https://github.com/spdx/license-list-data.git"
COMMIT = "31ba1a50e5397e00a304dbadc76531740e89ee48"
ARCHIVE = Path(__file__).with_name("spdx.zip")


def build():
    with tempfile.TemporaryDirectory() as repo:
        subprocess.run(["git", "init", "--quiet", "--bare", repo], check=True)
        subprocess.run(["git", "fetch", "--quiet", "--depth=1", "--no-tags", SOURCE, COMMIT], cwd=repo, check=True)
        # Even git archive applies the user's line-ending conversions and attributes.
        git = ["git", "-c", "core.autocrlf=false", "-c", f"core.attributesFile={os.devnull}"]
        tree = subprocess.check_output([*git, "archive", "--format=zip", "-0", COMMIT + ":text"], cwd=repo)

    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(tree)) as source, zipfile.ZipFile(output, "w") as archive:
        for name in sorted(source.namelist()):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3  # Unix
            info.external_attr = 0o100644 << 16
            archive.writestr(info, source.read(name), compress_type=zipfile.ZIP_DEFLATED)
    return output.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="replace spdx.zip instead of verifying it")
    args = parser.parse_args()
    data = build()
    if args.write:
        ARCHIVE.write_bytes(data)
    elif ARCHIVE.read_bytes() != data:
        raise SystemExit("pipeline/spdx.zip differs from the pinned SPDX texts. Rebuild with --write in the Nix dev shell.")
