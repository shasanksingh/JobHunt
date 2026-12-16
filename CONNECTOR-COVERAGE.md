# Current connector and search status — 16 December 2026

Release **20261216.1**, database schema **5**. The registry contains **454 entries**, including **285 active default feeds** and **169 inactive candidates**. Active statuses: **275 verified**, **6 rate-limited**, **3 needing verification**, **1 unavailable**. Recorded crawl completeness: **176 complete**, **57 partial**, **52 unknown**. These are historical registry evidence, not a claim that all feeds were fetched today. Additional database-approved employer connections are deployment-specific.

This release fixes durable queue detail retries, cumulative unique coverage, identity/visibility/expiry checks in older adapters, TalentBrew/SuccessFactors pagination checkpoints, Phenom date precision, Classic Refresh and deleted-agent state. Zoho, Workable, Recruitee, Breezy and Avature participate in round-robin scheduling; Workable and Breezy participate in fast-source scheduling. Missing source-health rows are seeded from historical evidence without replacing runtime telemetry.

Schema 5 adds indexed public job fields and FTS5. Public Classic Search reads the filtered index without login or a blocking HTTP crawl; only personal actions require authentication. Two distinct complete, error-free queue inventories are required to deactivate missing vacancies. Failed/partial/unknown crawls cannot expire jobs. Original job rows and saved/application history remain intact.

No new feed verification or full live inventory was claimed in this code-maintenance pass. Coverage remains bounded by employer access, public feeds, authoritative timestamps and inventory completion. See [DEPLOYMENT.md](DEPLOYMENT.md) for the pending production migration and checks.

Local release validation: **236 pytest tests passed**, **4 Node UI regressions passed**. The local database migrated from schema 3 to 5 with **16,097 public jobs**, all original account/agent/run/match counts preserved, **285** baseline health rows, SQLite integrity `ok` and zero foreign-key errors. Synthetic 16,000-row benchmarks measured approximately 150?160 ms for targeted search and 370 ms for broad browsing on this machine; these are not production latency claims. No live Turso or Vercel changes were performed.

## Historical audits and release notes

The dated records below describe prior snapshots and are retained for audit history; their counts and deployment versions do not override the current summary above.

### Connector completion — 29 November 2026

The interrupted connector expansion is integrated. Candidate employer names are
kept separately from enabled feeds in `data/source-registry.json`. A candidate
URL, successful import, or HTTP 200 login page does not establish a working feed.

## What changed

- Replaced guessed Eightfold endpoints with observed public employer listing
  payloads and the read-only pagination request used by their own career UI.
- Added public iCIMS HTML traversal with `rel=next`, distinct requisition IDs,
  structured job descriptions and publication dates.
- Darwinbox supports public JobPosting HTML and published job links. Candidate
  tenants that return login/error shells remain disabled pending usable evidence.
- Fixed the nonexistent expanded-search helper that broke all three additions.
- Fixed cache isolation between strict and related-role searches.
- Detail requests enforce the employer host, HTTPS, bounded redirects and size.
- Creation/update timestamps are retained separately, never promoted to posting
  dates. Missing dates remain unknown and respect the existing date filters.
- Preserved all earlier feed connections, the broad-index-first search order,
  user accounts, saved jobs, matching rules and deployment configuration.

## Coverage evidence

The initial audit checked 310 configured/candidate entries. 111 returned an
expected public feed response; 66 were rate limited, 66 unavailable, 19 empty
and unconfirmed, and 48 needed employer-specific checks. This is an audit of
endpoints, not a claim that every job from these companies has been indexed.

After correcting and checking the new connectors, the registry has 316 entries:
145 enabled defaults and 171 candidates held out of default searches. The 145
include 124 previously configured defaults and 21 newly verified additions.
Existing database-approved connections are also retained independently.

New additions include Airtable, AppLovin, Celonis, Flexport, Gusto, Relativity,
Samsara, Toast, Linear, Midjourney, CRED, two public SmartRecruiters boards,
Microsoft, Netflix, Eightfold AI, Applied Systems, Ideagen, HealthEdge, RWS and
Hyland. Counts are a point-in-time snapshot; availability can change.

