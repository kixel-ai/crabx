set shell := ["bash", "-euo", "pipefail", "-c"]

# List the available development commands.
default:
    @just --list

# Run what CI runs: every gate test in quest.toml, each skipped when a pass for the same files is cached.
# Arguments go to `quest test`, such as `--no-cache` or `--fail-fast`.
ci *args:
    quest test --tier gate --all {{ args }}

# Lint and format-check the runner, the release scripts, the installer, the workflows, the dependency tree, and the quest tree.
# Queries no live database (only crates.io for crates not yet cached); release-checks.yml checks dependencies against new RustSec advisories.
check *args:
    quest test --all --only lint --only actionlint --only deny --only clippy --only quest-check {{ args }}

# Exercise cache execution, trust policy, the release's packages, the pipeline, the site's setup form, and its page structure.
# Queries no live service (only crates.io for crates not yet cached).
test *args:
    quest test --all --only test --only release --only pipeline --only site {{ args }}

# Fetch the pinned SPDX license list and compare the rebuilt archive byte for byte.
verify-spdx:
    python3 -I pipeline/vendor_spdx.py

# Run crabx from the development checkout.
run *args:
    cargo run --locked -- {{ args }}

# Apply formatters without changing program behavior.
fix:
    quest fmt
