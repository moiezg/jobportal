# Job Portal

A private, single-user job-search portal (FastAPI + SQLite, server-rendered). It pulls jobs from public
APIs and company career boards, keeps the ones that fit **your** rules, scores how well each matches your
profile, tailors your resume and cover letter per job, and tracks your applications. Built for a senior
backend engineer in India targeting India (remote / Bangalore) and EU, UK, Australia, NZ roles with visa
sponsorship or relocation, but every rule is editable.

🎯 **Fun fact**: The job sources use **real public APIs** (Adzuna, Himalayas, Remotive, etc.) — no fragile web
scraping. That means stable responses, rate‑limit-friendly calls, and the data you see is exactly what the
providers publish. The only "scraping" is the tiny HTML fetch for Greenhouse/Lever career boards, and even
those are behind official APIs or carefully limited to a few pages.

## Features

- **Job sources** (public APIs and feeds only; no scraping): Arbeitnow (+ UK), Remotive, Remote OK,
  Himalayas (remote jobs open to India), We Work Remotely, Working Nomads, Adzuna (free key), Reed UK (free key),
  and company career boards on Greenhouse, Lever, Ashby, SmartRecruiters, Recruitee and Personio
  (about 50 recommended boards are one click away on **Job rules**).
- **Rules and eligibility**: fits / worth a look / no per job. India: remote anywhere in India or any work
  mode in your home city. Abroad: only with stated visa sponsorship or relocation. Remote "worldwide" jobs are
  checked for text like "US applicants only" or a region in the title. UK employers can be checked against the
  Home Office sponsor register.
- **Scores** (plain rules, no AI): *Match %* (skills, role family, domain, experience) and an estimated
  *Shortlist chance* with reasons. "Best fit first" sorts by them.
- **Tailoring**: an AI provider chain (Claude, ChatGPT, Gemini, Grok, Amazon Ergo on Bedrock, DeepSeek, Qwen,
  OpenRouter, Groq, Ollama Cloud, local Ollama), tried in order with automatic fallback, and a free **local
  engine** (no AI; selects and reorders your own words) used when no provider works. Anti-fabrication check on
  every result, requirement coverage, before/after view per role, ATS keyword check.
- **Cover letters** (AI or local), **Bulk apply** (one resume for a group of similar jobs; you still apply on
  each employer's site), tracker, dashboard, list and card views.
- **PDFs** printed by headless Chrome: a designed two-column resume (for people) and an **ATS-safe** single
  column (for job portals), plus a cover letter in the same design; DOCX as a fallback.

## Requirements

- Python 3.12+ (tested on 3.12 and 3.14)
- Google Chrome or Chromium for PDFs. Found automatically on macOS and in `PATH` on Linux
  (`chromium`, `google-chrome`); otherwise set `CHROME_PATH`. Without it, DOCX export still works.

## Set up and run

**Quickest:** `./start.sh` creates the venv, installs packages, creates `.env` (generated SECRET_KEY,
local-only cookies), asks once for your login password, imports `../data/userdata-*.json` into a fresh
database if present, runs the tests and starts the portal (opens the browser). Run it again any time to start;
`--skip-tests` starts faster, `--no-run` only sets up. The manual steps below do the same thing.


```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(48))"   # paste as SECRET_KEY in .env (32+ chars)
set -a; source .env; set +a
COOKIE_SECURE=0 uvicorn app.main:create_app --factory --port 8000   # COOKIE_SECURE=0 only for http://localhost
```

Open http://localhost:8000 (no login page: it only answers on this computer; set `REQUIRE_LOGIN=1` + `APP_PASSWORD` when hosting). Then: **My profile** (fill it in, or paste a resume on **Resume** and
use "Fill from my master resume"), **AI providers** (optional keys), **Browse jobs → Fetch new jobs**.
CLI fetch (e.g. for cron): `python -m app.refresh [--force]`.

Tests: `python -m pytest -q` (one test prints a real PDF and is skipped when Chrome is missing).

