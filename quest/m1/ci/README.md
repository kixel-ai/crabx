# crabx's CI: quest.toml, warm batches, and main/stable promotion

## Goal

crabx adopts `kixel-ai/quest`'s unified `quest.toml` CI runner, `quest.lib.mkFlake`, warm
coalesced nightly batches, and `main`/`stable` promotion model
([kixel-ai/quest#1158](https://github.com/kixel-ai/quest/pull/1158),
[kixel-ai/quest#1376](https://github.com/kixel-ai/quest/pull/1376)), while keeping crabx's
release checks (`release-checks.yml`), pipeline pin check, attested `crabx.yml` binary builds,
and npm publishing intact.

Once every child has merged, this epic leaves nothing behind.
