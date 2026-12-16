# JobHunt

A separate, local-first job-search platform. Source lives entirely in `D:\Project\JobHunt`; it shares no credentials, database, resume content or accounts with PrepAtoZ.

## Start

Python 3.12+ is required. In PowerShell:

```powershell
cd D:\Project\JobHunt
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

Open **http://127.0.0.1:4280**. The startup script creates an isolated environment if needed. On another machine you can also install with `python -m pip install -r requirements.lock` in an activated environment.

## NVIDIA setup

Recommended initial model: **`nvidia/nemotron-3.5-lightning-30b-a3b`**. At the time of implementation NVIDIA lists structured-output support and a prototype hosted endpoint. This recommendation is a starting point for evaluation, not a measured accuracy comparison on your resumes. Provider availability, limits and commercial terms can change.

1. Open https://build.nvidia.com/nvidia/nemotron-3.5-lightning-30b-a3b and sign in.
2. Generate a key with access to the selected endpoint. A key authenticates your account; the model is selected separately in each request.
3. Copy `.env.example` to `.env` if it does not exist.
4. Set `NVIDIA_API_KEY` in the local `.env`; leave `NVIDIA_MODEL` at the recommended value or select another accessible compatible model.
5. Restart the server. The chat offers an opt-in AI parsing checkbox when a key is configured; a real extraction verifies endpoint access.

The NVIDIA key remains on the backend and is never returned to the frontend. Do not commit `.env` or paste keys into chat. Each extraction form explicitly lets the user choose whether their submitted resume text/profile is sent to NVIDIA. Without a key, local text extraction, manual profile review, keyword-based requirements proposals and live board searches work. Local parsing is labeled and is not presented as model reasoning.

The model client requests JSON and validates it with Pydantic. Invalid output fails visibly; no unvalidated model filters are executed. The application's validated code enforces date, experience, location and hard skill filters. Model text never chooses arbitrary network URLs or executes code.

## Search workspace

The initials button opens an account dropdown with Profile & settings and Sign out; guests see Sign in and Create account. Settings update the display name and link to the search profile. The sidebar expands to labelled navigation on desktop and opens as a dismissible drawer on mobile. Source/provider directories and technical coverage controls are hidden from the user interface; employer posting links remain available.

The search page uses a compact top bar with Classic Search and Agent Search modes, inline manual filters, a single-agent search strip, and a responsive card grid. Agent chat opens beside results on desktop and collapses on smaller screens. Card sections show an overview, recognised skills and source evidence. Saved, applied and hidden states live in the private tracker.

Before a live search, the landing feed can display previously discovered public employer listings. These are labelled as cached, can be outdated, and are not silently presented as matches for the visible draft filters. Apply filters to fetch live matches. Registered users can save cached listings without uploading a resume; their saved status and resume remain private. Saving does not create a second agent or a completed search run.

## User journey

1. Register or sign in. Each user gets private server-side session cookies and an independent account.
2. Create the account's single agent. The agent asks for a resume inside the embedded chat beside the results.
3. Upload PDF/DOCX/TXT or paste resume text; review skills and total experience. Scanned PDFs need OCR before upload. Files are processed in memory; extracted text is retained in the private database.
4. Confirm the profile, then describe the job requirements in chat.
5. Review and confirm the proposed filters, including source boards. Local and AI modes both require this review.
6. Reply Yes to apply the proposed filters and automatically run the search. Inspect real source activity and evidence, then save/track jobs or open the employer posting.

Classic Search uses filters across the top and requires no resume. Both modes reuse the same account-owned agent record; switching modes does not create a second agent.

**One agent per account is a SQLite UNIQUE constraint**, including unfinished drafts. Deleting the agent removes its resume text, profile, conversation, filters, runs and application tracking before another can be created. Deletion retains the user account and the shared public job cache. No automatic applications, emails or scheduled scans are performed.

The Refresh button reruns the confirmed search without adding chat messages or changing draft filters. It stays disabled while a search is active. Current AI matches require concrete relevant responsibilities and substantive overlap with the confirmed profile and locally stored resume; an incidental AI mention, company marketing, or coding-assistant use alone is insufficient. Rejected previous results remain in Earlier discoveries with the reason.

## Filter semantics

- Role filters match supported title aliases and evidence in technical responsibilities. GenAI evidence is searched beyond the opening paragraph. Related AI/ML work must also pass the resume-alignment check; unrelated security, QA, platform, and generic software roles are excluded. Custom titles use literal phrase matching.
- Locations are OR'ed; hard skills are AND'ed. Preferred and confirmed resume skills influence a transparent skill-overlap ranking.
- Remote is not worldwide eligibility. Location metadata must explicitly support a selected region; ambiguous remote listings are excluded when a location filter exists. This conservative heuristic is not a work-authorization guarantee.
- The experience window filters the **stated minimum** years: a 3–5-year requirement has minimum 3. Preferred-only experience is treated as unspecified required experience. Optional candidate compatibility checks a confirmed user's years against the extracted range.
- Experience is extracted from wording near experience/background, not from every number in a description. It remains a heuristic: the exact source quote is shown for review. Specialized requirements are not summed into overall experience.
- Rolling windows use current UTC time. Custom start/end dates are inclusive in the browser's local UTC offset at confirmation. The chosen offset is stored with the filters.
- Publication, update and first-discovered timestamps stay separate. An update is never silently treated as a new posting. Unknown publication dates are excluded by default; users can opt in to clearly labeled unknowns.
- Ashby's publishedAt is the **last publication** timestamp, so a republished job is labeled accordingly. No source adapter can universally guarantee a vacancy has never been posted before.
- Missing required years are labelled **Years unspecified**, and senior titles receive a review flag for junior profiles. Unknown experience is included only through the explicit filter setting; inclusion does not confirm compatibility.
- Skill-fit scores use a disclosed deterministic overlap rubric. They are not an ATS score, a probability of employment or an LLM claim of suitability.

## Real sources and coverage

The tracked registry configures **285 default feeds** (275 with verified listing/detail evidence, 6 rate-limited, 3 needing verification and 1 unavailable at the recorded audit). Recorded crawl completeness is 176 complete, 57 partial and 52 unknown. Database-approved employer boards are added separately; those totals depend on the deployment. The app uses public **Greenhouse, Lever, Ashby, SmartRecruiters, Workday, Eightfold (embed/PCSX), Oracle Recruiting Cloud, Rippling, Phenom, Keka, SuccessFactors, TalentBrew, Zoho, Recruitee, Breezy, Workable, Avature and direct employer career pages**, including JPMorgan Chase, Oracle, American Express, Citigroup, Morgan Stanley, PayPal, Bank of America, Barclays, HSBC, IDFC FIRST Bank, Amazon, Microsoft, NVIDIA, Qualcomm, Infosys, HCLTech, Wipro (Oracle Cloud HCM), Capgemini, EY, KPMG, Razorpay, Paytm, Groww and others. PwC's Workday adapter is configured but may be rate-limited. Enabled and verified counts do not guarantee full vacancy inventory; interactive searches are bounded and track completeness separately. TCS remains an interactive-portal check with a direct official link; it is not reported as a successfully fetched job feed. Workday employers on rate-limited clusters and iCIMS/Darwinbox portals gated by anti-bot challenges fail visibly and are not bypassed.

All connected boards can be scanned, or users can select specific boards and add supported employer URLs. Optional public-index discovery sends only role, location and company terms to Bing RSS, discovers additional supported employer boards, and then fetches the actual employer data. An optional backend-only `BRAVE_SEARCH_API_KEY` enables authenticated public web discovery; without it the existing public-index discovery remains available. Resume content is not sent to search indexes. Results are bounded by index availability, adapter pagination and detail budgets; this is not a complete global company index. No demo vacancies are inserted into live results.

Infosys's search-index creation timestamp is not used as a job-publication date. Its undated roles follow the explicit unknown-date filter. The public read-only search configuration is read from the employer's own browser bundle, cached briefly in server memory and never exposed in the UI or committed.

Greenhouse detail lookups recover first publication dates where available, with a visible per-board budget. Source response sizes, concurrency, timeouts and pagination have limits; notices report failures and incomplete date lookups. A successful zero-result scan is distinct from a scan where every source failed. Records are deduplicated by normalized application URL within a scan; distinct employer URLs may still represent related roles.

### Search speed and completeness

Verified public jobs form a local index. Employer snapshots and verified details are reused for 10 minutes across searches; the hard filters are reapplied at the current time. The newest cached matches appear while employer refresh runs concurrently. Backend run records distinguish fresh-cache reads from live requests and retain source notices without execution-duration fields. The UI presents a concise search status and a generic incomplete-results notice without listing source/provider details.

The worker checks up to 10 feeds and 10 job details concurrently. Failed detail requests have short retry deferrals; rate-limited employer feeds respect backoff and Retry-After. HCL pagination starts at page zero and uses its actual response size; missing or capped pages remain visible as coverage notices. Counts of exclusions represent unique jobs, not repeated cache/source checks.

A scan has a 95-second overall budget, 40-second source budget, source pagination caps and up to 100 detail lookups per source. Results are streamed incrementally. These limits avoid a single slow employer blocking all results, but a partial scan is not complete coverage. The app cannot guarantee HiringCafe's counts: it has no equivalent global pre-index, commercial feed, or access to private/login-only boards. LinkedIn, Indeed and Naukri need an authorized integration rather than an invented or bypassed API.

Original applications open on the employer site. Saved/applied/interview labels are manually maintained by the user. Job descriptions can change or close after a scan, so inspect the original before applying.

## Storage and hosting

SQLite data is in `.local/jobhunt.sqlite` and excluded from Git. Passwords use salted scrypt; session tokens are random and only their hashes are stored. Account sessions last up to seven days. Mutations enforce allowed Origin, body limits and account ownership. Registration/login/extraction/search have rate budgets.

Local mode uses one persistent Uvicorn worker and SQLite. Cloud mode uses Turso libSQL over HTTPS plus the official Vercel Queues Python subscriber, with durable handoff, database-backed worker ownership and cross-worker cancellation. Cold starts never reset cloud searches. Credentials stay server-side; local secrets and databases are excluded from deployment.

Follow [DEPLOYMENT.md](DEPLOYMENT.md) for the exact database snapshot/upload, schema initialization, verification, admin setup and Vercel environment/deployment steps. Cloud accounts have not been provisioned or deployed by these code changes. The current local `.env` remains unchanged. Password recovery uses the configured hashed security answer, and administrators can reset passwords after re-authentication. There is no verified-email recovery service.

## Checks

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Tests cover authentication, ownership, duplicate-agent races, deletion/recreation, onboarding order, source adapters, filter/date semantics and search-result persistence. Model extraction requires your configured NVIDIA key to verify against a live endpoint; it is not reported as tested without one.

## Primary references

- https://build.nvidia.com/nvidia/nemotron-3.5-lightning-30b-a3b
- https://docs.api.nvidia.com/nim/reference/llm-apis
- https://docs.greenhouse.io/job-board.html
- https://github.com/Lever/postings-api
- https://developers.ashbyhq.com/docs/public-job-posting-api

- https://developers.smartrecruiters.com/docs/endpoints
- https://developers.smartrecruiters.com/docs/authentication

## Employer directory maintenance

`data/employers.json` contains 738 candidate employers from the MIT-licensed State of ATS 2026 snapshot (revision `7a3224bc1e54b8719776f1c51b274cd201a2c1db`). This is a selected employer sample, not a Fortune 500 ranking or 738 working integrations. Candidate host hints support employer-specific discovery. Only feeds checked against public endpoints enter `data/verified-boards.json`; 67 additional feeds passed the initial live check. Case variants of the same board are deduplicated. See `data/employer-directory-LICENSE.txt` and https://huggingface.co/datasets/kzahiri/state-of-ats-2026 for attribution and limitations.

Amazon posting dates have day precision and are labelled as such in stored evidence; update time is never substituted. Oracle list dates are only hints: detail requests recover the exact publication timestamp and full qualifications before matching. Pagination and detail budgets still apply to broad searches.

The account/navigation browser check is `node tools/account-navigation-qa.cjs` against an isolated server on port 4281. It checks real registration, profile updates, login/logout, sidebar state persistence, hidden source controls, and desktop/mobile layouts without touching the real account database.

## Employer suggestions and administrator review

The sidebar includes Add jobs and My requests. Signed-in users submit a company name, official HTTPS career/job URL, and optional notes. Requests are private to the submitting account and administrators. They are stored in SQLite with pending/approved/rejected status, administrator notes, review time and reviewer. Approval verifies a supported adapter's public feed, then permanently adds the connection; unknown hosts are never fetched automatically. Unsupported or blocked requests remain pending with a clear error. Users see decisions in My requests. This is an in-app admin queue, not an email service.

The one-time local migration grants administrator access to the sole existing account. Public registration never grants admin. For fresh installations or additional administrators, run `python tools/grant-admin.py --email your-registered-email` locally. The review queue is hidden from ordinary users and enforced by server authorization.

All 738 original directory employers have SQLite health records. Additional configured/submitted employers also get records. States include needs_verification, configured, connected, needs_recheck, rate_limited and unavailable. A directory entry is not evidence of a working integration. Administrators can inspect `/api/admin/employers`; source/provider details remain absent from ordinary UI. Counts from feed checks describe the queried listing batch, not total global vacancies.

Keka is supported for public employer subdomains. The page's career-feed identifier is used to retrieve the public active-job feed. PublishedOn is authoritative: ?published since? labels and discovery time are never substituted. Bank of America uses its public job-search endpoint and job-detail structured data. Fidelity's official Workday connection is configured but can return HTTP 429; it is not claimed as live when blocked.

For an unfiltered maintenance inventory across connected feeds, use `python tools/index-employers.py` while the app is running (tables must already exist). `--company "WEQ"` limits the pass to one employer. Maintenance mode removes the interactive pagination caps where supported, retrieves details, stores verified public jobs and reports remaining errors. It can take a long time; unavailable/private feeds and adapters with intrinsic limits remain incomplete. Interactive searches keep their latency and detail budgets. This command is not a scheduled service and does not claim every employer worldwide is indexed.

A reproducible browser check for contributor/admin approval is `node tools/contribution-qa.cjs` against a separate database/server on port 4281. It verifies a real Keka feed approval using test accounts.

Administrators also see a pending-request badge; it refreshes every 30 seconds while the app is open. The latest focused verification checked 117 configured connections, with 104 successful feed responses. Directory records still explicitly identify employers needing integration or verification; complete coverage of all 738 is not implemented.

## Broader discovery and automatic employer verification

JobHunt now combines its direct employer connections with the read-only public Headcount Labs MCP endpoint: https://api.headcountlabs.com/mcp/public. It can return employers outside the imported 738-name directory. The backend sends only public role/location/company/date filters; resumes, names, account emails and profile text are not submitted. Current, complete records with employer posting links are normalised. Publication comes only from `source_posted_at`, never first-seen/update dates. Original hard filters are applied locally. Source-required attribution is preserved.

Anonymous access has small pages and request budgets. Interactive searches retain up to four pages within a time budget; incomplete coverage stays explicit. The public client reuses its session in memory, spaces calls at least 3.1 seconds apart, and shares ten-minute query snapshots. An optional `HEADCOUNTLABS_API_KEY` in the backend `.env` switches this adapter to the authenticated REST API with larger pages. Do not put the key in frontend files or chat. The authenticated path is covered with local logic checks but has not been tested against an account key. JobHunt never enables paid overage or changes billing settings. Consult https://headcountlabs.com/docs/mcp-tools/ and https://headcountlabs.com/docs/rate-limits/ for current limits.

`python tools/verify-employers.py` audits unresolved directory entries. It validates employer identities before automatically connecting matching Greenhouse boards, checks public Workday host configuration, and records exact blockers. Unsupported hosts are not marked connected. The first full audit checked 642 entries and added 11 direct boards; the remaining outcomes were 197 rate-limited, 221 needing an exact career URL, and 213 needing an adapter. These statuses describe direct connections; the supplementary index may still have records for those employers.

Google Apps Script can schedule fetches and maintain a small directory, but it is not a job-data source and has runtime/URL-fetch quotas: https://developers.google.com/apps-script/guides/services/quotas. This Python backend already provides caching, pagination and durable storage. An authorised broad job-data feed is the practical expansion path; no provider guarantees every employer or every job.

## Organisation identities and UI

Each navigation action has a unique icon: search, bookmark, agent, add job, request inbox and administrator shield. Navy and teal tokens style filters, cards, chat, chips and account controls. Public organisation favicons are fetched by `python tools/cache-company-logos.py` from known organisation domains through Google's favicon service and stored in `static/company-logos`. Browsers load only local images. `static/company-branding.json` records the domains; unknown or failed logos fall back to initials. Logos identify the employer and do not imply affiliation with JobHunt.

Latest identity/discovery verification: 90 cached organisation logos, six unique navigation icons, 128 configured employer connections plus one supplementary public job index. Forty-nine regression tests passed. Browser checks covered local logo loading, missing-image fallback, chat styling, four responsive widths, and no third-party browser requests. Automatic verification checks directory evidence; it does not promise complete worldwide job coverage.


### Company decks and retained discoveries

Results are grouped by organisation. Previous and Next opening browse its vacancies without splitting a company between result pages. The card?s separate section controls show the overview, skills and matching evidence. Saved and applied states belong to individual vacancies.

Current matches recheck every retained discovery against the confirmed role, location, date and experience filters, including resume skill overlap when compatibility is enabled. A new refresh cannot hide an earlier match just because it belongs to another run. Earlier discoveries remain in a separate view with the reason they no longer match; they are not represented as newly posted or confirmed available. Employers with unspecified required years remain clearly marked for review.

Search summaries and operational JSON reports omit execution-duration measurements. Startup removes those fields from older stored run summaries. Posting dates, cache freshness and session-expiry timestamps remain functional data.


### Employer coverage and compact results

Verified adapters include IDFC FIRST Bank (Phenom), HSBC public career pages, Birdeye (Rippling), EXL?s separate Oracle tenant, SAP IT Business Systeme and WEQ Technologies (SmartRecruiters). Amazon and Oracle searches combine AI, LLM, machine-learning and Applied Scientist variants and deduplicate requisitions. Public service backoff applies across query versions. Connected sources can still be unavailable or return incomplete pagination; JobHunt does not guarantee HiringCafe?s inventory.

The results contract includes independent current/history counters, including on saved-job and company-filter views. Older API replies fall back to their actual result count and show an unavailable history count instead of zero. Static assets use a versioned URL. Search overview explains historical filter exclusions and opens an individual company?s retained postings. Original publication dates are used; creation/update timestamps are not silently treated as posting timestamps.

Public connector verification and current coverage limits: [CONNECTOR-COVERAGE.md](CONNECTOR-COVERAGE.md).


### Account recovery and quick results

Registration includes password confirmation, strength feedback and one of five recovery questions. Existing users can configure recovery in Profile & settings. Forgotten passwords can be reset using the registered question and answer; answers are stored as salted hashes. Administrators can reset an account after entering their own current password. Resets revoke the target account's sessions and preserve its jobs and profile.

Searches show strict matches from the recent employer index before a full refresh. Common role/date/experience changes use fast local parsing; complex AI requests have a bounded fallback and always produce filters for review. Confirming 2.2 years proposes a 1?3-year range with exact candidate compatibility. See DEPLOYMENT.md for the additive schema-5 migration required before deploying the current update.


Agent matching fixes: conversational requests such as "gen ai jobs matching my profile" resolve to GenAI Engineer roles, confirmed experience drives compatibility, and date-only edits preserve role/location/experience context. Agent defaults suggest India only when supported by the resume's location evidence, and users can edit the proposal. Resume matching is an independent filter so an empty role list cannot silently admit unrelated jobs. Existing manual all-role searches remain available.

The public Execo Zoho careers feed and QAD/MicroStrategy SmartRecruiters feeds were verified before being enabled. Zoho's public embedded data has no authoritative pagination total, so completeness stays unknown. Employer dates are retained with their source precision; date-only records are labelled accordingly rather than presented as exact hours ago. Source failures are isolated and interactive search stores matching candidates instead of rewriting entire unrelated employer feeds.


## Expanding public employer coverage

Public feeds now support dynamic Zoho tenants/regions, Recruitee, Breezy and Workable in addition to the existing ATS platforms. New employers on those platforms do not require custom Python code. A public job URL is only a discovery candidate until its listing and a sample public job detail pass verification.

```powershell
.\.venv\Scripts\python.exe -B tools/expand-sources.py --url https://company.zohorecruit.in/jobs/Careers --apply
.\.venv\Scripts\python.exe -B tools/expand-sources.py --url-file public-career-urls.txt --apply
.\.venv\Scripts\python.exe -B tools/expand-sources.py --discover --region India --limit 60 --apply
```

These examples require actual employer URLs; the placeholder company is not a working source. The tool updates `data/source-registry.json` only after successful public listing/detail checks. Failed candidates remain disabled; a failed probe never disables an established feed. The report is kept under ignored `.local/`.

The production maintenance cron fans out to `jobhunt-inventory` queue deliveries. Each delivery indexes public vacancies independently of user filters, continues job details and source checkpoints across messages, and stores reusable verified descriptions in Turso. A separate delivery discovers and verifies more employer boards before connecting them. Search and inventory use separate consumer groups; no resume is included in inventory messages.

Both search modes read newly indexed vacancies as well as earlier personal matches. Date, location, experience, source selections, hidden jobs and resume relevance still apply. Classic Search exposes technical resume matching separately from experience compatibility. No claim of complete internet-wide coverage is made; incomplete, blocked and undated feeds remain distinguishable.


## Indexed search release (16 December 2026)

`APP_VERSION=20261216.1` requires **schema 5**. Classic Search and Refresh query the pre-indexed public catalog with the exact selected role, location, date, workplace, company and experience filters, plus 1-click quick-filter pills, company focus toggles, and exact vs. related match-group tabs without requiring login or starting a blocking crawl. Initial landing defaults show broad recent openings across indexed companies; any user-entered filter remains strictly enforced. Personal resume compatibility still requires a confirmed profile; saving/tracking, employer requests and agent runs require an account. A public role can be saved after login without first uploading a resume.

The index promotes public job fields into searchable columns, adds date/experience/company indexes and FTS5 over titles, skills and descriptions, and backfills existing vacancies without replacing original JSON or personal records. Broad browsing counts and paginates companies in SQL; targeted queries use full-text candidate retrieval followed by the same strict evidence checks as agent search. There is no unfiltered 3,000-row sample. Company decks retain filtered openings; large descriptions load on demand. No source inventory or execution-duration metrics are rendered.

Agent index seeding uses the same structured candidate query and retains eligible active vacancies during failed refreshes; publication dates and all confirmed filters remain enforced. The background inventory retains failed details across queue deliveries, bounds retries and tracks cumulative unique coverage. Only two distinct, complete, error-free source inventories can deactivate an absent job. Partial/unknown/failed crawls never increment absence counts; a verified reappearance reactivates the listing. Saved/application history is retained. Historical source-health rows are seeded without replacing fresher runtime evidence.

The release does not claim full market coverage or current cloud verification. Fresh postings require successful background inventory runs after deployment. See [DEPLOYMENT.md](DEPLOYMENT.md) for the migration, verification, first inventory refresh and rollback checklist.