Netflix's public listing/detail check returned 450 postings across its public
board. A filtered connector check returned 168 combined AI/LLM results across
locations. These are source listings, not resume-compatible matches.

Microsoft's initial public listings and JobPosting details work. Its pagination
endpoint returned HTTP 403 (`Not authorized for PCSX`), so those results carry an
incomplete-coverage notice. No restriction is bypassed. Several Workday candidates
returned HTTP 429 and are awaiting a later verification pass. No claim of working
Darwinbox feeds or universal company coverage is made.

## Repeatable verification

Run from the JobHunt root using its virtual environment:

```powershell
.\.venv\Scripts\python.exe tools\audit-sources.py --limit 20
.\.venv\Scripts\python.exe tools\audit-sources.py --source eightfold:netflix --apply
.\.venv\Scripts\python.exe tools\index-employers.py --company Netflix --concurrency 2
.\.venv\Scripts\python.exe -m pytest -q
```

The audit writes `.local/source-audit-report.json`. `--apply` updates the registry
only after actual public listing and sample-detail checks. Restart/redeploy after
registry changes. Failed rechecks retain existing connections and saved jobs.
The index command is a local maintenance job; do not put a long inventory crawl
inside a Vercel web request. Interactive search continues using its bounded search
budget, caches and durable Vercel queue configuration.

## Deployment

`tools/package_deploy.py` includes the new adapters and registry in the existing
source-only Vercel ZIP. Continue with `DEPLOYMENT.md` for Turso and Vercel setup.
No cloud migration or production deployment was performed during this connector
completion. Secrets remain outside the deployment archive.

## Completion checks

All 88 tests passed, including 15 connector regressions. The local app health
check returned version `20261129.1`; the home page returned 200, private agent
access without login returned 401, and `/.env` returned 404. There are 156 total
enabled connections after including the 11 previously approved database entries.
The source-only deployment archive contains 139 files and excludes environment
files and databases. User and agent counts are unchanged.

# Connector audit & expansion — 1 December 2026

## Fixes implemented

- **Eightfold PCSX support (`app/eightfold.py`)**: Microsoft (`apply.careers.microsoft.com`)
  and Eightfold AI (`app.eightfold.ai`) now use the observed public PCSX endpoints
  (`/api/pcsx/search` and `/api/pcsx/position_details`) when `isPcsEnabled` is present,
  resolving the HTTP 403 (`Not authorized for PCSX`) error on `/api/apply/v2/jobs`.
  `postedTs` matches HTML JobPosting `datePosted` (with day vs timestamp precision
  labelled); `creationTs`, `t_create` and `t_update` are kept separate and never
  promoted to publication dates. Legacy `/api/apply/v2/jobs` remains active for portals
  such as Netflix and NetApp.
- **Rippling public ATS API (`app/targeted_employers.py`, `app/enterprise.py`, `app/sources.py`)**:
  Replaced `birdeye.com/careers/` HTML scraping with Rippling's public board API
  (`api.rippling.com/platform/api/ats/v1/board/{slug}/jobs` and per-job details, with
  HTML `__NEXT_DATA__` fallback). `createdOn` stays in `record_created_at` and is never
  treated as `published_at`. Generalized `validate_source` and `source_from_url` for
  verified `rippling:<slug>` boards.
- **Phenom multi-term pagination (`app/targeted_employers.py`)**: Tracked seen IDs per
  search term so overlapping results across `AI` and `LLM` variants no longer trigger
  a false pagination-repeat notice.
- **Oracle & Amazon concurrent pagination (`app/large_employers.py`)**: Added bounded
  concurrency for pages after page 0 and an interactive time budget in `expanded_search`
  so partial results from earlier variants are retained instead of timing out at the
  source-cache budget.
