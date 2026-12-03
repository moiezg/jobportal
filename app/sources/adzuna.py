"""Adzuna job-search API (free key from developer.adzuna.com).

Adzuna returns only a ~500 character description snippet, so sponsorship text is often
missing for these jobs. For UK jobs the licensed-sponsor register fills part of that gap.
Adzuna asks that results are credited ("Jobs by Adzuna"); the UI footer does that.
"""
from __future__ import annotations

import httpx

from ..config import Settings
from ..geo import infer_countries, infer_work_mode
from ..models import ADZUNA_SUPPORTED, Job, Profile
from ..textutil import html_to_text, safe_url
from .base import SourceSkipped, norm_date, polite_sleep

BASE = "https://api.adzuna.com/v1/api/jobs"
RESULTS_PER_PAGE = 50
MAX_PAGES = 2


def parse_item(item: dict, market: str) -> Job | None:
    title = html_to_text(item.get("title"))
    company = ((item.get("company") or {}).get("display_name") or "").strip()
    url = safe_url(item.get("redirect_url"))
    ext = item.get("id")
    if not (title and url and ext):
        return None
    location = ((item.get("location") or {}).get("display_name") or "").strip()
    description = html_to_text(item.get("description"))
    country = market.upper()
    extra = infer_countries(location)
    countries = [country] + [c for c in extra if c != country and c == "IN"]
    mode = infer_work_mode(location, title, description)
    return Job(
        source="adzuna",
        external_id=f"{market}:{ext}",
        title=title,
        company=company or "Unknown",
        url=url,
        location=location,
        countries=",".join(countries),
        work_mode=mode,
        remote_scope="restricted" if mode == "remote" else "n/a",
        description=description,
        posted_at=norm_date(item.get("created")),
    )


def _queries(profile: Profile, market: str) -> list[dict]:
    what_or = "backend back-end software engineer developer java python golang kotlin"
    base = {"results_per_page": RESULTS_PER_PAGE, "sort_by": "date", "max_days_old": 30,
            "what_or": what_or, "what_exclude": "junior intern frontend"}
    if market == "in":
        city = (profile.home_cities or ["bangalore"])[0]
        return [dict(base, where=city), dict(base, what_or=what_or + " remote")]
    return [base]


def fetch(client: httpx.Client, profile: Profile, settings: Settings) -> list[Job]:
    if not (settings.adzuna_app_id and settings.adzuna_app_key):
        raise SourceSkipped("Adzuna keys not set (ADZUNA_APP_ID / ADZUNA_APP_KEY)")
    jobs: list[Job] = []
    markets = [m for m in profile.adzuna_countries if m in ADZUNA_SUPPORTED]
    for market in markets:
        for query in _queries(profile, market):
            for page in range(1, MAX_PAGES + 1):
                params = dict(query, app_id=settings.adzuna_app_id, app_key=settings.adzuna_app_key)
                resp = client.get(f"{BASE}/{market}/search/{page}", params=params)
                resp.raise_for_status()
                results = (resp.json() or {}).get("results") or []
                for item in results:
                    job = parse_item(item, market)
                    if job:
                        jobs.append(job)
                if len(results) < RESULTS_PER_PAGE:
                    break
                polite_sleep(0.5)
            polite_sleep(0.5)
    return jobs
