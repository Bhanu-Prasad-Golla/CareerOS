# CareerPilot AI

Personal AI career automation system for **Bhanu Prasad Golla**: job search across
Germany/Europe, job matching, ATS-friendly CVs and cover letters, application
tracking, and LinkedIn assistance.

> **Core rule:** the system uses ONLY the approved Master CV and facts the user
> explicitly confirms. It never invents qualifications. When information is missing,
> it records a question for the user instead of guessing.

## Current status: Phase 1 (foundation)

| Done in Phase 1 | Not yet built |
|---|---|
| Project structure, configuration | Job search |
| SQLite database (jobs, applications, CV versions, ...) | CV parsing and job matching |
| Private Master CV folder + registration | CV / cover letter generation |
| Agent base class with "ask the user" mechanism | Application submission (will always require approval) |
| Automated tests | LinkedIn features |

## Project layout

```
CareerPilot_AI/
├── careerpilot/              Application code
│   ├── cli.py                Commands (init, status, register-cv)
│   ├── config.py             Folder and database locations
│   ├── database/db.py        SQLite schema and connection
│   ├── profile/master_cv.py  Finding and registering the Master CV
│   └── agents/base.py        Base class for all future agents
├── tests/                    Automated tests (pytest)
├── private/                  PRIVATE, excluded from Git
│   ├── master_cv/            Put your approved Master CV here
│   └── generated/            Future job-specific CVs and cover letters
├── data/                     PRIVATE, excluded from Git: careerpilot.db
├── .gitignore
├── pyproject.toml
└── requirements-dev.txt
```

## Setup (Windows, PowerShell)

Requires Python 3.11 or newer.

```powershell
cd "C:\Users\BHANU PRASAD\CareerPilot_AI"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
```

If PowerShell blocks `Activate.ps1`, run this once:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

## Usage

```powershell
python -m careerpilot init          # create folders and the database
python -m careerpilot status        # show what is set up
python -m careerpilot register-cv   # register your Master CV (asks you to confirm)
python -m careerpilot import-facts private/career_facts.json   # save approved career facts
python -m careerpilot facts         # list saved facts (--public-only hides private ones)
python -m careerpilot questions     # list open questions for you (--all includes answered)
```

### Career Knowledge Base
Approved facts live in `private/career_facts.json` (excluded from Git) and are saved to the
`profile_facts` table. Each fact is classified as `master_cv` (stated in the CV) or
`user_confirmed` (confirmed by the user); private facts (visa, availability, CV rules) are never
shown on CVs. Approved facts are never overwritten silently: changing one makes the import fail.

### Adding your Master CV

1. Copy your approved Master CV (`.pdf`, `.docx`, `.md` or `.txt`) into `private\master_cv\`.
2. Run `python -m careerpilot register-cv` and confirm with `y`.
3. Check with `python -m careerpilot status`.

If the folder holds more than one CV file, choose one: `register-cv --file MyCV.pdf`.

## Phase 2: Job Discovery Agent

```powershell
python -m careerpilot search                    # read all ENABLED sources, store, score
python -m careerpilot search --source manual    # only one source
python -m careerpilot shortlist                 # ranked list (filters: --type --country --min-score --limit)
python -m careerpilot job 12                    # explain the score of job 12 (--full shows the text)
python -m careerpilot rescore                   # re-score after your facts change
```

The agent only **reads** job postings. It never applies, logs in or contacts anyone.

### Sources (`config/search.toml`, all online sources disabled by default)
| Source | Access method | Needs |
|---|---|---|
| `manual` | Text files you save in `private\job_inbox\` (LinkedIn, Indeed, StepStone, anything) | nothing |
| `bundesagentur` | Public Jobsuche REST API v6 (jobsuche.api.bund.dev): keyword, city and employer searches | nothing; **live-verified** |
| `smartrecruiters` | Public postings API: Bosch Group (incl. ETAS), Continental | nothing; **live-verified** |
| `adzuna` | Official developer API, DE + EU countries | free key in env vars; prepared, **disabled** |
| `greenhouse` / `lever` / `personio` | Public job feeds companies publish | company identifiers; none of the target companies use them |
| `rss` | RSS/Atom feeds; robots.txt checked | feed URLs; none found for the target portals |

How each target company and research organisation is covered: `config/company_sources.md`.

### Shortlist layout
`shortlist` shows two sections: **PRIORITY** (master's thesis, internship, Werkstudent)
and **FUTURE OPPORTUNITIES** (full-time/graduate roles, kept but flagged: verify start
date, availability and work authorisation; eligibility is never assumed). Jobs where
fluent German is clearly mandatory are listed separately (`--show-language-mismatch`).

Every job records its **source URL and discovery date** per source (`job <ID>`), and a
**record status**: `verified` = link to the specific posting + full description;
`incomplete` = something is missing (the reason is shown).

`python -m careerpilot remove-source adzuna` deletes all data obtained from a source
(required by Adzuna's terms if access ends). Career facts are never touched.

LinkedIn, Indeed and StepStone offer no job-search API for individuals and forbid
scraping, so they are **only** supported through the manual inbox. Example file
`private\job_inbox\linkedin_acme_fpga.txt`:

```
Title: FPGA Working Student (m/w/d)
Company: Acme GmbH
Location: Munich, Germany
URL: https://www.linkedin.com/jobs/view/123
Source: linkedin
Deadline: 2026-12-01

