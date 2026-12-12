# [M] Audit the docs

## Goal

Audit repository documentation, site claims, and deployed installers against the code, plan follow-up fixes, and update the baseline for the next run.

## Plan

- Baseline: `f1d6151`, the `main` commit the m1 run read. Start from `git diff f1d6151 -- . ':!quest'` and read what changed claim by claim.
- Out of scope: `quest/`, which is maintained directly; the imported upstream code and `CHANGELOG.md` under `vendor/binstalk-fetchers/`, though `vendor/README.md`'s list of local changes is in scope; and the quest-installed skills under `.claude/` and `.agents/`.
- Check first: `README.md`, `pipeline/README.md`, and `site/index.html` against `src/`, `pipeline/pipeline.py`, and the workflows, since all three restate behavior in prose, the site including a captured `crabx` run; and the deployed installers at `https://crabx.kixel.me/install.sh` and `/install.ps1` against `main`'s copies.
- crabx is a binary crate, so it has no exported items for a missing-docs lint to check.
- `cargo install crabx`, `npx @kixel/crabx@latest install crabx`, and `npm install -g @kixel/crabx` are all live (`@kixel/crabx` is on npm, while unscoped `npx crabx` / `bunx crabx` remain dropped); check them end to end.

## Role

- advice

## Required

- [m1](/quest/m1/README.md) - runs once per milestone, after m1's work
