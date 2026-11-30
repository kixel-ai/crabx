# [S] Deploy the site by artifact ID

## Goal

Every Site run on main deploys https://crabx.kixel.me on its first attempt, so the site, its
installers, and the setup form's `binaries.yml` never lag main. No retries or sleeps.
Non-goals: site content, and other repositories' Pages workflows.

## Plan

`site.yml`'s `deploy` job failed on 3 of 6 pushes to main through 2026-11-30 (runs
45762191456, 46294594343, 46332644088), leaving the site stale until a manual rerun.
`actions/deploy-pages` v5.0.1 finds the artifact by listing the run's artifacts by name, and
that listing is eventually consistent: it can return nothing a few hundred milliseconds
after `actions/upload-pages-artifact` finalized the upload
([actions/deploy-pages#451](https://github.com/actions/deploy-pages/issues/451), open;
deploy by ID is [#338](https://github.com/actions/deploy-pages/issues/338), open). No single
crabx PR caused it; it dates from the site's first workflow (`a8842cf`).

Decided 2026-11-30 (maintainer, /quest-run): ✅ keep the Goal above (rejected: widening to
moq's Pages workflow; dropping). ✅ deploy by the uploaded artifact's ID with the Pages API
(rejected: splitting build and deploy jobs, which only narrows the race; waiting for
upstream).

Implementation notes:

- Replace `actions/deploy-pages` in `.github/workflows/site.yml` with a step that:
  - takes `artifact_id` from `actions/upload-pages-artifact`'s output;
  - requests an OIDC token with the default audience, as `deploy-pages` does with
    `core.getIDToken()`, from `ACTIONS_ID_TOKEN_REQUEST_URL` / `ACTIONS_ID_TOKEN_REQUEST_TOKEN`;
  - `POST /repos/{owner}/{repo}/pages/deployments` with `artifact_id`,
    `pages_build_version` (`github.sha`), and `oidc_token`, using `GITHUB_TOKEN`'s
    `pages: write`;
  - polls `GET /repos/{owner}/{repo}/pages/deployments/{id}` until `succeed` or a final
    failure (`deployment_failed`, `deployment_content_failed`, `deployment_cancelled`,
    `deployment_lost`), failing the job with the status on failure or after a bounded deadline
    (`deploy-pages` caps it at 10 minutes), and cancelling the deployment
    (`POST .../pages/deployments/{id}/cancel`) on timeout. Every other status, including
    `deployment_attempt_error` (Pages retries it itself), keeps polling at a paced interval
    as `deploy-pages` does; the Goal's "no retries or sleeps" bars waiting out the artifact
    race, not pacing this poll;
  - outputs the create response's `page_url` as `page_url`, which the job's environment `url`
    already reads from the `deploy` step.
- Keep the job's permissions, `concurrency`, and `persist-credentials: false` unchanged, and
  never echo the OIDC token.
- Pages deploys only from main, so the first real run is the merge push. Validate before
  merging with `actionlint`/`shellcheck` on the step; after merging, confirm the Site run on
  the merge push succeeded and `curl -fsSL https://crabx.kixel.me/binaries.yml` matches
  main's `src/binaries.yml`. Rerunning a failed attempt then also works, since the ID
  disambiguates a rerun's second `github-pages` artifact.