<paste the full job description here>
```

### LinkedIn, Indeed, StepStone, XING, Glassdoor, EURES, EURAXESS: alerts and links
These platforms offer no permitted automated search, so CareerPilot never visits them.
Use their own **job-alert emails** and **links you choose**:

1. On the platform, create a job alert (e.g. LinkedIn: search "Werkstudent FPGA", filter
   Germany, switch on **Job alert**, choose daily email).
2. Save each alert email as a file into `private\job_inbox\alerts\`
   (Gmail: open the email, ⋮ → *Download message* → `.eml`; Outlook: *File → Save as*).
   `.html` or `.txt` copies of the email body also work.
3. Or paste posting links into `private\job_inbox\links.txt`, one per line:
   `https://www.linkedin.com/jobs/view/4012345678/ | FPGA Intern | Example GmbH | Ulm`
4. Run `python -m careerpilot search` (sources `alerts` and `links`).

Links are normalised to the platform's official posting URL (tracking removed) and
stored as the application link. Alerts contain no full description, so such jobs are
`incomplete`; for a good match, copy the description into a `.txt` file (manual inbox).

### Coverage report and daily run
```powershell
python -m careerpilot sources       # coverage per source, last successful sync, top 20
python -m careerpilot daily         # one full run + log in data\logs\ (no applications touched)
```
A source is reported as **live (verified)** only after a successful run that returned
jobs; this is read from the sync log, never assumed. HTTP responses are cached for
`cache_hours` (default 6) in `data\cache\`; `search --no-cache` bypasses the cache.

**Scheduling is not enabled.** After you approve, it could be added to Windows Task
Scheduler, for example (do not run until approved):
```powershell
schtasks /Create /TN "CareerPilot daily discovery" /SC DAILY /ST 07:30 `
  /TR "\"C:\Users\BHANU PRASAD\CareerPilot_AI\scripts\run_daily.cmd\""
```

### Freshness and the "New Jobs — Last 24 Hours" view
```powershell
python -m careerpilot dashboard --new-24h      # New Jobs — Last 24 Hours (P1)
python -m careerpilot dashboard                # all A-C jobs with freshness, deadline, status
python -m careerpilot dashboard --priority P2 --priority P3
python -m careerpilot shortlist --new-24h
python -m careerpilot scan                     # fresh-jobs scan (designed for every 4 h)
```
| Priority | Original posting age |
|---|---|
| P1 | 0–24 h |
| P2 | 24–48 h |
| P3 | 2–7 days |
| P4 | 8–14 days |
| P5 | > 14 days |
| Unknown | no reliable posting date (missing, unreadable or in the future) — never guessed |

- Only the **original publication date** counts; the source field it came from is
  stored as evidence. Update and re-publication dates are stored separately and never
  make a job "new". If sources disagree, the earliest original date wins.
