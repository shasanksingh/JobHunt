# Deploy JobHunt with Turso and Vercel

Run the commands below in a **local PowerShell terminal**, from `D:\Project\JobHunt`. Database initialization is not a Vercel build command. No cloud database has been created or modified by these changes.

The source now supports Turso **libSQL over HTTPS** and the official Vercel Python Queues SDK. The new TursoDB engine is a different database protocol; select **libSQL / SQLite-compatible** when creating this app's database. Keep JobHunt separate from the PrepAtoZ database.

## 1. Choose existing data or a fresh database

To preserve current accounts, passwords, resumes, agent filters, jobs and saved states, finish/cancel active searches and create a consistent snapshot:

```powershell
cd D:\Project\JobHunt
.\.venv\Scripts\python.exe tools\deploy_db.py backup
```

The command prints a private `.local\exports\jobhunt-<timestamp>.sqlite` path. In Turso, create a new **jobhunt** database using **Upload SQLite File**, and upload that snapshot. Do not upload the database to GitHub or include it in the app deployment. Keep the original local database as a rollback copy. The snapshot deliberately clears browser sessions and rate-limit records; sign in again after migration.

For a fresh app, create an empty libSQL database instead. For an existing production database, keep using it: take a provider backup before the additive migration, and do not replace it with a local snapshot. The upload procedure above is only for an initial migration into a new database.

Create a database-scoped read/write authentication token and copy the database URL. These are server-side values, not frontend settings.

## 2. Initialize or migrate the schema locally

Create the ignored file `.env.deploy` in the project root containing:

```dotenv
TURSO_DATABASE_URL=libsql://YOUR-DATABASE.turso.io
TURSO_AUTH_TOKEN=YOUR_DATABASE_TOKEN
```

Do not paste credentials into chat. The file is excluded by both Git and the deployment allowlist.

```powershell
.\.venv\Scripts\python.exe tools\deploy_db.py init --env-file .env.deploy
```

This command applies the current schema version (`5`, which adds indexed public-job fields, FTS5 search and safe absence tracking while retaining account recovery, source health and queue tables) non-destructively: existing accounts, resumes, agents, runs, jobs, saved matches, roles, employer connections, and employer submissions are preserved. Running the web app or queue worker against an older schema (such as a version-2 database missing `source_health`) is rejected at startup until `tools/deploy_db.py init` has updated the schema.

Verify schema readiness, aggregate table counts, foreign keys and the full-text index before enabling the updated website:

```powershell
.\.venv\Scripts\python.exe tools\deploy_db.py verify --env-file .env.deploy
```

Verification reads aggregate counts and integrity metadata, not private row values. Compare the counts with the pre-migration backup; this is not a byte-for-byte data comparison. Schema initialization adds missing columns/tables and preserves accounts, resumes, agents, runs, jobs, saved/application states, roles, connections, requests and recovery records. It removes expired sessions/rate counters and legacy duration fields from run summaries. Upload snapshots intentionally omit browser sessions; an in-place migration preserves unexpired sessions.

For a fresh database, create the administrator locally. If that account already exists, this grants its admin role without changing its password:

```powershell
.\.venv\Scripts\python.exe tools\deploy_db.py admin --env-file .env.deploy --email YOUR_EMAIL
```

New passwords are requested privately in the terminal; use at least 12 characters. Imported accounts keep their existing passwords and roles.

## 3. Create/link the Vercel project

You can import a private GitHub repository or deploy directly from this folder using the CLI:

```powershell
npx vercel@latest login
npx vercel@latest link
```

Use this folder as the project root. Vercel should detect FastAPI from `app/main.py`. Keep framework/build/install settings at their automatic defaults; **do not use a static output directory or `dist`**, and do not run schema migrations during a build. `pyproject.toml` registers `app.queue_worker` as a private queue subscriber; `uv.lock` pins dependencies.

## 4. Set Vercel environment variables

In **Project Settings → Environment Variables**, add these for **Production** before deploying:

| Key | Value |
| --- | --- |
| `JOBHUNT_DB_BACKEND` | `turso` |
| `SEARCH_BACKEND` | `vercel` |
| `TURSO_DATABASE_URL` | The JobHunt libSQL database URL |
| `TURSO_AUTH_TOKEN` | Its read/write database token; mark as sensitive |
| `APP_ORIGIN` | Exact HTTPS project/custom domain, e.g. `https://YOUR-PROJECT.vercel.app`, without a path |
| `COOKIE_SECURE` | `true` |
| `CRON_SECRET` | A new random secret of at least 32 characters; mark as sensitive |

