# TASKS.md: next work, sized for a small local model

Do one task per session. Open only the listed files. Done = the listed test command passes and the full suite
(`python -m pytest -q`) still passes. Tasks marked (you) need the user, not the assistant.

## A. Get running (you)
- A1 (you) Set up and import data: see START_HERE.md if present, else README.md.
- A2 (you) AI providers page: add a free Gemini key, press "Save and test".
- A3 (you) My profile: fill "More facts about this role" for recent jobs (true facts only).

## B. Per-bullet tailoring with a real free model
- B1 Log one real per-bullet run: add a debug log line per task (provider, outcome, ms) in `app/bullet_tailor.py`
  (`_attempt` and `tailor_bullets`). Test: `python -m pytest -q tests/test_bullet_tailor.py`.
- B2 Count requests per tailoring and show it in the tailored page notes ("N model calls"). Files:
  `app/bullet_tailor.py`, `app/templates/tailored.html` (notes section). Test: add one assertion in
  `tests/test_bullet_tailor.py`.
- B3 If a provider returns prose instead of JSON, strip code fences and quotes before using it. File:
  `app/bullet_tailor.py` (`_tidy`, used on each answer from `_complete`). Test: new case in `tests/test_bullet_tailor.py`.

## C. Reuse the per-bullet pipeline
- C1 Group (bulk) resumes: in `app/main.py` find `def group_tailor`; when `_tailor_mode()` is "bullets", call
  `tailor_bullets` (from `app/bullet_tailor.py`, as `tailor_job` does) on the group's synthetic posting. Test:
  `python -m pytest -q tests/test_groups.py tests/test_bullet_tailor.py`.
- C2 Cover letters: add a small per-paragraph rewrite of the local letter (`app/local_cover.py`) using
  `_complete` in `app/bullet_tailor.py` (one small JSON task per paragraph); keep the local letter if all providers fail.
  Test: `python -m pytest -q tests/test_cover_pdf.py tests/test_cover_letter.py`.

## D. Quality check before dropping paid providers
- D1 Script `scripts/compare_tailoring.py`: for 10 job ids, run local and per-bullet tailoring, print ATS score
  (`app/ats_score.py` `ats_check`) and fact-check warning counts side by side. No app changes. Test: run it.

## E. Nice to have
- E1 Email digest of new top matches (SMTP settings in `.env`; new module `app/digest.py`; CLI `python -m app.digest`).
- E2 More job sources: add Adzuna / Reed keys in `.env` (you), then fetch from the Jobs page.