- Stored in **UTC**, displayed in **Europe/Berlin**; age is computed at display time.
- Sources that give only a date (e.g. Bundesagentur) cover a whole Berlin day, so the
  **oldest possible age** decides: "today" can be P1, "yesterday" is at best P2.
- **Ranking:** category (A > B > C) first, then thesis/internship/Werkstudent before
  full-time, then score + freshness bonus (P1 +10 … P4 +1) + deadline bonus (≤ 7 days
  +5). A new but weaker job can never overtake a better-qualified category.

**Fresh-jobs scan** (`scan`): asks sources only for postings of the last day, uses a
smaller term budget, skips an online source searched less than 3.5 h ago, and reuses
cached responses (settings in `[schedule]`, `config/search.toml`). **Not scheduled.**
After your approval it could run every 4 hours, e.g.:
```powershell
schtasks /Create /TN "CareerPilot fresh scan" /SC HOURLY /MO 4 `
  /TR "\"C:\Users\BHANU PRASAD\CareerPilot_AI\scripts\run_scan.cmd\""
```

### Tailored CV + cover letter drafts (never submitted)
```powershell
python -m careerpilot prepare --p1          # high-quality P1 matches (A/B, score >= 75)
python -m careerpilot prepare 540 513       # specific jobs
python -m careerpilot queue                 # application queue, awaiting your approval
```
- German-style layout, English language, A4 PDF, **1 page preferred, max. 2** (least
  relevant bullets/projects dropped automatically; >= 4 bullets kept where possible).
- Content comes **only** from approved, non-private facts; team work is labelled
  "Team project - own contribution"; excluded terms (CIARA, TOEFL) never appear.
  No photo, birth date, nationality, visa or work-permit details; location is always
  "Bremen, Germany" (settings in `config/cv.toml`).
- Cover letter (English) for category A/B; it states only verified content.
- Each package: `private\generated\<date>_job<ID>_<company>\` with CV, cover letter,
  `job_snapshot.txt` (full posting, source URL, original publication date) and
  `evidence.json` (every printed line -> approved fact ID). New versions get `_v2`, `_v3`.
- Database: `cv_versions`, `cover_letters`, `applications` (status `awaiting_approval`,
  not approved). One application per job. **Nothing is ever submitted** by these commands.
- Wording comes from the facts; refine it together with Claude Code before use.

### Application-form automation (Playwright) - with approval gates
```powershell
python -m careerpilot answers set first_name "..."     # personal info YOU provide (never guessed)
python -m careerpilot docs add transcript C:\path\Notenspiegel.pdf
python -m careerpilot apply inspect 540                # read the form: types/uploads nothing
python -m careerpilot apply fill 540 --show --accept-declarations   # approved apps only;
                                                       # stops BEFORE submit, screenshots
python -m careerpilot apply submit 540 --authorize "SUBMIT JOB 540" ...  # after your review
```
- `fill` needs an **approved** application; required declarations (privacy consent …) are
  ticked only with `--accept-declarations`; sensitive documents (residence/work permit,
  passport, ID) only with `--approve-sensitive residence_permit` for that run.
- `submit` needs the exact phrase **and** a reviewed `fill` run of the same document
  versions. It is marked **submitted only if a confirmation message is detected**
  (timestamp, confirmation text/reference, uploaded file fingerprints, screenshots).
- Always stops for CAPTCHA, login/MFA, assessments, HTTP 401/403/429 or "access denied",
  validation errors, unknown required fields and missing documents/information.
- Note: uploading a CV can already transmit it to the employer's system, even before
  submitting - `inspect` therefore never uploads.

### Manual submission (platforms that block automation, e.g. SmartRecruiters)
```powershell
python -m careerpilot sheet 540        # one page: link, approved documents (+fingerprints),
                                       # field answers, requested documents, what's missing
python -m careerpilot record-submission 540 --via SmartRecruiters `
    --confirmation "Bosch confirmation e-mail, reference ..." `
    --confirmation-file C:\path\confirmation.eml --at "2026-11-04 14:30"