- **Dead/broken entry cleanup**: Disabled `greenhouse:xai` (`active: false`, HTTP 404),
  updated `greenhouse:tripactions` (Navan, 229 verified openings), and removed dead
  guessed Phenom/SuccessFactors placeholders from default lists.

## Verified coverage & remaining gaps (1 December 2026)

- Registry (`data/source-registry.json`): **390** entries (**221** active default feeds,
  **211** verified), plus **11** database-approved connections (**232** total enabled
  connections).
- Verified public boards file (`data/verified-boards.json`): **111** Greenhouse, Lever,
  Ashby and SmartRecruiters entries.
- Newly verified additions across platforms (all backed by live listing and sample
  detail checks):
  - **Eightfold (19)**: Citigroup, Morgan Stanley, PayPal, NVIDIA, Qualcomm, Micron
    Technology, NetApp, Lam Research, Vodafone, Eaton, AstraZeneca, Boston Scientific,
    John Deere, Kraft Heinz, Starbucks, Mercado Libre, Estee Lauder, Whirlpool, SLB.
  - **Oracle Cloud HCM (26)**: Wipro (`oracle:wipro-oci`), KPMG (`oracle:kpmg`),
    Akamai, Fortinet, Honeywell, Emerson, Texas Instruments, Digital Realty, Lazard,
    Cummins, First Solar, IHG, Mayo Clinic, Tenet Healthcare, Molina Healthcare,
    UCSF Health, Macy's, Kroger, Albertsons, American Eagle, Subaru, Yum! Brands,
    Coldwell Banker, International Paper, CSX, Sherwin-Williams.
  - **Greenhouse (11)**: Razorpay (`greenhouse:razorpaysoftwareprivatelimited`),
    Groww, Druva, InMobi, Figma, Pure Storage, SambaNova Systems, Grafana Labs,
    Tailscale, Arize AI, SHEIN.
  - **Ashby (17)**: Anyscale, Supabase, Sentry, Modal, LangChain, Snyk, Character.AI,
    LlamaIndex, ElevenLabs, Pika, Writer, Harvey, Cognition, Sierra, Cerebras,
    ClickUp, Pinecone.
  - **Rippling (2)**: Rippling, Opendoor (plus fixed Birdeye).
  - **Lever (1)**: Paytm.
  - **SmartRecruiters (2)**: Expeditors, Accor.
- **Known gaps & blocks (no bypasses attempted)**:
  - **iCIMS**: Active iCIMS portals returned `HTTP 405` with CloudFront AWS WAF CAPTCHA
    (`x-amzn-waf-action: captcha`); no challenge bypass is attempted.
  - **Darwinbox**: Candidate portals serve a client-side Angular shell protected by
    Cloudflare Turnstile; `darwinbox.BOARDS` remains empty (`[]`).
  - **Workday**: `amadeus` (`wd502`) and `condenast` (`wd115`) returned `HTTP 200`; most
    standard clusters (`wd1`, `wd3`, `wd5`, `wd12`, `wd103`, `wd108`, `wd501`, `wd503`)
    continue to return `HTTP 429` (`66` entries marked `rate_limited`).
  - **EY (`successfactors:ey`)**: Intermittent `RemoteProtocolError` during concurrent
    audit checks.
  - **Unlisted Ashby boards**: `sarvam`, `miro`, `1password`, `runway`, and `weaviate`
    returned zero public listed jobs (`isListed: False`) and remain disabled.

## Verification results

All **100** tests pass (`.\.venv\Scripts\python.exe -m pytest -q`), including **27**
connector regressions covering Eightfold PCSX, Rippling public API, Phenom multi-term
pagination, `expanded_search` partial retention, iCIMS, Darwinbox, host boundaries, and
registry integrity. App version updated to `20261201.1`.

# Connector hardening & completeness audit — 1 December 2026

## Additional defects fixed

