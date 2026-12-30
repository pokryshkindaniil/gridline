# Deployment: Vercel (web + api) + Neon + GitHub Actions

```
Internet → Vercel ─┬─ web (Next.js, apps/web)   /*
                   └─ api (FastAPI, apps/api)   /api and /api/*     web ──binding API_URL──▶ api
                                   │
                                   ▼
                            Neon PostgreSQL  ◀── GitHub Actions (migrate + sync every 6 h)
```

Only `web` and `api` are Vercel services. `packages/{shared,calendar,sources}` are Python libraries installed into `api`
(`installCommand` in `vercel.json`), not services. Vercel forwards the **original** path to a service, so the API serves
`/api/*` itself (`root_path="/api"`); unprefixed paths still work for local dev and Docker.

## 1. Neon
- Project branch `production`, database `gridline`, role `neondb_owner`. Do not reset it.
- Two URLs, both `postgresql+psycopg://…` (psycopg3), `?sslmode=require`:
  - **pooled** (`-pooler` host) → Vercel `api` (many short serverless connections);
  - **direct** (no `-pooler`) → migrations and syncs (long runs; the sync lease itself needs no persistent connection).
- Do not change `idle_in_transaction_session_timeout`: the sync is written so no transaction is open during network IO.

## 2. Vercel environment variables (Project → Settings → Environment Variables, Production)
| Variable | Value |
| --- | --- |
| `DATABASE_URL` | Neon **pooled** URL |
| `ENVIRONMENT` | `production` |
| `PUBLIC_API_BASE_URL` | `https://<production-domain>/api` (calendar links become `…/api/calendar/<token>.ics`) |
| `CORS_ORIGINS` | `https://<production-domain>` |
| `TRUST_PROXY_HEADERS` | `true` (rate limiting then keys on the right-most `X-Forwarded-For` entry, which Vercel sets) |

Never set `API_URL` (injected by the `web → api` binding at runtime). Production refuses to start with a missing/local
`DATABASE_URL`, wildcard `CORS_ORIGINS` or a localhost `PUBLIC_API_BASE_URL`.

## 3. GitHub (Settings → Secrets and variables → Actions)
- Secret `NEON_DIRECT_DATABASE_URL` = Neon **direct** URL.
- Variables `PUBLIC_API_BASE_URL`, `CORS_ORIGINS` (same values as above; they only satisfy production-settings validation).
- Optional: a `production` Environment (the workflow uses it) for approvals.

## 4. Migrations (also run by the workflow before every sync)
```bash
cd apps/api && DATABASE_URL='<direct url>' ENVIRONMENT=production PUBLIC_API_BASE_URL=https://<domain>/api CORS_ORIGINS=https://<domain> alembic upgrade head   # head = 0010
```
Migration `0010` widens `source_runs.status` to `VARCHAR(32)` so runs can record `awaiting_publication`. CI runs
`alembic upgrade head`, `alembic check`, `alembic downgrade base` and `alembic upgrade head` on a fresh Postgres.

## 5. Initial production sync (live only: never `--fixtures`, never IMSA)
Either run the workflow (Actions → *production-sync* → Run workflow), or locally with the **direct** URL:
```bash
cd apps/api
export DATABASE_URL='<direct url>' ENVIRONMENT=production PUBLIC_API_BASE_URL=https://<domain>/api CORS_ORIGINS=https://<domain>
gridline sync formula1 && gridline sync fia_wec && gridline sync gt_world_challenge   # WEC entries take ~10 min
```
A failed pass is recorded in `source_runs`; re-running is safe (idempotent, no data is dropped). A run in
`awaiting_publication` prints `AWAITING` and exits 0: it is not a failure and writes no data.

## 6. Deploy
Push to the Git branch connected to the Vercel project (or `vercel --prod` after `vercel link`). Vercel builds `api` and
`web` independently; neither build needs the database or a running API. Data-backed pages set `force-dynamic`; `/my-feed`
is a client-side redirect page.

## 7. Smoke checks
```bash
curl -s https://<domain>/api/health            # {"status":"ok","database":"up"}
curl -s https://<domain>/api/series | head -c 300
curl -sI https://<domain>/api/docs             # 200
curl -s -o /dev/null -w '%{http_code}\n' https://<domain>/series        # 200, lists F1 / WEC / GTWC, no IMSA
curl -s https://<domain>/api/sources/health | head -c 500
```
Then create a feed on `/calendar/create`; the subscription URL must read `https://<domain>/api/calendar/<token>.ics`
and return `text/calendar`.

`/api/sources/health` now returns both schedule health and an `entries` block for sources with entry-list capability.
During the off-season, `awaiting_publication` is expected and is not an outage: `last_successful_sync`, `records_seen`
and `last_error` are null for awaiting-only runs, and the sync CLI exits 0 with `AWAITING ...` lines. `last_error`
includes parser issue summaries for failed runs.

## 8. Source health thresholds and awaiting publication
- `SOURCE_HEALTHY_MAX_AGE_MINUTES` defaults to **480** (8 hours): the maintained production sync cadence is 6 hours
  (`17 */6 * * *` UTC) plus up to ~2 hours of GitHub Actions scheduling/run delay. The old 90-minute default marked
  healthy sources stale between normal runs. It is configurable per environment (`.env.example` documents 480).
