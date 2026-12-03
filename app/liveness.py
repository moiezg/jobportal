"""Is a stored job still open? Cheap per-job checks that only ever close a job on positive evidence.

Order of preference: the company board's own API (SmartRecruiters posting `active`, Greenhouse/Lever
per-job 404, Ashby/Recruitee/Personio board membership), then the posting URL itself: HTTP 404/410,
a redirect from the posting to a generic careers page, or an explicit phrase such as "this job has
expired". Timeouts, network errors, 403/429/5xx and anything unclear leave the job open.

CLI (one-off sweep of every open job not checked in the last 24 hours):
    python -m app.liveness [--limit N] [--max-age-hours H] [--source NAME]
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3
import sys
import threading
import time
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

from . import db
from .config import Settings
from .sources.base import make_client

log = logging.getLogger("jobportal.liveness")

MAX_AGE_HOURS = 24
PAGE_BYTES = 600_000

EXPIRED = re.compile(
    r"(?:this|the) (?:job|position|role|posting|job posting|job ad|vacancy|opening|requisition) "
    r"(?:has (?:now )?(?:expired|been filled|been closed|been removed|closed)"
    r"|is (?:now )?(?:closed|expired|no longer (?:available|open|active|accepting applications|listed)))"
    r"|job has expired|no longer accepting applications|(?:position|job|role|vacancy) has been filled"
    r"|the job you(?: are|'re|’re) looking for (?:is no longer|no longer exists|has been|was not found|could not be found)"
    r"|this job is no longer|applications (?:for this (?:job|position|role) )?(?:are|is) (?:now )?closed"
    r"|job (?:posting|listing|ad) (?:has )?expired",
    re.I,
)
_GENERIC_PATH = re.compile(
    r"(/[a-z]{2}(?:[-_][a-z]{2})?)?(/(careers?|jobs?|search|openings|positions|vacancies|join-us|"
    r"work-with-us|opportunities|job-search|all-jobs))*")
_BAD_LANDING = re.compile(r"not[-_]?found|/404\b|expired|error=true|job_not_found", re.I)


# "open until the position has been filled", "if this job is no longer available, ..." are not closures
_CONDITIONAL = re.compile(r"\b(?:until|unless|once|if|when|before|after|till)\W+(?:\w+\W+)?$", re.I)


def expired_phrase(text: str) -> str | None:
    for m in EXPIRED.finditer(text):
        if not _CONDITIONAL.search(text[max(0, m.start() - 25):m.start()]):
            return m.group(0)
    return None


def enabled() -> bool:
    """LIVENESS_CHECKS=0 turns every network check off (tests, offline use)."""
    return os.environ.get("LIVENESS_CHECKS", "1") != "0"


@dataclass
class Verdict:
    status: str   # open | closed | unknown
    reason: str


def _open(reason: str) -> Verdict:
    return Verdict("open", reason)


def _closed(reason: str) -> Verdict:
    return Verdict("closed", reason)


def _unknown(reason: str) -> Verdict:
    return Verdict("unknown", reason)


def _err(exc: Exception) -> str:
    return "timeout" if isinstance(exc, httpx.TimeoutException) else f"network error ({type(exc).__name__})"


def _split(external_id: str) -> tuple[str, str]:
    slug, _, ident = external_id.partition(":")
    return slug, ident


# ---- posting page --------------------------------------------------------------------

def generic_redirect(original: str, final: str) -> bool:
    """True when a posting URL that carried an id ended on a page that no longer mentions it and looks
    like a careers index or an error page (e.g. boards.greenhouse.io/x/jobs/1 -> x.com/careers/search)."""
    o, f = urlsplit(original), urlsplit(final)
    if (o.netloc.lower(), o.path.rstrip("/")) == (f.netloc.lower(), f.path.rstrip("/")):
        return False
    if _BAD_LANDING.search(f.path + "?" + f.query):
        return True
    tokens = [t for t in re.split(r"[/\-_.?=&]+", o.path + "?" + o.query)
              if len(t) >= 5 and any(c.isdigit() for c in t)]
    if not tokens or any(t.lower() in final.lower() for t in tokens):
        return False
    return bool(_GENERIC_PATH.fullmatch(f.path.lower().rstrip("/")))


def page_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", html[:PAGE_BYTES])
    text = re.sub(r"<[^>]+>", " ", html)
    return re.sub(r"\s+", " ", text.replace("&#39;", "'").replace("&rsquo;", "'").replace("&nbsp;", " "))


def check_page(client: httpx.Client, url: str, timeout: float) -> Verdict:
    try:
        r = client.get(url, timeout=timeout, follow_redirects=True)
    except httpx.HTTPError as exc:
        return _unknown(_err(exc))
    if r.status_code in (404, 410):
        return _closed(f"Posting page returns HTTP {r.status_code}")
    if r.status_code in (401, 403, 429, 503) and (r.headers.get("cf-mitigated") or "cloudflare" in r.headers.get("server", "")):
        return _unknown("this site blocks automatic checks")
    if r.status_code >= 400:
        return _unknown(f"site answered HTTP {r.status_code}")
    if generic_redirect(url, str(r.url)):
        return _closed(f"Posting link now goes to {urlsplit(str(r.url)).netloc}{urlsplit(str(r.url)).path}")
    if "html" in r.headers.get("content-type", "html"):
        phrase = expired_phrase(page_text(r.text))
        if phrase:
            return _closed(f'Posting page says "{phrase}"')
    return _open("Posting page loads")


# ---- company board APIs ----------------------------------------------------------------

class BoardCache:
    """One listing request per board per sweep; None = listing unavailable (fall back to the page)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._boards: dict[str, set[str] | None] = {}
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)

    def ids(self, client: httpx.Client, source: str, slug: str, timeout: float) -> set[str] | None:
        key = f"{source}:{slug}"
        with self._lock:
            lock = self._locks[key]
        with lock:
            if key not in self._boards:
                self._boards[key] = _board_listing(client, source, slug, timeout)
            return self._boards[key]