- **Detail identity & visibility validation (`app/eightfold.py`, `app/portal_support.py`, `app/targeted_employers.py`)**:
  - `eightfold_detail()` verifies that the returned PCSX `id` matches `job['source_id']`, validates response status/schema, respects `isPrivate`, `isPublished=False`, and closed/expired indicators, and prevents HTML fallback when identity mismatches or a posting is explicitly reported private/closed.
  - `portal_support.detail()` matches canonical slugged JSON-LD URLs (such as Netflix `/careers/job/<id>-...`), extracts nested Schema.org `addressCountry` dict names cleanly, rejects mismatched explicit URLs, and rejects expired `validThrough` postings.
  - Rippling `detail()` validates matching `uuid` and board slug, rejects unlisted/closed items without fallback, and leaves `needs_details=True` (raising an error) if no usable description is returned.
- **Eightfold date precision & location/workplace normalization (`app/eightfold.py`)**:
  - `date_precision` is derived from the raw value format/field semantics (`YYYY-MM-DD` date strings -> `'day'`; epoch timestamps and ISO datetimes including midnight UTC -> `'timestamp'`), never from clock time alone.
  - `_norm_workplace()` supports legacy `work_location_option` / `location_flexibility` alongside `workLocationOption`.
  - `_norm_location()` extracts location text from structured dicts without calling `str(dict)`.
- **Pagination completeness & partial retention (`app/large_employers.py`)**:
  - Added bounded 3-page batching (`_paged_collect`), per-page non-advancing ID detection, incremental variant progress tracking via ContextVar so variant 1 pages survive timeouts, structured `Listings` completeness/total/checkpoint fields, and propagation of `asyncio.CancelledError`.
- **Verification vs. completeness & fair scheduling (`app/db.py`, `app/employers.py`, `app/source_cache.py`, `app/service.py`, `app/main.py`, `tools/audit-sources.py`, `tools/index-employers.py`)**:
  - Added `source_health` persistence tracking `identity_verified`, `listing_detail_verified`, `crawl_completeness` (`complete`/`partial`/`unknown`), `failure_category` (`rate_limited`/`access_blocked`/`schema_changed`/`unavailable`), `publication_date_available`, `last_verified_at`, `last_attempt_at`, `observed_count`, `authoritative_total`, and `notices`.
  - Protected `/api/admin/employers` exposes `source_health` and completeness/failure summaries while `/api/session` keeps `'sources': []`.
  - `service.search()` runs fresh-cached boards first, defers backoff-blocked boards immediately, interleaves live boards round-robin across providers ordered by oldest fetch, separates fast inline-detail feeds from slower detail-fetching feeds, and records `attempted`/`completed`/`partial`/`deferred`/`unavailable` in run summaries without duration fields.

- **Schema migration, identity, completeness & inventory resume fixes (`20261201.3`)**:
  - Bumped `SCHEMA_VERSION` to `'3'` (`app/db.py`, `tools/deploy_db.py`) so `check_schema()` rejects older version-2 databases lacking `source_health` until migrated non-destructively via `init` / `tools/deploy_db.py init`.
  - Updated `enterprise.jsonld_jobs()` and `portal_support.detail()` to separate employer-provided URLs from fallback URLs and reject conflicting explicit JSON-LD `identifier` values while preserving canonical slug handling and structured `PropertyValue` identifiers.
  - Updated `large_employers._paged_collect()` (used by Oracle/Amazon/Eightfold pagination) and `additional_sources.bofa()` to detect premature empty pages, unexplained shortfalls against `authoritative_total`, and parser losses, retaining partial jobs alongside `crawl_completeness='partial'` and retry checkpoints.
  - Updated `app/source_cache.py`, `tools/audit-sources.py`, and `app/service.py` to preserve `'unknown'` completeness when no authoritative proof of full enumeration exists instead of promoting empty-notice runs to `'complete'`.
  - Scoped `tools/index-employers.py` checkpoints to each run ID with atomic file replacement, tracking `listing_completeness` separately from `detail_status`, persisting full `pending_jobs` and `failed_detail_ids` without any 500-item truncation regardless of pagination completeness, merging & deduplicating pending jobs with resumed pages, skipping `fetch_board` when only pending details remain, preserving unresolved work across exceptions/repeated resumes, and reporting cumulative unique `observed` coverage across resumes.