- `SOURCE_FAILING_AFTER_FAILURES` defaults to 2 consecutive failed live runs.
- Health statuses: `healthy` (latest live success/partial fresh), `degraded` (fresh partial), `awaiting_publication`
  (latest live run awaiting and fresh), `stale` (no fresh success/partial/awaiting), `failing` (consecutive failures or
  latest failure without a fresh success), `fixture_only` (no live adapter).
- A fresh `awaiting_publication` run is not stale or failing. If the scheduler stops for longer than the threshold, an
  old awaiting run becomes `stale`; a latest genuine failure still wins over an older awaiting run.
- Awaiting reasons are in sync logs and CLI output; `SourceRun.issues` counts issue + awaiting scopes. `SourceRun.error`
  remains null for awaiting-only runs.

## 9. Season rollover runbook (2026 -> 2027)
1. **Preconditions:** CI is green on the release; migration `0010` has been applied (or will run in the workflow);
   `SOURCE_HEALTHY_MAX_AGE_MINUTES=480` (or left unset to use the default). Do not run `--fixtures` in production.
2. **Verify locally / in CI first:** run the rollover and awaiting regression suites against a disposable database:
   ```bash
   cd apps/api
   pytest tests/test_source_outcomes.py tests/test_parsers.py tests/test_entry_parsers.py tests/test_f1_roster.py tests/test_reliability.py tests/test_ops.py
   ```
   They cover mixed publication states, repeated syncs, genuine failures, recovery and season rollover without touching
   production.
3. **Run live syncs** (manual workflow or `gridline sync` per source with the direct URL). Expected 2027 pre-season
   behavior before publication:
   - **Formula 1:** 2027 race pages parse (`success`/`partial`); the roster run reports `AWAITING` for the empty 2027
     standings table and does not import prior-year team pages. Existing 2026 schedule/roster rows are untouched.
   - **WEC:** 2027 race pages whose official calendar endpoints return 404 report `AWAITING` (race HTML preserved);
     2027 entries report `AWAITING` for the empty Grid race selector. Existing 2026 sessions/entries are untouched.
   - **GTWC:** 2027 event pages with empty timetable shells and the all-`Not available` entry-list index report
     `AWAITING`; existing 2026 sessions/entries are untouched.
   - Any `FAILED` result must be investigated before proceeding; inspect `source_runs.error` (it includes the parser
     issue summary) and the structured sync logs. Do not manually delete or cancel stored data to "fix" a failure.
4. **Verify production state:**
   - `/api/sources/health`: expected statuses are `awaiting_publication` (fresh awaiting), `healthy`/`degraded`, or
     `stale`/`failing` only if a genuine failure occurred. Confirm `entries.status` and `last_error`.
   - `/api/series`, `/api/weekend?tz=...`, `/sources` and existing calendar feeds still serve the previous season's data
     with unchanged UIDs; no spike in cancelled sessions.
   - SQL smoke check (read-only):
     ```sql
     SELECT source_id, kind, mode, status, records_seen, records_changed, issues, error, started_at
     FROM source_runs ORDER BY started_at DESC LIMIT 20;
     ```
     Expect `awaiting_publication` rows with `records_seen = 0`, `error IS NULL`, and no destructive `SessionChange`
     cancellations for awaiting events.
5. **After publication:** the next scheduled or manual sync moves a source from `awaiting_publication` to
   `success`/`partial`, inserts/updates sessions and entries in place (stable event/session IDs and calendar UIDs), and
   leaves other seasons intact. Repeated runs while awaiting are idempotent; no manual cleanup is needed.

## 10. Rollback / recovery
- Bad deployment: Vercel → Deployments → previous good deployment → *Promote to Production* (instant; data unaffected).
- Bad migration: restore from a Neon branch/point-in-time restore taken before it; migrations are additive. Note that
  `0010` downgrade back to `VARCHAR(10)` will fail if any `source_runs.status = 'awaiting_publication'` rows exist; do
  not downgrade below `0010` while those rows are present (keep the widened column or restore a branch).
- Bad data: re-run the sync (it only moves data toward the official source). Source outage or unpublished schedules:
  previous data stays and `/api/sources/health` shows `awaiting_publication` (fresh) or `stale`/`failing`.
- API cannot reach the DB: check the pooled URL and Neon endpoint status; `/api/health` answers 503 when the database is down.

## 11. Trigger a sync manually
GitHub → Actions → *production-sync* → *Run workflow*, or `gh workflow run production-sync.yml` and `gh run watch`.
The public workflow is a manual template; the maintained schedule lives in the private operations repository
(`17 */6 * * *` UTC). Runs never overlap (concurrency group + the `sync_leases` database lease: heartbeat 60 s, TTL
300 s, auto-recovers after a crash). Release pinning, monitoring and canonical URL corrections for that private
repository are covered by the separate operations proposal and require explicit approval; this document does not
authorize changes to the private repository or its environment variables.
