# JobHunt Development Prompt

Copy this prompt into your next coding session:

```text
Continue developing my existing JobHunt application.

Project location: D:\Project\JobHunt
Keep it separate from PrepAtoZ and the Interview prep project.

Understand the existing implementation before making changes. Preserve accounts, resumes, agents, saved jobs, employer requests and search history. Never expose .env files, tokens, passwords or private database contents.

WHAT WE ARE BUILDING

JobHunt is a resume-aware job discovery platform with:

• Classic Search: users directly select role, location, posting date, experience and workplace filters.
• Agent Search: users upload a resume inside the integrated chat, describe requirements, review suggested filters and confirm the search.
• One agent per account. Users must delete the existing agent before creating another.
• Relevant jobs ranked using evidence from job responsibilities and the user's resume.
• Multiple openings from one organisation grouped into a compact card deck with next/previous controls.
• Saved jobs, application tracking, account settings and an administrator review queue for submitted employers.

CURRENT IMPLEMENTATION

The app uses FastAPI, vanilla JavaScript/CSS and local SQLite.

Deployment preparation has added:
• Turso libSQL access over HTTPS.
• Vercel Queues for durable background searches.
• Database-backed worker ownership and duplicate-delivery protection.
• Cancellation shared across workers.
• Migration, backup and verification tools.
• Vercel configuration, dependency locks and a deployment allowlist.

The previous implementation reported 73 passing tests. Recheck the current code before relying on that result.

Live Turso connectivity and the actual Vercel deployment still need verification. Read DEPLOYMENT.md. Do not assume the app has already been deployed.

Important files include:
app/main.py
app/db.py
app/service.py
app/matching.py
app/alignment.py
app/parsing.py
app/source_cache.py
app/search_queue.py
app/queue_worker.py
app/turso.py
static/app.js
static/refined.css
tools/deploy_db.py
vercel.json
pyproject.toml
DEPLOYMENT.md

MAIN NEXT TASK: EXPAND JOB DISCOVERY AND TRAVERSAL

Build a broader, continuously refreshed employer-job index. Audit existing connectors before adding duplicates.

Expand verified coverage across platforms such as:
• Greenhouse, Lever and Ashby.
• Workday and SmartRecruiters.
• Oracle Recruiting Cloud.
• Phenom, Rippling, Keka, Darwinbox and other employer career systems where public access is available.
• Direct employer career websites.
• Public sitemaps, JobPosting JSON-LD and documented public job feeds.

Prioritise employers and platforms that are currently missing or unreliable. Examples include banks, consulting companies, technology companies, startups and service companies such as JPMorgan Chase, American Express, Bank of America, Fidelity, HSBC, Barclays, IDFC FIRST Bank, Amazon, Oracle, SAP, Infosys, HCLTech, TCS, Accenture, PwC and EY.

Do not claim an employer is working merely because its name or career URL is in a directory.

For each connector:
1. Discover and validate the correct employer board or tenant.
2. Traverse supported pagination, cursors, locations and category pages.
3. Fetch complete job details when search results contain only summaries.
4. Extract original publication dates, locations, responsibilities, required experience, skills, employer identity and application links.
5. Record coverage status and actionable failure reasons internally.
6. Retry transient failures with bounded backoff.
7. Detect closed or removed jobs without treating one failed request as proof of closure.
8. Deduplicate postings while preserving distinct requisitions and locations.

Use permitted public endpoints, structured data and authorised integrations. Identify sources requiring an API agreement or login instead of inventing access or bypassing protections.

Aim for broad, measurable coverage. Do not promise every opening from every organisation.

SEARCH QUALITY REQUIREMENTS

My latest confirmed comparison filters were:
• GenAI Engineer and closely aligned development roles.
• India.
• Last 24 hours.
• Compatibility with 2.1 years of experience.

Preserve each user's confirmed filters. Never silently widen the date window, experience range or location to increase results.

An incidental "AI" mention must not qualify a job. Evaluate actual responsibilities and substantive resume overlap.

Distinguish:
• Building/integrating LLM applications from merely using AI coding assistants.
• Development responsibilities from company marketing or optional familiarity.
• Mandatory experience from preferred experience.
• Publication dates from update, discovery and record-creation dates.

Recognise standalone requirements such as "5+ years". Clearly flag unspecified experience; do not assume compatibility.

Explain why a job matched or was excluded. Keep earlier discoveries available separately, with accurate counters and exclusion reasons.

PERFORMANCE

Use a shared indexed job catalogue with incremental employer refreshes so searches can return cached, revalidated matches quickly.

Separate ingestion from user-facing retrieval. Use bounded concurrency, reusable details, checkpoints and durable queued work. Avoid rescanning every employer from scratch for every user search.

Ensure cloud tasks fit Vercel function limits and can resume safely after retries or interruption. Keep private resume data out of queue messages and public discovery requests.

UI REQUIREMENTS

Preserve the current professional design and distinct JobHunt branding.

Keep:
• Refresh with confirmed filters.
• Working collapsible navigation and account dropdown.
• Compact organisation card decks.
• Clear loading, partial-result and empty states.
• Mobile-friendly controls.
• Original employer application links.

Hide technical source inventories from the main user interface. Do not display execution durations. Keep source diagnostics available internally for administration.

DEPLOYMENT AND VALIDATION

Complete and verify Turso/Vercel setup without overwriting existing data. Keep database and provider credentials server-side.

Test meaningful failure cases: pagination gaps, duplicates, stale dates, irrelevant AI mentions, experience extraction, partial outages, worker retries, cancellation and account isolation.

Use real employer examples to demonstrate improved coverage. Report verified connectors, unavailable sources, remaining gaps and the exact deployment steps still required.

Proceed with the authorised implementation and routine fixes. Ask only for genuinely missing credentials or consequential decisions, and never request secrets in chat.
```
