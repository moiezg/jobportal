"""Remote-only boards with public feeds: Remotive, Remote OK, We Work Remotely (RSS) and
Working Nomads (JSON).

All are credited with a visible link in the footer and every Apply goes to the URL in the feed.
Remotive asks for at most ~4 fetches a day; We Work Remotely's feed asks for at most hourly
polling. The pipeline enforces a minimum interval per source.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

import httpx

from ..config import Settings
from ..geo import infer_countries
from ..models import Job, Profile
from ..textutil import html_to_text, safe_url
from .base import Coverage, FetchResult, norm_date

REMOTIVE_URL = "https://remotive.com/api/remote-jobs"
REMOTEOK_URL = "https://remoteok.com/api"
WWR_FEEDS = ("https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss",
             "https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss",
             "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss")
WORKINGNOMADS_URL = "https://www.workingnomads.com/api/exposed_jobs/"


def _scope_and_countries(location: str) -> tuple[str, list[str]]:
    """Map a 'candidate required location' string to (remote_scope, countries)."""
    from ..geo import _WORLDWIDE_LOC  # reuse the same worldwide / APAC vocabulary

    loc = (location or "").strip()
    if not loc:
        return "unknown", []
    countries = infer_countries(loc)
    if _WORLDWIDE_LOC.search(loc):
        return "worldwide", []
    if countries:
        return "restricted", countries
    return "unknown", []


def parse_remotive(item: dict) -> Job | None:
    title = (item.get("title") or "").strip()
    company = (item.get("company_name") or "").strip()
    url = safe_url(item.get("url"))
    if not (title and company and url):
        return None
    location = (item.get("candidate_required_location") or "").strip()
    scope, countries = _scope_and_countries(location)
    return Job(
        source="remotive",
        external_id=str(item.get("id") or url),
        title=title,
        company=company,
        url=url,
        location=location or "Remote",
        countries=",".join(countries),
        work_mode="remote",
        remote_scope=scope,
        description=html_to_text(item.get("description")),
        posted_at=norm_date(item.get("publication_date")),
    )


def parse_remoteok(item: dict) -> Job | None:
    if not isinstance(item, dict) or "legal" in item:      # first element is a legal notice
        return None
    title = (item.get("position") or "").strip()
    company = (item.get("company") or "").strip()
    url = safe_url(item.get("url"))
    if not (title and company and url):
        return None
    location = (item.get("location") or "").strip()
    scope, countries = _scope_and_countries(location)
    return Job(
        source="remoteok",
        external_id=str(item.get("id") or item.get("slug") or url),
        title=title,
        company=company,
        url=url,
        location=location or "Remote",
        countries=",".join(countries),
        work_mode="remote",
        remote_scope=scope,
        description=html_to_text(item.get("description")),
        posted_at=norm_date(item.get("date")),
    )


def fetch_remotive(client: httpx.Client, profile: Profile, settings: Settings) -> list[Job]:
    resp = client.get(REMOTIVE_URL, params={"category": "software-dev"})
    resp.raise_for_status()
    items = (resp.json() or {}).get("jobs") or []
    # Remotive's free API is a small delayed sample: absence from it says nothing, so no Coverage.
    return [j for j in (parse_remotive(i) for i in items) if j]


def fetch_remoteok(client: httpx.Client, profile: Profile, settings: Settings) -> list[Job]:
    resp = client.get(REMOTEOK_URL)
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, list):
        return []
    jobs = [j for j in (parse_remoteok(i) for i in data) if j]
    return _window("remoteok", jobs)


def _window(source: str, jobs: list[Job], since: str | None = None) -> FetchResult:
    """Feeds that list the newest N jobs: a job posted after the oldest one returned but missing is gone."""
    if since is None:
        since = _floor(jobs)
    if not jobs or since is None:
        return FetchResult(jobs)
    return FetchResult(jobs, [Coverage(source, {j.external_id for j in jobs}, mode="window", since=since)])


def _floor(jobs) -> str | None:
    """Oldest date a newest-first feed reliably covers. The oldest ~10% are ignored so one pinned or
    featured old post can't stretch the window over jobs the feed no longer reaches."""
    dates = sorted((j.posted_at for j in jobs if j.posted_at), key=_sort_key)
    return dates[len(dates) // 10] if dates else None


def _sort_key(value: str):
    from datetime import datetime, timezone
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.max.replace(tzinfo=timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _rfc822(value: str | None) -> str | None:
    try:
        return parsedate_to_datetime(value).replace(microsecond=0).isoformat() if value else None
    except (TypeError, ValueError):
        return None


def parse_wwr(xml_text: str) -> list[Job]:
    out = []
    for item in ET.fromstring(xml_text).iter("item"):
        raw_title = (item.findtext("title") or "").strip()
        company, _, title = raw_title.partition(": ")
        if not title:
            company, title = "", raw_title
        url = safe_url((item.findtext("link") or "").strip())
        if not (title and company and url):
            continue
        location = (item.findtext("region") or item.findtext("country") or "").strip()
        scope, countries = _scope_and_countries(location)
        out.append(Job(
            source="wwr", external_id=(item.findtext("guid") or url).strip(), title=title.strip(),
            company=company.strip(), url=url, location=location or "Remote", countries=",".join(countries),
            work_mode="remote", remote_scope=scope, description=html_to_text(item.findtext("description")),
            posted_at=_rfc822(item.findtext("pubDate")), expires_at=_rfc822(item.findtext("expires_at")),
        ))
    return out


def parse_workingnomads(item: dict) -> Job | None:
    title = (item.get("title") or "").strip()
    company = (item.get("company_name") or "").strip()
    url = safe_url(item.get("url"))
    if not (title and company and url):
        return None
    location = (item.get("location") or "").strip()
    scope, countries = _scope_and_countries(location)
    if "IN" in countries:                   # e.g. "EU, India, Singapore": open to you from India
        countries = ["IN"] + [c for c in countries if c != "IN"]
    return Job(
        source="workingnomads", external_id=url, title=title, company=company, url=url,
        location=location or "Remote", countries=",".join(countries), work_mode="remote", remote_scope=scope,
        description=html_to_text(item.get("description")), posted_at=norm_date(item.get("pub_date")),
    )


def fetch_wwr(client: httpx.Client, profile: Profile, settings: Settings) -> list[Job]:
    jobs: dict[str, Job] = {}
    floors: list[str] = []
    for url in WWR_FEEDS:
        resp = client.get(url)
        resp.raise_for_status()
        feed = parse_wwr(resp.text)
        if (floor := _floor(feed)):
            floors.append(floor)
        for job in feed:
            jobs.setdefault(job.external_id, job)
    # each category feed lists its live jobs newest first; only the span every feed covers is trusted
    since = max(floors, key=_sort_key) if len(floors) == len(WWR_FEEDS) else None
    return _window("wwr", list(jobs.values()), since) if since else FetchResult(jobs.values())


def fetch_workingnomads(client: httpx.Client, profile: Profile, settings: Settings) -> list[Job]:
    resp = client.get(WORKINGNOMADS_URL)
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, list):
        return []
    return _window("workingnomads", [j for j in (parse_workingnomads(i) for i in data if isinstance(i, dict)) if j])