Generate the cron secret in your local terminal, then copy it directly into Vercel:

```powershell
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
```

Copy optional AI-provider and search-provider settings from your local configuration only if needed: `NVIDIA_API_KEY`, `NVIDIA_MODEL`, `NVIDIA_BASE_URL`, `BRAVE_SEARCH_API_KEY`, `HEADCOUNTLABS_API_KEY`. They stay on the backend. Local resume parsing/search still work without the optional AI key.

Do not use your production database for arbitrary preview deployments. To enable previews, supply separate preview-scoped Turso credentials and initialize that database. For previews, leave `APP_ORIGIN` unset so the app uses Vercel's assigned `VERCEL_URL`. Production should use its stable domain. Update `APP_ORIGIN` and redeploy whenever the canonical domain changes.

## 5. Deploy and check

```powershell
npx vercel@latest deploy --prod
```

The `.vercelignore` allowlist includes application code, public assets/data and configuration only. `.env`, `.local`, private SQLite files, backups, tests and tools are excluded. Alternatively, `python tools\package_deploy.py` produces a source-only ZIP in `.local\exports` for review or transfer; deploy its extracted project with the CLI, rather than treating it as a static ZIP upload.

In Vercel, confirm that both the FastAPI function and the private `app.queue_worker` subscriber were generated. Queues is currently a beta feature; confirm it is available/enabled for your account. Use Fluid compute and check a **300-second function limit** for the search subscriber. `vercel.json` requests this limit for Python functions and includes the public assets.

Open `https://YOUR-PROJECT.vercel.app/api/health`; expect `{"status":"ok",...}`. Then sign in, confirm the migrated agent/profile, refresh a search, and verify that results progress while navigating away and back. Check **Observability → Queues** for `jobhunt-searches` / `jobhunt-search-worker`, retries and failures. Cancel a search and ensure it stays cancelled. Confirm another account cannot see the first account's resume or saved jobs.

Cloud connectivity, queue availability and the actual Vercel build still need this account-level verification. Local tests use the real queue SDK and a protocol-level Turso simulator; they do not substitute for a live cloud smoke test.

## Runtime behavior and recovery

- The API awaits queue acceptance rather than starting an untracked background task. Queue messages contain only a run ID, never a resume or token.
- The database holds a confirmed filter/profile snapshot and a short worker lease. Duplicate deliveries are fenced out, finished runs are skipped, and interrupted deliveries can retry. Match upserts preserve saved/applied states.
- Cancellation is stored in Turso so every worker observes it. A cancelled/deleted run cannot be completed by a late worker. Cold starts only check the schema; they do not reset another worker's search.
- A queue handoff failure returns a retryable error and does not leave the user permanently locked out of searching. An outbox covers a crash between database commit and queue publication.
- `vercel.json` schedules a protected recovery/session-cleanup task once daily, using `CRON_SECRET`. This is a safety net, not the ordinary delivery path. Normal queued failures use automatic queue retries. With a plan supporting frequent cron, you may increase the recovery frequency. A signed-in administrator can also POST `/api/admin/queue/recover` from the same app origin to republish pending handoffs.
- Searches have bounded employer/detail budgets. Remote database latency and employer rate limits can still cause partial results; monitor retry depth and database usage. No claim of complete global job coverage is made.
- Keep the old Vercel deployment available while its queue deliveries are pending; queue messages are associated with the publishing deployment. Do not rotate/remove its database access before its work drains.

## Rollback

The local app still defaults to SQLite and local search tasks. Its existing `.env` was not changed. To roll back locally, use `JOBHUNT_DB_BACKEND=sqlite`, `SEARCH_BACKEND=local` and the original `.local/jobhunt.sqlite`. Keep exported snapshots private. Do not point multiple instances at a local database file. Never overwrite a live Turso database with a stale snapshot; restore into a separate database and verify first.

## Official references

