# [S] Retry transient HTTP errors on every request crabx sends

## Goal

A brief 5xx from GitHub's or crates.io's API no longer fails a crabx run, the nightly
`e2e.yml`, or the release checks that gate every release: every idempotent GET crabx sends
on a run's path uses the bounded retry policy that release discovery and archive downloads already use:
`binstalk_downloader::remote::Client`'s `do_send_request` in its `src/remote.rs` (0.15.0),
reused rather than reimplemented. In summary, it makes up to 3 attempts. It retries connect errors and timeouts
before response headers arrive. Before reading the status, it checks for a rate limit
(`Retry-After`, or `x-ratelimit-remaining: 0` with `x-ratelimit-reset`). A limit of at most
120 s retries any non-2xx status, a GitHub 403 included, and only delays later requests after a
2xx. A longer limit returns the response at once, even an otherwise retryable 503. With no rate
limit, it retries 500, 502, 503, 504, 408, and 429. Once a
response's headers arrive, a failure reading its body propagates without a retry. A request that
still fails after its retries fails the run with the last error, as today. The trust policy is
unchanged: `ratchet::admit` still decides whether a release with no published attestation
runs as an author release (refused under `--require-attestation`, or once crabx verified an
attestation for an earlier release of the crate), and a failed attestation query never counts
as "no attestation".

Non-goals: retrying anything that policy doesn't, retrying past the existing deadlines (the
120-second `trust::DEADLINE`, the 30-second per-request timeout), and the Sigstore trust-root
fetch inside `sigstore_verify`'s `TrustedRoot::from_tuf`/`production`, which crabx doesn't send
itself, and `network::github_token_accepted`'s `rate_limit` probe, which is best-effort: any
failure but a 401 already counts as accepted and leaves the error to the query it precedes.

## Plan

Failing run: https://github.com/kixel-ai/crabx/actions/runs/46529599711 (scheduled, `main` at
d73e176, 2026-11-30). Both Linux `e2e` legs failed within one second of each other (22:49:24Z
and 22:49:25Z) on the glibc-only `token-max@0.0.1` refusal case in `tests/e2e.sh`:

```
crabx: query GitHub attestations: HTTP status server error (502 Bad Gateway) for url
(https://api.github.com/repos/kixel-ai/token-max/attestations/sha256:...?per_page=1)
```

The same URLs returned 200 on 2026-11-30 with and without a token, so the 502 was GitHub's.
The case expected crabx's "not signed by the crabx pipeline" refusal and got the 502 instead.
Of the 6 scheduled `e2e.yml` runs on `main` from 2026-11-25 to 2026-11-30, this is the only
failure still live. The other, https://github.com/kixel-ai/crabx/actions/runs/45684768636
(`test (windows-2025)`, `cargo::tests::rejects_what_a_checkout_controls_or_configures`
comparing a config path with the wrong separator), was fixed by 33126a3 ten minutes later.

Caused by: no single PR. `trust::attestations` has sent one unretried request per page
since it was written (8bec459, [kixel-ai/rust2#758](https://github.com/kixel-ai/rust2/pull/758)),
while release discovery (`network::github_discovery_client`) and archive downloads
(`install::download_builder`) go through `binstalk_downloader::remote::Client`, which retries
connect errors, timeouts, and 500/502/503/504/408/429 up to 3 times (honoring `Retry-After`
up to 120 s). The run hit the
gap because only Linux runs the `token-max` case. Users hit the same gap.

Requests without that retry, all to fix here:

- `src/trust.rs`: the attestation query (`api.get(cursor.url)`) and the external `bundle_url`
  fetch.
- `src/index.rs`: the crates.io sparse-index GET (`network::client()?.get(url(name))`).
- `src/registry.rs`: the manifest's index and crate download, which take
  `client.get_inner()`, the bare `reqwest::Client` under the retrying one.

Guidance:

- Send these through `binstalk_downloader::remote::Client` (already a dependency) instead of
  adding a second retry policy, keeping each request's existing client builder: the
  same-origin redirect policy for the GitHub API, and no GitHub credential on the bundle
  host. The attestation query must use `send(false)`, since `send(true)` turns a final 401
  or 404 into an error before `trust::attestations` can read the status (404 on page 1 means
  no attestation; 401 with a token is `network::REJECTED_TOKEN`), then keep its existing
  status checks and `error_for_status`.
- Definitive statuses return at once, before any retry: a first-page 404 or a 401 for the
  attestation query, and a 304 for the sparse index's conditional request, which goes straight
  to `Index::receive`. binstalk-downloader's policy retries any non-2xx response carrying a
  short rate limit, so without this a 404 sent with `x-ratelimit-remaining: 0` and a reset
  120 s away waits out `trust::DEADLINE` before crabx learns no attestation exists, and a 304
  with `Retry-After` can be retried into a later 502. If the client can't serve these requests
  that way, a small shared retry helper in `src/network.rs` mirroring its policy is the
  fallback. Record which one in the PR.
- This is product behavior that users hit too, not a retry around a flaky test: `tests/e2e.sh`
  and `e2e.yml` gain no reruns, sleeps, or looser assertions.
- Verify with a unit test against a local server that returns 502 then 200 for the attestation
  query, and that a 502 on every attempt still fails closed with the 502 named (mock time or use
  the zero-delay path so the test doesn't sleep). Then dispatch `e2e.yml` on the branch.

Agent, 2026-12-01: this is m0 because the same `e2e.yml` jobs become crabx's
[release checks](/quest/m0/ci/release-checks.md), so a transient 502 there would block a
release (rejected: m1). It sits in the m0 `ci` epic with the release-model quests.

## Related

- [Audit tests](/quest/m2/audit-tests.md) - the author-release path, including
  `trust::verify`'s request loop, runs only in `e2e.yml`'s live runs.