## Separated coverage counts (1 December 2026)

- **Enabled default feeds (`sources.BOARDS`)**: `221` (+ `11` DB-approved = `232` total enabled)
- **Listing + detail verified (`source-registry.json`)**: `211` defaults (+ `11` DB-approved; among defaults: `6` `rate_limited`, `3` `needs_verification`, `1` `unavailable`)
- **Crawl completeness among enabled defaults**: `158` `complete`, `50` `partial` (capped/paginated/shortfall, including `bofa:careers` at `100`/`2066`), `13` `unknown`
- **Tests**: `109` passing (`tests/test_app.py`, `tests/test_connectors.py`, `tests/test_deployment.py`)
- **App version**: `20261201.3`


## December 3 matching and verified feed update

Verified public additions: `zoho:execo` (official Execo careers page links to this Zoho board), `smartrecruiters:QADInc`, and `smartrecruiters:MicroStrategy1`. Successful live listing/detail audits are recorded in `data/source-registry.json`. Zoho supports public embedded listings and identity-checked detail pages for configured employers; arbitrary tenant URLs are not automatically trusted. Public listing totals are unknown on this Zoho page and completeness remains `unknown`. No creation/update timestamp is substituted for a publication date.

These feeds may contain roles outside a requested posting window or experience range. A verified feed is not a guarantee of a matching vacancy. In particular, aggregate job-board recency labels are not used as employer publication evidence.

Resume matching now combines explicit title-level years with body requirements. Junior profiles do not receive senior/principal/staff roles with unverified experience requirements, and specialist stacks explicitly named in the title must overlap the resume. Regression coverage includes the supplied conversation, brokerage exclusions, title ranges, cloud-native tenure and ABAP specializations.


## December 4 expansion

The tracked registry has **274 enabled feeds across 21 provider types**, up from 224 before this expansion. Fifty additional feeds passed live listing and sample detail checks. This is a feed count, not a count of unique employers or a guarantee of complete/current vacancies. New adapters: Recruitee, Breezy and Workable. Zoho now supports public tenant boards across supported regional domains, optional status fields and structured work-experience requirements. Workable widget records require active-public detail validation; creation dates are not used as publication dates.

Discovery now queries supported ATS domains including Zoho, Recruitee, Breezy and Workable and can verify/persist newly found employers. The background shared inventory follows detail and listing continuations. Public feeds without authoritative totals remain `unknown`; parsed rows do not prove whole-board completeness. Existing source and inventory tooling remains available for deeper audits.

A live targeted refresh checked 114 feeds and indexed 271 recent regional public job descriptions; these are public inventory records, not 271 resume matches. Search results must still pass the user's exact filters. Live database snapshot samples confirmed the unpadded-base64 decoding fix.


December 7 comparison audit: verified missing employer connections and corrected Zoho root-to-canonical-site routing. Enabled additions have successful live listing and sample-detail evidence in `data/source-registry.json`; unsuccessful candidates remain disabled. Siemens uses its observed public Avature search and identity-checked HTML details. Related ML evidence can now match a GenAI resume that also documents model training, while pure RAG resumes do not acquire unproven ML expertise. Company introductions are excluded, but common responsibility headings resume task extraction correctly. Advertised target ranges do not impose an unstated maximum; explicit employer maximums and minimums remain hard filters. Publication dates and exact rolling windows remain authoritative, so an aggregator's count is not treated as evidence that every entry qualifies.


The supplementary public MCP index explicitly requests `view: full` with full descriptions; its compact default does not provide the fields the full-record normalizer requires. AI discovery prioritizes technical AI/ML titles to avoid filling small anonymous pages with company-marketing mentions. The total interactive time budget remains bounded, successful earlier pages survive subsequent failures, and page-completion notices report actual successful pages. Anonymous full-description limits and transient upstream failures still prevent this source from being a complete market inventory. Official schema: https://headcountlabs.com/docs/mcp-tools/ .
