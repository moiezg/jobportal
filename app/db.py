"""SQLite storage. One connection per request/thread; WAL mode for the refresh thread."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from .config import Settings
from .models import Job, Profile

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  external_id TEXT NOT NULL,
  title TEXT NOT NULL,
  company TEXT NOT NULL,
  location TEXT NOT NULL DEFAULT '',
  countries TEXT NOT NULL DEFAULT '',
  work_mode TEXT NOT NULL DEFAULT 'unknown',
  remote_scope TEXT NOT NULL DEFAULT 'n/a',
  url TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  posted_at TEXT,
  fetched_at TEXT NOT NULL,
  sponsorship TEXT NOT NULL DEFAULT 'unknown',
  sponsorship_evidence TEXT NOT NULL DEFAULT '',
  uk_sponsor TEXT NOT NULL DEFAULT '',
  uk_sponsor_note TEXT NOT NULL DEFAULT '',
  match INTEGER NOT NULL DEFAULT 0,
  match_reason TEXT NOT NULL DEFAULT '',
  applicants INTEGER,
  UNIQUE (source, external_id)
);
CREATE INDEX IF NOT EXISTS idx_jobs_match ON jobs(match, posted_at);
CREATE TABLE IF NOT EXISTS applications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id INTEGER NOT NULL UNIQUE REFERENCES jobs(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'saved',
  notes TEXT NOT NULL DEFAULT '',
  applied_on TEXT,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tailored (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL,
  resume_json TEXT NOT NULL,
  notes_json TEXT NOT NULL,
  model TEXT NOT NULL,
  input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS cover_letters (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL,
  letter_json TEXT NOT NULL,
  notes_json TEXT NOT NULL,
  model TEXT NOT NULL,
  input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS group_resumes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  group_key TEXT NOT NULL,
  group_name TEXT NOT NULL,
  job_ids_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  resume_json TEXT NOT NULL,
  notes_json TEXT NOT NULL,
  model TEXT NOT NULL,
  input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS uk_sponsors (
  norm_name TEXT NOT NULL,
  name TEXT NOT NULL,
  town TEXT NOT NULL DEFAULT '',
  rating TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_uk_norm ON uk_sponsors(norm_name);
"""

STATUSES = ["saved", "applied", "interviewing", "offer", "rejected", "withdrawn"]


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def db_path(settings: Settings) -> str:
    return os.path.join(settings.data_dir, "portal.db")


def connect(settings: Settings) -> sqlite3.Connection:
    os.makedirs(settings.data_dir, exist_ok=True)
    # FastAPI may open a request's connection on one worker thread and run the endpoint on another;
    # each connection still serves exactly one request at a time, so the hand-off is safe.
    conn = sqlite3.connect(db_path(settings), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def session(settings: Settings):
    conn = connect(settings)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(settings: Settings) -> None:
    with session(settings) as conn:
        conn.executescript(SCHEMA)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)")}
        if "applicants" not in cols:            # databases created before applicant counts existed
            conn.execute("ALTER TABLE jobs ADD COLUMN applicants INTEGER")
        for col, ddl in (("expires_at", "TEXT"), ("closed_at", "TEXT"),
                         ("closed_reason", "TEXT NOT NULL DEFAULT ''"), ("checked_at", "TEXT"),
                         ("check_note", "TEXT NOT NULL DEFAULT ''")):
            if col not in cols:                 # databases created before closed-job tracking
                conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {ddl}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_open ON jobs(closed_at)")


# ---- key/value settings -------------------------------------------------------------

def get_setting(conn: sqlite3.Connection, key: str, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if not row:
        return default
    try:
        return json.loads(row["value"])
    except (TypeError, ValueError):
        return default


def set_setting(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value)),
    )


def load_profile(conn: sqlite3.Connection) -> Profile:
    return Profile.from_dict(get_setting(conn, "profile"))


def save_profile(conn: sqlite3.Connection, profile: Profile) -> None:
    set_setting(conn, "profile", profile.to_dict())


# ---- jobs ---------------------------------------------------------------------------

_JOB_COLS = [
    "source", "external_id", "title", "company", "location", "countries", "work_mode",
    "remote_scope", "url", "description", "posted_at", "sponsorship", "sponsorship_evidence",
    "uk_sponsor", "uk_sponsor_note", "match", "match_reason", "applicants", "expires_at",
]

