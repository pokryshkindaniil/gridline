# Operations proposal: release pinning, monitoring and rollover hardening

**Status:** proposal only — requires explicit approval before any change to the private `pokryshkindaniil/gridline-ops`
repository, its environment variables, or production scheduling.

## Context

The maintained production sync lives in the private `pokryshkindaniil/gridline-ops` repository. Read-only inspection
during the Season 2027 audit found:

- The workflow is scheduled at `17 */6 * * *` UTC and currently checks out the public repository's `main` branch
  directly (`pokryshkindaniil/gridline@main`).
- It installs the public packages/API, runs `alembic upgrade head`, then loops over
  `formula1 fia_wec gt_world_challenge`. Any source failure exits non-zero.
- The production environment values observed in the workflow logs use
  `PUBLIC_API_BASE_URL=https://gridline-gamma.vercel.app/api` and
  `CORS_ORIGINS=https://gridline-gamma.vercel.app`, while the public canonical host is
  `https://gridline-motorsport.vercel.app`.
- Recent scheduled runs failed at the sync step, and no monitoring or missed-run alerting is configured in the public
  repository. The public `.github/workflows/production-sync.yml` is a manual template; the private workflow is the
  maintained schedule.
- The sync now exits 0 for `awaiting_publication` runs and records `SourceRun.status = 'awaiting_publication'`; a fresh
  awaiting source is healthy-but-unpublished, not a failure.

## 1. Release pinning for `gridline-ops` (recommended)

**Recommendation:** pin the private workflow to an immutable public release tag, promoted deliberately after public CI
is green. Use an annotated tag such as `v2027.0` (or a release branch tag) that resolves to a recorded commit SHA; keep
the exact SHA in the release notes. The workflow checkout becomes:

```yaml
- uses: actions/checkout@v4
  with:
    repository: pokryshkindaniil/gridline
    ref: v2027.0   # immutable release tag; record the resolved commit SHA in release notes
```

Evaluate and choose one of:

| Option | Trade-off |
| --- | --- |
| **A. Annotated release tag (recommended)** | Reviewable, human-readable, and immutable if tags are protected/never moved. Requires a release/tag promotion step and discipline never to retag. |
| B. Full commit SHA | Strongest immutability and no tag-management dependency; less readable and requires updating the SHA for every promotion. |
| C. Keep `main` + branch protection/required checks | No promotion step, but production can consume unreviewed or unreleased commits and a broken `main` reaches production on the next schedule. Not recommended. |

Promotion and rollback rules to approve:

- Promote only from a public commit with green CI (backend 3.12/3.13, frontend, Alembic upgrade/check/downgrade/upgrade,
  pytest, and the operations smoke checks below).
- Run migrations before the first sync of a promoted release; migration `0010` must be present in the pinned release.
- Keep tags immutable; record the pinned SHA and rollback tag in the release notes.
- Roll back by pinning the previous release tag/SHA and re-running only compatible migrations; do **not** downgrade
  below `0010` while `awaiting_publication` rows exist (the column is `VARCHAR(32)`; downgrade would fail on those rows).
- No production deployment or private workflow change is performed by this proposal; creating the release/tag and
  changing `gridline-ops` require explicit approval.

## 2. Correct the private operations environment URLs (approval required)

Proposed variable updates in `gridline-ops` (not secrets; no values are changed by this PR):

- `PUBLIC_API_BASE_URL=https://gridline-motorsport.vercel.app/api`
- `CORS_ORIGINS=https://gridline-motorsport.vercel.app`

Why: calendar links and feed URLs use `PUBLIC_API_BASE_URL`; the current gamma host is not the documented canonical
host. Before changing, confirm the canonical domain is live and the Vercel API service answers on it. Existing feeds
keep their stored public tokens; newly created/edited links use the updated base URL, so communicate the change and
verify an existing feed URL still resolves. This requires explicit approval because it modifies private repository
variables.

## 3. Monitoring, alerting and cadence

Proposed operational safeguards (to implement in `gridline-ops` after approval):

- **Run failure alert:** notify on workflow failure (GitHub Actions notification, email/Slack step, or repository
  notification integration). Include source id, `SourceRun.status`, and the `SourceRun.error` summary (which now
  includes parser issues for failed runs). Do not alert on `awaiting_publication` or `partial` alone unless it persists
  beyond the rollover expectation.
- **Missed-run / staleness alert:** check `/api/sources/health` after each run or via a separate scheduled check; alert
  if any public source is `stale` or `failing` beyond `SOURCE_HEALTHY_MAX_AGE_MINUTES=480` (6 h cadence + up to 2 h
  scheduling/run delay). This catches skipped schedules (recent audit observed irregular gaps) without false alarms
  from normal awaiting states.
- **Awaiting expectation check:** in the post-run summary, list sources with `status == awaiting_publication` and
  `entries.status == awaiting_publication`; treat them as informational during the off-season. Alert if an awaiting
  source unexpectedly becomes `failed` or `stale`.
- **Duration/timeout guard:** WEC entry sync can take ~10 minutes; keep the existing 60-minute job timeout and log
  per-source duration; alert on unusually long runs or timeouts.
- **No secret exposure:** keep the direct Neon URL in repository/environment secrets; never print env dumps, query
  strings, or tokens.

## 4. Post-sync smoke checks

After `alembic upgrade head` and the per-source loop, the workflow should run read-only checks and fail the job if they
do not hold:

```bash
# API process and database
curl -fsS https://gridline-motorsport.vercel.app/api/health

# Health payload must parse and contain the three public series; inspect statuses, entries and errors
curl -fsS https://gridline-motorsport.vercel.app/api/sources/health
```

Expected assertions:

- `/api/health` returns `{"status":"ok","database":"up"}`.
- Each of `formula1`, `fia_wec`, `gt_world_challenge` is present; no source is `failed`/`failing` after a successful
  sync, and any `stale` source is treated as an alert.
- During pre-season rollover, `awaiting_publication` on schedules/entries is allowed and reported, not failed.
- Optional read-only SQL smoke query (using the direct connection) verifies the latest `source_runs` rows have expected
  statuses, `records_seen = 0` for awaiting-only runs, and no unexpected cancellation spike.

## 5. Source list and public/private workflow alignment

- Keep the ops source loop explicit (`formula1 fia_wec gt_world_challenge`) rather than switching to `gridline sync all`;
  this avoids accidentally syncing hidden/fixture-only series (e.g. IMSA) or future unpublished series.
- When a new public series is added, update the public catalogue/README and the private ops loop together after
  approval, with parser fixtures, awaiting evidence and rollover tests.
- Keep the public manual workflow template (`.github/workflows/production-sync.yml`) behaviorally aligned with the
  private workflow (same install/migrate/sync/smoke semantics and awaiting exit-0 behavior), while keeping the
  maintained schedule and secrets private.
- Optional improvement: add a job summary that prints each source's status (`success`/`partial`/`awaiting_publication`/
  `failed`), awaiting scopes and issue summaries from the CLI output.

## 6. Approval checklist

Explicit approval is required before:

- [ ] Creating/using a public release tag and pinning `gridline-ops` to it (and protecting tags).
- [ ] Changing `PUBLIC_API_BASE_URL` and `CORS_ORIGINS` in the private operations repository.
- [ ] Adding monitoring/alerting or modifying the private scheduled workflow.
- [ ] Updating the private ops source loop or public workflow template for any new series/behavior.

Until approved, this document is a proposal only; no private repository, environment variable, production database or
deployment was changed as part of the P0 Season 2027 Readiness milestone.