def _board_listing(client: httpx.Client, source: str, slug: str, timeout: float) -> set[str] | None:
    try:
        if source == "greenhouse":
            r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", timeout=timeout)
            r.raise_for_status()
            ids = {str(j.get("id")) for j in (r.json() or {}).get("jobs") or []}
        elif source == "ashby":
            r = client.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout=timeout)
            r.raise_for_status()
            ids = {str(j.get("id")) for j in (r.json() or {}).get("jobs") or [] if j.get("isListed") is not False}
        elif source == "recruitee":
            r = client.get(f"https://{slug}.recruitee.com/api/offers/", timeout=timeout)
            r.raise_for_status()
            ids = {str(o.get("id")) for o in (r.json() or {}).get("offers") or []}
        elif source == "personio":
            r = client.get(f"https://{slug}.jobs.personio.de/xml", params={"language": "en"}, timeout=timeout)
            r.raise_for_status()
            ids = {(p.findtext("id") or "").strip() for p in ET.fromstring(r.text).iter("position")}
        else:
            return None
    except (httpx.HTTPError, ValueError, ET.ParseError):
        return None
    return ids or None          # an empty listing is too suspicious to close anything on


def check_job(client: httpx.Client, job, boards: BoardCache | None = None, timeout: float = 10.0) -> Verdict:
    """Verdict for one stored job (sqlite Row or mapping with source, external_id, url)."""
    source, ext, url = job["source"], job["external_id"], job["url"]
    slug, ident = _split(ext)
    if source == "himalayas":
        # himalayas.app pages sit behind a Cloudflare challenge; their API (refreshed by each fetch) is the source
        # of truth and its terms say to drop jobs once expiryDate passes.
        keys = job.keys() if hasattr(job, "keys") else ()
        exp = job["expires_at"] if "expires_at" in keys else None
        if exp and exp < datetime.now(timezone.utc).isoformat():
            return _closed(f"Himalayas: expired on {exp[:10]}")
        return _open(f"Listed in the Himalayas feed{f', expires {exp[:10]}' if exp else ''}")
    try:
        if source == "smartrecruiters" and ident:
            r = client.get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{ident}", timeout=timeout)
            if r.status_code in (404, 410):
                return _closed(f"SmartRecruiters API: posting removed (HTTP {r.status_code})")
            if r.status_code == 200:
                if (r.json() or {}).get("active") is False:
                    return _closed("SmartRecruiters API: posting is no longer active (job has expired)")
                return _open("SmartRecruiters API: active")
        elif source == "greenhouse" and ident:
            listed = boards.ids(client, source, slug, timeout) if boards else None
            if listed is not None:
                return _open("On the Greenhouse board") if ident in listed else \
                    _closed("No longer on the company's Greenhouse board")
            r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{ident}", timeout=timeout)
            if r.status_code == 404:
                return _closed("Greenhouse API: job not found (HTTP 404)")
            if r.status_code == 200:
                return _open("Greenhouse API: listed")
        elif source == "lever" and ident:
            host = "api.eu.lever.co" if ".eu.lever.co" in url else "api.lever.co"
            r = client.get(f"https://{host}/v0/postings/{slug}/{ident}", timeout=timeout)
            if r.status_code == 404:
                return _closed("Lever API: posting not found (HTTP 404)")
            if r.status_code == 200:
                return _open("Lever API: listed")
        elif source in ("ashby", "recruitee", "personio") and ident and boards:
            listed = boards.ids(client, source, slug, timeout)
            if listed is not None:
                return _open(f"On the {source.title()} board") if ident in listed else \
                    _closed(f"No longer on the company's {source.title()} board")
    except httpx.HTTPError as exc:
        return _unknown(_err(exc))
    except ValueError:
        pass                     # unreadable API reply: fall through to the posting page
    return check_page(client, url, timeout)


