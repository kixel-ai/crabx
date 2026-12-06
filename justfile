set shell := ["bash", "-euo", "pipefail", "-c"]

# List the available development commands.
default:
    @just --list

# Lint the runner, its local fork of binstalk's fetchers, the release scripts, the installer, the e2e script, the workflows, the dependency tree, and the quest tree.
# Queries no live database (only crates.io for crates not yet cached); release-checks.yml checks dependencies against new RustSec advisories.
check:
    cargo clippy --locked --all-targets -- -D warnings
    cargo fmt --all --check
    ruff check --select F
    shellcheck install.sh tests/e2e.sh tests/install.sh
    shfmt -d install.sh tests/e2e.sh tests/install.sh
    actionlint
    zizmor --offline --quiet .github
    # cargo-deny reads every platform's manifests, which a host build never downloads.
    cargo fetch --locked
    cargo deny --locked --offline check licenses bans sources
    taplo format --check
    nixfmt --check flake.nix
    quest check

# Exercise cache execution, trust policy, the release's packages, the pipeline, the site's setup form, and its page structure without the network.
# Arguments go to `cargo nextest run`.
test *args:
    cargo nextest run --locked {{ args }}
    python3 -I test_release.py
    python3 -I pipeline/test_pipeline.py
    node --test site/link.test.mjs site/page.test.mjs

# Run what CI runs: lint, then test.
ci: check test

# Run crabx from the development checkout.
run *args:
    cargo run --locked -- {{ args }}

# Apply formatters without changing program behavior.
fix:
    cargo fmt --all
    shfmt -w install.sh tests/e2e.sh tests/install.sh
    taplo format
    nixfmt flake.nix