- [Turso SQL-over-HTTP protocol](https://docs.turso.tech/sdk/http/reference)
- [Vercel FastAPI deployment](https://vercel.com/docs/frameworks/backend/fastapi)
- [Vercel Python Queues setup](https://vercel.com/kb/guide/python-and-vercel-queues)
- [Python Queues reference](https://vercel.com/docs/queues/python-sdk)


## December 2 update: faster search and account recovery

Before deploying this update, apply the additive schema-4 migration from your local terminal:

```powershell
cd D:\Project\JobHunt
.\.venv\Scripts\python.exe tools\deploy_db.py init --env-file .env.deploy
```

Existing accounts, passwords, resumes, agents, saved jobs, and admin roles are preserved. New tables store salted recovery-answer hashes and password-reset audit events; a source/time index speeds up job lookups. Existing users must sign in and set a recovery question in **Profile & settings** before using **Forgot password**. A signed-in administrator can reset an account from that same settings screen after entering their current administrator password. The local `tools/reset-password.py` helper remains available for an administrator who cannot sign in.

Deploy the updated source after the migration, then check `/api/health`, registration/confirmation, recovery, and an agent search. The stable production `APP_ORIGIN` must match the domain you open. If the Vercel project automatically deploys Git pushes, arrange migration immediately before the production deployment; older code expects schema 3 and new code expects schema 4.

Filtered matches from the recently verified index are published before queue handoff. A live refresh continues across all configured feeds; this does not widen the date, experience, location or resume-relevance requirements. Unknown posting times remain subject to the existing date policy. The UI does not fall back to an unfiltered public catalog for a configured search agent.

Common role/date/experience changes are parsed locally, even with AI parsing selected. More complex prompts can use the model with a bounded timeout and a reviewable local fallback. Confirming 2.2 years suggests 1?3 years while still checking exact compatibility against 2.2 years. Users can explicitly edit the range.


## December 4 source coverage and snapshot decoding update

No schema migration or new secret is required; this release uses schema 4. Keep the existing `CRON_SECRET` and Vercel queue configuration. The daily `/api/internal/maintenance` cron now publishes one inventory delivery per connected employer to the `jobhunt-inventory` topic, plus a discovery delivery. The subscriber is declared in `app.queue_worker`, alongside the existing personal search subscriber. Inventory concurrency is two; job-detail work and listing checkpoints continue in bounded subsequent deliveries. Existing personal data and tracked application states are preserved.

After deployment, check health version `20261204.1`. Run the existing maintenance cron from Vercel or call its protected endpoint with the configured bearer secret to start the first wider inventory immediately. The response reports `inventory_queued`; a cron response is a handoff confirmation, not proof that every employer was fetched. Inspect source health and queue failures for actual coverage. Employer access restrictions, outages, source pagination and API quotas can still leave gaps.

This release also fixes unpadded base64 BLOB responses from libSQL. The previous decoder could report `Incorrect padding` when loading employer snapshots, causing many otherwise valid sources to fail. Invalid compressed snapshots are now invalidated and fetched again. Do not clear the jobs database or replace Turso with a stale SQLite export to resolve cache failures.


December 7 coverage correction (`20261207.1`): Zoho root boards now follow the canonical career-site name published in their public page configuration, so summary pages no longer lose job descriptions and publication dates. New verified employer feeds include Hammoq, Innefu Labs, Eton Technologies, Empower, Siemens Healthineers and Siemens, plus verified India-focused Ashby/Zoho boards. The Siemens adapter follows public Avature pagination and checks detail identity before indexing. Newest dated inventory rows are processed first. Related ML roles must match documented ML capabilities and remain separately labelled. An advertised experience target's upper end produces a level-review note; an explicit maximum remains enforced, as does every mandatory minimum. No numeric/date filter is silently widened. Configure `CRON_SECRET` as sensitive, redeploy, and invoke the protected maintenance endpoint to verify actual queue fan-out; feed registration alone does not populate the index.


## Current release: schema 5 and compact `job_cards` projection (20261219.1)

This section supersedes the historical schema-3/schema-4 release notes above. Do not run migrations in Vercel's build command. Keep the existing database and take a Turso/provider backup first. Pause new searches/cron delivery during the upgrade window; old code requires its old exact schema version, and new code requires schema 5.

From a local PowerShell terminal in `D:\Project\JobHunt`:

```powershell
.\.venv\Scripts\python.exe tools\deploy_db.py init --env-file .env.deploy
.\.venv\Scripts\python.exe tools\deploy_db.py verify --env-file .env.deploy
```

`init` upgrades v2/v3/v4 in place and backfills only public vacancies into structured search columns and FTS5. It does not reset accounts, profiles, agents, personal runs or saved statuses. `verify` checks the schema, table counts, foreign keys and FTS integrity without loading private account/resume records for comparison. The database must support SQLite **FTS5**; retain this app's **libSQL** database. The separate TursoDB engine has different FTS syntax and is not a drop-in substitute ([libSQL FTS5 implementation](https://github.com/tursodatabase/libsql/tree/main/libsql-sqlite3/ext/fts5), [TursoDB compatibility](https://github.com/tursodatabase/turso/blob/main/COMPAT.md)). Failure to create FTS5 stops migration readiness instead of silently claiming success.

Then deploy this source through the existing Git-connected Vercel project or upload `.local/exports/JobHunt-vercel-source.zip` using your established source deployment workflow. The ZIP is source-only; local databases, secrets, tests and maintenance tools are excluded. These local changes do not automatically update production.

After the production deployment:

1. Confirm `/api/health` returns `20261219.1` and assets use `v=20261219.1`.
2. Browse Classic Search while signed out. Change role, location, experience and date filters; Refresh should re-query the public index without creating a personal run. Login is required when saving/tracking or using a resume profile.
3. Confirm a profile with 2.2 years; the existing agent proposal remains 1?3 years with exact experience compatibility. Check unrelated roles are excluded and unknown dates are not substituted with discovery time.
4. Sign in and confirm saved/application history and one-agent ownership. Delete a test agent and check its saved-search pill disappears immediately. Use separate test accounts, not production personal data, for destructive checks.
5. Invoke the existing protected maintenance endpoint through your local authenticated tooling, or allow Vercel cron to run. Do not paste its bearer secret into chat. Check `inventory_queued`, `jobhunt-inventory` delivery progress and admin source health; queued counts are not proof of complete coverage.
6. Verify complete inventories report cumulative unique counts and retain failed detail payloads. Partial/unknown/error cycles must not expire jobs. Only two distinct complete error-free queue cycles deactivate absent vacancies, preserving saved/application history.

Public search returns only currently indexed eligible vacancies. It cannot fetch new employer records merely by refreshing the page. Freshness and coverage depend on the queue, upstream availability and authoritative publication dates; no HiringCafe-equivalent total is guaranteed.

For rollback, retain the pre-upgrade source and private database backup. Restore into a separate provider database and verify it before switching production. Rolling back only source to schema-4 code against a schema-5 database will fail its readiness check. Never overwrite the live database with a stale local SQLite file.

Local validation for this release is recorded in `.local/exports/schema5-validation.json` (aggregate metadata only). No live credentials were read and no Turso migration or Vercel deployment was performed in this implementation run.


### Diagnose a Turso connection or migration failure

Run these commands locally, not in the Vercel build command:

```powershell
.\.venv\Scripts\python.exe tools\deploy_db.py doctor --env-file .env.deploy --timeout 30
.\.venv\Scripts\python.exe tools\deploy_db.py init --env-file .env.deploy --timeout 120
.\.venv\Scripts\python.exe tools\deploy_db.py verify --env-file .env.deploy --timeout 120
```

`doctor` performs a read-only connection/authentication check and reads only the schema marker. It does not establish write permission or schema integrity. HTTP 401 indicates rejected authentication; 403 indicates denied access; 404 indicates an incorrect or unsupported endpoint; 429 indicates rate limiting. Connection errors and timeouts are reported separately. Error output never includes tokens, response bodies, SQL parameters or private database rows. Do not paste your environment file into chat.

Maintenance defaults to a 120-second read timeout per request; connection establishment remains capped at 15 seconds. Normal application requests retain their 15-second default. A timed-out write is not automatically retried because it may have reached the server. Once connectivity is restored, run the idempotent schema `init` and then `verify`; do not replace the live database or assume that an interrupted migration made no changes.


### Large-database schema-5 migrations

The schema-5 experience/company backfill uses one atomic SQL update per 1,000 public jobs (transferring only title, company and description), instead of a separate remote write per job. It records a versioned checkpoint after each completed page. If a request fails, rerunning `init` resumes from that checkpoint; a page whose response was lost can be safely repeated. Schema readiness advances only after index construction. Original job JSON and account data are preserved.

A successful Vercel build does not prove database readiness. If runtime logs say `Database schema needs updating to version 5`, run `doctor`, then `init`, then `verify` against the production database before deploying. Capture aggregate counts and a recovery timestamp first. Turso documents automatic point-in-time recovery; use the provider recovery mechanism rather than exporting private records unnecessarily: https://docs.turso.tech/features/point-in-time-recovery .

Full-text population also uses bounded SQL-only pages with its own checkpoint. A failed page can be repeated without duplicate search terms; descriptions remain inside Turso during this phase. This avoids a single full-catalog INSERT exceeding the maintenance request timeout. Do not mark the schema ready manually after a timeout; rerun `init` to finish all pages and trigger creation, then run `verify`.

If a full-text write finishes after the client times out, migration recovery reuses that completed index only after comparing its public text with the current job projection. Verification counts the compact FTS document-size records and runs FTS integrity checks, avoiding a full virtual-table document scan just to count rows.
