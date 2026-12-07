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

For a fresh app, create an empty libSQL database instead; skip `backup` and the migration comparison below.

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

This command applies the current schema version (`4`, which adds hashed account recovery and password-reset auditing alongside source health, search and queue tables) non-destructively: existing accounts, resumes, agents, runs, jobs, saved matches, roles, employer connections, and employer submissions are preserved. Running the web app or queue worker against an older schema (such as a version-2 database missing `source_health`) is rejected at startup until `tools/deploy_db.py init` has updated the schema.

If you uploaded a snapshot, compare the durable data before enabling the website. Replace the path with the actual exported file:

```powershell
.\.venv\Scripts\python.exe tools\deploy_db.py verify --env-file .env.deploy --source ".local\exports\jobhunt-YOUR-TIMESTAMP.sqlite"
```

The comparison checks complete account, agent, run, job, saved-match, role, connection and employer-request rows. It does not print their private contents. Schema initialization adds missing tables and preserves existing application data. Cached employer connection health may be refreshed. Browser sessions, rate counters and old execution-duration fields are intentionally not copied/preserved.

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