# SQL condition for jobs we have no reason to think are closed; every listing, count and group uses it.
OPEN = "closed_at IS NULL"
# closed_reason prefix for jobs closed only because a feed stopped listing them (reopened if listed again)
NOT_LISTED = "Not listed"


def save_job(conn: sqlite3.Connection, job: Job) -> None:
    values = [getattr(job, c) for c in _JOB_COLS]
    placeholders = ",".join("?" for _ in _JOB_COLS)
    updates = ",".join(f"{c}=excluded.{c}" for c in _JOB_COLS if c not in ("source", "external_id"))
    conn.execute(
        f"INSERT INTO jobs({','.join(_JOB_COLS)}, fetched_at) VALUES({placeholders}, ?) "
        f"ON CONFLICT(source, external_id) DO UPDATE SET {updates}, fetched_at=excluded.fetched_at, "
        # listed again after a feed dropped it: open again; closed on explicit evidence: stays closed
        f"closed_at = CASE WHEN jobs.closed_reason LIKE '{NOT_LISTED}%' THEN NULL ELSE jobs.closed_at END, "
        f"closed_reason = CASE WHEN jobs.closed_reason LIKE '{NOT_LISTED}%' THEN '' ELSE jobs.closed_reason END",
        values + [now_iso()],
    )


def row_to_job(row: sqlite3.Row) -> Job:
    d = {c: row[c] for c in _JOB_COLS}
    return Job(id=row["id"], explicit_sponsorship=None, **d)


def update_match(conn: sqlite3.Connection, job: Job) -> None:
    conn.execute(
        "UPDATE jobs SET match=?, match_reason=?, uk_sponsor=?, uk_sponsor_note=? WHERE id=?",
        (job.match, job.match_reason, job.uk_sponsor, job.uk_sponsor_note, job.id),
    )


def close_job(conn: sqlite3.Connection, job_id: int, reason: str) -> bool:
    cur = conn.execute("UPDATE jobs SET closed_at=?, closed_reason=? WHERE id=? AND closed_at IS NULL",
                       (now_iso(), reason[:300], job_id))
    return cur.rowcount > 0


def mark_checked(conn: sqlite3.Connection, job_id: int, note: str) -> None:
    conn.execute("UPDATE jobs SET checked_at=?, check_note=? WHERE id=?", (now_iso(), note[:300], job_id))


def _parse_dt(value) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def missing_jobs(conn: sqlite3.Connection, source: str, prefix: str, seen: set[str],
                 since: str | None = None) -> list[sqlite3.Row]:
    """Open jobs of one feed/board that a fetch did not return. With `since`, only jobs posted after it
    (the part of a newest-first feed the fetch actually covered); jobs without a date are then left alone."""
    rows = conn.execute(
        f"SELECT * FROM jobs WHERE source=? AND substr(external_id, 1, ?)=? AND {OPEN}",
        (source, len(prefix), prefix)).fetchall()
    out = [r for r in rows if r["external_id"] not in seen]
    if since is not None:
        floor = _parse_dt(since)
        if floor is None:
            return []
        out = [r for r in out if (p := _parse_dt(r["posted_at"])) is not None and p > floor]
    return out


def close_expired(conn: sqlite3.Connection) -> int:
    """Close jobs whose source-published closing date has passed."""
    n = 0
    now = datetime.now(timezone.utc)
    for r in conn.execute(f"SELECT id, expires_at FROM jobs WHERE expires_at IS NOT NULL AND {OPEN}").fetchall():
        when = _parse_dt(r["expires_at"])
        if when is not None and len(r["expires_at"]) == 10:
            when += timedelta(days=1)                      # a closing date means the end of that day
        if when is not None and when < now:
            n += close_job(conn, r["id"], f"Closing date passed ({r['expires_at'][:10]})")
    return n


def purge_stale(conn: sqlite3.Connection, days: int = 45) -> int:
    cur = conn.execute(
        "DELETE FROM jobs WHERE (fetched_at < datetime('now', ?) OR closed_at IS NOT NULL) "
        "AND id NOT IN (SELECT job_id FROM applications) "
        "AND id NOT IN (SELECT job_id FROM tailored) "
        "AND id NOT IN (SELECT job_id FROM cover_letters)",
        (f"-{int(days)} days",),
    )
    return cur.rowcount
