# AGENTS.md (short guide for coding assistants, incl. small local models)

Private job-search portal. Python 3.12, FastAPI + Jinja2 templates, SQLite. Read only the files a task names;
the whole repo (~150K tokens) will not fit in your context. `CLAUDE.md` has deeper notes if you need them.

## Commands
- Setup + run in one go: `./start.sh` (`--skip-tests`, `--no-run`); manual: `python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements-dev.txt`
- Tests (run after every change): `python -m pytest -q`  ·  one file: `python -m pytest -q tests/test_x.py`
- Run: `set -a; source .env; set +a; COOKIE_SECURE=0 uvicorn app.main:create_app --factory --port 8000`
  (restart after editing templates or Python; templates don't auto-reload)

## Map (open only what you need)
| Area | Files |
|---|---|
| Routes / pages | `app/main.py` (large: search for the route, e.g. `grep -n "def tailor_job" app/main.py`) |
| Job sources | `app/sources/*.py`, registry in `app/sources/__init__.py` |
| Fit rules, India eligibility | `app/matching.py`, `app/geo.py` |
| Match / shortlist scores | `app/scoring.py` |
| Profile, preferences | `app/candidate.py`, `app/templates/me.html` |
| AI providers, key storage | `app/llm.py`, `app/config.py` |
| Tailoring (AI, whole resume) | `app/tailor.py` |
| Tailoring (AI, per bullet) | `app/bullet_tailor.py` |
| Tailoring (no AI) | `app/local_tailor.py`, `app/synonyms.py` |
| ATS check | `app/ats_score.py` |
| Cover letters | `app/local_cover.py`, `write_cover_letter` in `app/tailor.py` |
| PDFs | `app/pdfgen.py`, `app/templates/resume_ats.html`, `resume_pdf.html`, `cover_pdf.html` |
| Data move | `app/userdata.py` |
| Tests | `tests/test_<area>.py` (fakes: `tests/conftest.py`) |

## Rules
1. Small diffs. One task at a time. Edit with exact search/replace; never rewrite a big file wholesale.
2. Run the tests after each change; keep them all passing; add a test for each change.
3. Never invent resume facts in code or prompts; tailoring may only reorder/rephrase the user's own facts.
4. Never put personal data (names, contacts, employers, CVs) in tracked files; `CLAUDE.local.md`, `.env`, `data/` are gitignored.
5. HTML: no inline `style=` or inline scripts (CSP). Use `app/static/style.css` / `app/static/app.js`.
6. No login page locally (`REQUIRE_LOGIN=0`, loopback only). Never make login the default again.
7. Commit with `type(scope): message`; never push without the user saying so.

Next work: see `TASKS.md`.