# ---- recording and batches ---------------------------------------------------------------

def record(conn: sqlite3.Connection, job_id: int, verdict: Verdict) -> bool:
    """Store the result; returns True when this closed the job."""
    db.mark_checked(conn, job_id, f"{verdict.status}: {verdict.reason}")
    return verdict.status == "closed" and db.close_job(conn, job_id, verdict.reason)


def is_stale(checked_at: str | None, max_age_hours: float = MAX_AGE_HOURS) -> bool:
    if not checked_at:
        return True
    try:
        then = datetime.fromisoformat(checked_at)
    except ValueError:
        return True
    return datetime.now(timezone.utc) - then >= timedelta(hours=max_age_hours)


def _host(job) -> str:
    source = job["source"]
    if source in ("smartrecruiters", "greenhouse", "lever", "ashby", "recruitee", "personio"):
        return source
    return urlsplit(job["url"]).netloc.lower()


def check_many(client: httpx.Client, jobs: list, *, per_host: int = 2, delay: float = 0.5,
               workers: int = 8, timeout: float = 10.0):
    """Yield (job, verdict) for each job, at most `per_host` requests in flight per site, with a pause
    after each request to the same site."""
    boards = BoardCache()
    sems: dict[str, threading.Semaphore] = defaultdict(lambda: threading.Semaphore(per_host))
    guard = threading.Lock()

    def one(job):
        with guard:
            sem = sems[_host(job)]
        with sem:
            try:
                verdict = check_job(client, job, boards, timeout)
            except Exception as exc:  # noqa: BLE001 - a bug in one check must never close or stop anything
                log.warning("check failed for job %s: %s", job["id"], type(exc).__name__)
                verdict = _unknown(f"check failed ({type(exc).__name__})")
            if delay:
                time.sleep(delay)
        return job, verdict

    if workers <= 1:
        for job in jobs:
            yield one(job)
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for fut in as_completed([pool.submit(one, j) for j in jobs]):
            yield fut.result()