## Keys (all optional)

Enter AI keys on the **AI providers** page (stored encrypted with `SECRET_KEY`) or in `.env`. Leave the model
blank to pick the best available one automatically; "Save and test" checks the key. Several keys per provider
can be comma-separated (tried in order).

| Provider | Cost | Notes |
|---|---|---|
| Gemini, Groq, OpenRouter `:free` models | Free tiers | Daily limits; free tiers may train on what you send |
| Ollama Cloud | Paid per token (no free usage tier) | Cheap open models, zero data retention |
| Claude, ChatGPT, Grok, DeepSeek, Qwen | Paid (prepaid credit) | A chat subscription does not include API access |
| Amazon Ergo (Bedrock) | Paid (~$1 / $3 per M tokens) | Bedrock API key (`BEDROCK_API_KEY` or `AWS_BEARER_TOKEN_BEDROCK`); model preset to `global.amazon.ergo-1.0` |
| Ollama (local) | Free, private | Needs Ollama running where the app runs; set `OLLAMA_MODEL` |

Job-source keys (in `.env`): `ADZUNA_APP_ID` / `ADZUNA_APP_KEY` (developer.adzuna.com), `REED_API_KEY`
(reed.co.uk/developers), optional `HIMALAYAS_API_KEY` (higher rate limit). Other settings: `LLM_CHAIN`
(provider order), `MAX_TAILORS_PER_DAY` (AI calls per day; the local engine is not counted), `DATA_DIR`,
`CONTACT_EMAIL` (sent in the User-Agent), `AUTO_REFRESH_HOURS`, `CHROME_PATH`, `CHROME_NO_SANDBOX`.

## Moving to another machine

Your data lives in `DATA_DIR` (SQLite). Either copy that folder, or export just what you created:

```bash
set -a; source .env; set +a
python -m app.userdata export userdata-2026-12-03.json      # profile, preferences, job rules, resume,
                                                            # tracker, tailored resumes, cover letters
# on the new machine, after setup:
python -m app.userdata import userdata-2026-12-03.json      # into a fresh database (--merge to add)
```

The export never contains AI keys, `SECRET_KEY` or `APP_PASSWORD`; enter those again on the new machine.
Keep export files out of git (`userdata-*.json` is ignored).

## Docker and hosting

```bash
docker build -t jobportal .
docker run -p 8080:8080 -v jobportal-data:/data --env-file .env -e COOKIE_SECURE=0 jobportal
```

The image includes Chromium and fonts for PDFs and runs as a non-root user. For a real deployment: HTTPS
with `COOKIE_SECURE=1`, a persistent volume at `DATA_DIR`, and exactly **one** instance (SQLite, in-memory
rate limiter and caches). `fly.toml` is an untested example.

## Project layout

```
app/main.py            FastAPI app factory and all routes
app/config.py          settings from environment variables
app/db.py              SQLite schema, settings store, job upsert / purge
app/models.py          Profile (job rules) and Job
app/sources/           job sources (one module per API) and the SOURCES registry
app/pipeline.py        fetch -> classify -> store; app/refresh.py is the CLI
app/geo.py, sponsorship.py, matching.py   location, remote eligibility, visa signals, fit rules
app/scoring.py         match % and shortlist chance
app/uk_register.py     UK Home Office sponsor register
app/candidate.py       My profile, role facts, tailoring preferences
app/llm.py             AI providers, keys (encrypted), automatic model choice
app/tailor.py          AI tailoring / cover letters / profile import, fallback chain, anti-fabrication check
app/local_tailor.py, local_cover.py   free local engine
app/ats_score.py, diffview.py         ATS check and before/after view
app/groups.py          bulk-apply grouping
app/pdfgen.py, docgen.py              PDF (Chrome) and DOCX output
app/userdata.py        export / import CLI
app/templates/, app/static/           pages, PDF templates, CSS, a little JS
tests/                 pytest suite
```

`CLAUDE.md` holds detailed handoff notes for a coding agent continuing the project.