```
A submission is recorded **only with confirmation evidence** (text/reference and/or a saved
confirmation e-mail or screenshot, copied into `privatepplications\`), only for approved
applications, never twice, never with a future time. Times are entered in Berlin time and
stored in UTC; the fingerprints of the approved CV and cover letter are stored with it.

### Skill-based search
Search terms are **generated from your approved facts**, not from a fixed role list:
verified skills and degree fields make each of ~22 engineering disciplines *core*,
*adjacent* or *not relevant* (`python -m careerpilot terms` shows the evidence). Core
and adjacent disciplines produce German + English terms combined with job types
(Praktikum, Werkstudent, Masterarbeit, Trainee, Internship, ...). Each run uses a
rotating budget (`generated_query_budget`), least-recently-used first.
After each run, **controlled expansion** learns from real results: recurring title
phrases of A/B jobs become new terms, Bundesagentur employers with >= 2 A/B jobs join
the employer watch (both capped per run), and terms that keep finding nothing are paused.

### Match categories (decided by rules) and score (ranking only)
| Category | Meaning |
|---|---|
| **A** Strong match | >= 75% of the *mandatory* skills verified (>= 3 recognised), education fits, no language gap |
| **B** Good match | >= 50% of mandatory skills verified, or a relevant field with no specific skills stated |
| **C** Stretch | relevant, but important requirements are missing (e.g. the field's core skill, fluent German) |
| **D** Unsuitable | degree mismatch, explicitly mandatory fluent German, senior role, far more experience, completed Master's required, mandatory-only internship, > 20 h/week, expired, outside Europe, non-engineering role, or unrelated |

Requirements are split into mandatory ("Dein Profil", "Requirements", ...),
nice-to-have ("von Vorteil", "a plus", ...) and tasks. The score (mandatory skills 40 ·
other skills 10 · education 15 · discipline 10 · job type 10 · location 5 · language 10,
minus penalties) only ranks jobs **inside** a category, so it cannot hide a missing
mandatory requirement. Skills come **only** from approved, non-private facts; interests
and team work never count; anything else a posting asks for is listed as
"not in your verified facts", never assumed.

## Privacy and security

- `private/`, `data/`, `*.db`, `*.pdf`, `*.docx`, `.env` and credential files are in `.gitignore`.
- To keep private data outside the project folder (for example one that is not cloud-synced),
  set environment variables before running:
  ```powershell
  $env:CAREERPILOT_PRIVATE_DIR = "D:\CareerPilotPrivate"
  $env:CAREERPILOT_DATA_DIR    = "D:\CareerPilotPrivate\data"
  ```
- Optional: limit the private folder to your Windows user only:
  ```powershell
  icacls private /inheritance:r /grant:r "$($env:USERNAME):(OI)(CI)F"
  ```
- The database blocks any application marked `approved` or `submitted` unless
  `approved_by_user = 1`.

## Interactive search responsiveness

`python -m careerpilot search` shows saved matches immediately, then source results
as they are saved and scored. Saved records are explicitly labelled as not freshly
verified. The preview focuses on internships, Master's theses and working-student
roles. Submitted jobs and passed deadlines are omitted; full-time roles remain
available in shortlist.
It first shows dated matches within seven days; only if none qualify does it show
the 8-30-day fallback. Older and unknown-date jobs stay in the saved shortlist.
Existing qualification categories and ranking within each preview tier are retained.

Normal search uses a limited sweep: Bundesagentur selects 10 rotating generated
terms and at most 40 total searches; Bundesagentur, SmartRecruiters, Workday,
Greenhouse and Personio have 90-second soft source budgets. Omitted searches and
details are reported as PARTIAL, never as complete coverage. A running network
request and its bounded retries can exceed the soft budget. Other connector types
retain their normal limits. Sources still respect their existing rate limits.

Use `python -m careerpilot search --full` for the broader sweep, or add `--source`
to check a particular source. `--limit 10` controls display size, not storage.
`daily` and `scan` retain their existing scope. No applications are created or sent
by search. Current employer availability must still be verified before applying.

## Running tests

```powershell
python -m pytest
```

Tests use temporary folders and never touch your real CV or database.