def stale_open_jobs(conn: sqlite3.Connection, max_age_hours: float = MAX_AGE_HOURS,
                    source: str | None = None, limit: int | None = None) -> list[sqlite3.Row]:
    sql = f"SELECT id, source, external_id, url, checked_at, expires_at FROM jobs WHERE {db.OPEN}"
    params: list = []
    if source:
        sql += " AND source = ?"
        params.append(source)
    sql += " ORDER BY match = 1 DESC, match = 2 DESC, posted_at IS NULL, posted_at DESC"
    rows = [r for r in conn.execute(sql, params).fetchall() if is_stale(r["checked_at"], max_age_hours)]
    return rows[:limit] if limit else rows


def sweep(settings: Settings, *, limit: int | None = None, max_age_hours: float = MAX_AGE_HOURS,
          source: str | None = None, client: httpx.Client | None = None, ids: list[int] | None = None,
          per_host: int = 2, delay: float = 0.5, workers: int = 8, timeout: float = 10.0) -> dict:
    """Check open jobs (all stale ones, or just `ids`) and record results.
    Returns {"by_source": {src: Counter(checked, closed, open, unreachable)}, "closed": [(id, src, url, why)]}."""
    with db.session(settings) as conn:
        if ids is not None:
            marks = ",".join("?" for _ in ids) or "NULL"
            jobs = conn.execute(f"SELECT id, source, external_id, url, checked_at, expires_at FROM jobs "
                                f"WHERE id IN ({marks}) AND {db.OPEN}", ids).fetchall()
            jobs = jobs[:limit] if limit else jobs
        else:
            jobs = stale_open_jobs(conn, max_age_hours, source, limit)
    by_source: dict[str, Counter] = defaultdict(Counter)
    closed: list[tuple] = []
    own = client is None
    client = client or make_client(settings)
    conn = db.connect(settings)
    try:
        for n, (job, verdict) in enumerate(check_many(client, jobs, per_host=per_host, delay=delay,
                                                      workers=workers, timeout=timeout), 1):
            c = by_source[job["source"]]
            c["checked"] += 1
            c["unreachable" if verdict.status == "unknown" else verdict.status] += 1
            if record(conn, job["id"], verdict):
                closed.append((job["id"], job["source"], job["url"], verdict.reason))
            if n % 25 == 0:
                conn.commit()
        conn.commit()
    finally:
        conn.close()
        if own:
            client.close()
    return {"by_source": {k: dict(v) for k, v in by_source.items()}, "closed": closed}


def check_now(settings: Settings, conn: sqlite3.Connection, job, timeout: float = 5.0,
              client: httpx.Client | None = None) -> Verdict:
    """Synchronous check for one job (job detail page); records the result on `conn`."""
    own = client is None
    client = client or make_client(settings)
    try:
        verdict = check_job(client, job, BoardCache(), timeout)
    except Exception as exc:  # noqa: BLE001
        verdict = _unknown(f"check failed ({type(exc).__name__})")
    finally:
        if own:
            client.close()
    record(conn, job["id"], verdict)
    return verdict


def main(argv: list[str]) -> int:
    from .config import get_settings

    def opt(name: str, default=None):
        return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else default

    settings = get_settings()
    db.init_db(settings)
    limit = opt("--limit")
    result = sweep(settings, limit=int(limit) if limit else None,
                   max_age_hours=float(opt("--max-age-hours", MAX_AGE_HOURS)), source=opt("--source"))
    with db.session(settings) as conn:
        expired = db.close_expired(conn)
        purged = db.purge_stale(conn)
    print(f"{'source':<16} {'checked':>7} {'closed':>6} {'open':>5} {'unreachable':>11}")
    for src, c in sorted(result["by_source"].items()):
        print(f"{src:<16} {c.get('checked', 0):>7} {c.get('closed', 0):>6} {c.get('open', 0):>5} "
              f"{c.get('unreachable', 0):>11}")
    print(f"closed by closing date: {expired}; closed untracked jobs removed: {purged}")
    for jid, src, url, why in result["closed"][:15]:
        print(f"  closed {jid} {src}: {url}  ({why})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
