# Risk

## Releases

crabx has no release pull requests: no release-plz, no `release` branch, and no backports. A
release is an ordinary pull request that bumps `Cargo.toml`'s version, and `release.yml` runs
`release-checks.yml` on the merged commit before publishing it. A release pull request flow
added later lists its branch pattern here, and its pull requests then run the release checks
on their merge-queue candidate.
