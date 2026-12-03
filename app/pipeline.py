"""Fetch -> classify -> store. Each source is isolated: one failing never stops the rest."""
from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import httpx

from . import db
from .config import Settings
from .matching import evaluate, title_ok
from .models import Job, Profile
from .sources import SOURCES
from .sources.base import SourceSkipped, describe_error, make_client
from .sponsorship import detect_sponsorship
from .uk_register import UKRegister

log = logging.getLogger("jobportal.pipeline")


def classify(job: Job, profile: Profile, uk: UKRegister | None) -> Job:
    """Fill sponsorship, UK-sponsor and match fields on a job (in place)."""
    text = f"{job.title}\n{job.description}"
    job.sponsorship, job.sponsorship_evidence = detect_sponsorship(text, job.explicit_sponsorship)
    job.uk_sponsor, job.uk_sponsor_note = "", ""
    if uk and uk.loaded and "GB" in job.country_list:
        job.uk_sponsor, job.uk_sponsor_note = uk.find(job.company)
    job.match, job.match_reason = evaluate(job, profile)
    return job


def rematch_all(conn: sqlite3.Connection, profile: Profile) -> int:
    """Re-apply the current profile and UK register to every stored job."""
    uk = UKRegister(conn)
    rows = conn.execute("SELECT * FROM jobs").fetchall()
    for row in rows:
        job = db.row_to_job(row)
        # sponsorship text was detected at fetch time; keep it, recompute the rest
        job.uk_sponsor, job.uk_sponsor_note = "", ""
        if uk.loaded and "GB" in job.country_list:
            job.uk_sponsor, job.uk_sponsor_note = uk.find(job.company)
        job.match, job.match_reason = evaluate(job, profile)
        db.update_match(conn, job)
    return len(rows)


def _due(conn: sqlite3.Connection, name: str, hours: int, force: bool) -> bool:
    if force:
        return True
    last = db.get_setting(conn, f"last_fetch:{name}")
    if not last:
        return True
    try:
        then = datetime.fromisoformat(last)
    except ValueError:
        return True
    return datetime.now(timezone.utc) - then >= timedelta(hours=hours)


def refresh_all(settings: Settings, only: list[str] | None = None, force: bool = False,
                client: httpx.Client | None = None) -> dict:
    """Run every (or selected) source. Returns {source: {...}} summary."""
    summary: dict[str, dict] = {}
    own_client = client is None
    client = client or make_client(settings)
    try:
        with db.session(settings) as conn:
            profile = db.load_profile(conn)
            uk = UKRegister(conn)
        for name, (label, fetch, min_hours) in SOURCES.items():
            if only and name not in only:
                continue
            with db.session(settings) as conn:
                if not _due(conn, name, min_hours, force):
                    summary[name] = {"label": label, "status": "skipped", "detail": "fetched recently"}
                    continue
            try:
                jobs = fetch(client, profile, settings)
            except SourceSkipped as exc:
                summary[name] = {"label": label, "status": "skipped", "detail": str(exc)}
                continue
            except Exception as exc:  # noqa: BLE001 - isolate every source
                detail = describe_error(exc)
                log.warning("source %s failed: %s", name, detail)
                summary[name] = {"label": label, "status": "error", "detail": detail}
                continue
            kept = fits = 0
            with db.session(settings) as conn:
                for job in jobs:
                    if not title_ok(job.title, profile)[0]:
                        continue
                    classify(job, profile, uk)
                    db.save_job(conn, job)
                    kept += 1
                    fits += 1 if job.match == 1 else 0
                db.set_setting(conn, f"last_fetch:{name}", db.now_iso())
            summary[name] = {"label": label, "status": "ok", "fetched": len(jobs),
                             "kept": kept, "fits": fits}
        with db.session(settings) as conn:
            purged = db.purge_stale(conn)
            db.set_setting(conn, "last_refresh", {"at": db.now_iso(), "summary": summary, "purged": purged})
    finally:
        if own_client:
            client.close()
    return summary


class Refresher:
    """Runs refreshes in a background thread so the page returns immediately."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = threading.Lock()
        self.running = False

    def start(self, force: bool = False) -> bool:
        if not self._lock.acquire(blocking=False):
            return False
        self.running = True

        def work() -> None:
            try:
                refresh_all(self.settings, force=force)
            except Exception:  # noqa: BLE001
                log.exception("refresh failed")
            finally:
                self.running = False
                self._lock.release()

        threading.Thread(target=work, daemon=True, name="refresh").start()
        return True
