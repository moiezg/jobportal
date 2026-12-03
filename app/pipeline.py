"""Fetch -> classify -> store. Each source is isolated: one failing never stops the rest."""
from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import httpx

from . import db, liveness
from .config import Settings
from .matching import evaluate, title_ok
from .models import Job, Profile
from .sources import SOURCE_LABELS, SOURCES
from .sources.base import Coverage, SourceSkipped, describe_error, make_client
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


LIVENESS_PER_REFRESH = 60      # posting checks per refresh (capped boards' missing jobs, then top matches)


def reconcile(conn: sqlite3.Connection, coverage: list[Coverage], label: str) -> tuple[int, list[int]]:
    """Close stored jobs a successful, complete (or newest-first window) fetch no longer lists.
    Returns (closed, ids to verify one by one) - capped listings only produce ids to verify."""
    closed, verify = 0, []
    for cov in coverage:
        mode = cov.mode
        if mode != "verify" and not cov.seen:
            mode = "verify"            # an empty listing is more likely a glitch than every job closing at once
        since = cov.since if mode in ("window", "verify") else None
        missing = db.missing_jobs(conn, cov.source, cov.prefix, cov.seen, since)
        if mode == "verify":
            verify += [r["id"] for r in missing]
            continue
        for r in missing:
            where = SOURCE_LABELS.get(cov.source, label) + (f" ({cov.prefix.rstrip(':')})" if cov.prefix else "")
            closed += db.close_job(conn, r["id"], f"{db.NOT_LISTED} on {where} any more")
    return closed, verify


def top_match_ids(conn: sqlite3.Connection, limit: int) -> list[int]:
    """Open fits, newest first (what the dashboard and Browse jobs lead with), not checked in 24h."""
    rows = conn.execute(f"SELECT id, checked_at FROM jobs WHERE match = 1 AND {db.OPEN} "
                        "ORDER BY posted_at IS NULL, posted_at DESC LIMIT 400").fetchall()
    return [r["id"] for r in rows if liveness.is_stale(r["checked_at"])][:limit]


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
    verify: list[int] = []
    own_client = client is None
    client = client or make_client(settings)
    try:
        with db.session(settings) as conn:
            profile = db.load_profile(conn)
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
                uk = UKRegister(conn)       # bound to this open connection (the earlier one is closed)
                for job in jobs:
                    if not title_ok(job.title, profile)[0]:
                        continue
                    classify(job, profile, uk)
                    db.save_job(conn, job)
                    kept += 1
                    fits += 1 if job.match == 1 else 0
                closed, to_verify = reconcile(conn, getattr(jobs, "coverage", []), label)
                verify += to_verify
                db.set_setting(conn, f"last_fetch:{name}", db.now_iso())
            summary[name] = {"label": label, "status": "ok", "fetched": len(jobs),
                             "kept": kept, "fits": fits, "closed": closed}
        with db.session(settings) as conn:
            expired = db.close_expired(conn)
            checks = (verify + [i for i in top_match_ids(conn, LIVENESS_PER_REFRESH) if i not in verify]
                      )[:LIVENESS_PER_REFRESH]
        checked = {}
        if checks and liveness.enabled():
            checked = liveness.sweep(settings, ids=checks, client=client, workers=4, delay=0.5, timeout=8.0)
        with db.session(settings) as conn:
            purged = db.purge_stale(conn)
            db.set_setting(conn, "last_refresh", {
                "at": db.now_iso(), "summary": summary, "purged": purged, "expired": expired,
                "checked": sum(c.get("checked", 0) for c in checked.get("by_source", {}).values()),
                "closed_by_check": len(checked.get("closed", []))})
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
