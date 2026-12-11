#!/usr/bin/env bash
# The documented `curl | sh` and the page, as crabx.kixel.me serves them from main. e2e.yml runs it nightly without
# Nix, so `sh` is the runner's own /bin/sh; quest.toml's deployed test runs it in the dev shell, whose `sh` is Nix's
# bash. It installs into a new directory under a new HOME and XDG directories, so it never touches the caller's crabx or
# its launchers.
set -euo pipefail

temp=$(mktemp -d)
trap 'rm -rf "$temp"' EXIT
export HOME=$temp/home XDG_CACHE_HOME=$temp/cache XDG_CONFIG_HOME=$temp/config XDG_DATA_HOME=$temp/data \
    XDG_STATE_HOME=$temp/state CRABX_INSTALL_DIR=$temp/bin
mkdir -p "$HOME"

curl --proto '=https' --tlsv1.2 -fsSL https://crabx.kixel.me/install.sh | sh
"$CRABX_INSTALL_DIR/crabx" --version
curl --proto '=https' --tlsv1.2 -fsSL https://crabx.kixel.me/install.sh | sh -s -- fnox@1.50.0
[ "$("$CRABX_INSTALL_DIR/fnox" --version)" = 'fnox 1.50.0' ]
page=$(curl --proto '=https' --tlsv1.2 -fsS https://crabx.kixel.me/)
[[ $page == *'<title>crabx'* ]]
