"""Himalayas remote jobs: public search API, filtered to roles open to candidates in India.

Terms (https://himalayas.app/terms, API clause): Apply must use the API's applicationLink unchanged,
Himalayas must be credited with a visible link (footer + "via Himalayas"), jobs stay in this app,
cache where possible and drop expired jobs. Responses are cached for an hour, so the pipeline fetches
at most every 6 hours. An optional free key (HIMALAYAS_API_KEY) raises the rate limit.
"""
from __future__ import annotations

import os
import re
import time

import httpx

from ..config import Settings
from ..geo import infer_countries
from ..models import Job, Profile
from ..textutil import html_to_text, safe_url
from .base import iso_from_epoch, polite_sleep

SEARCH_URL = "https://himalayas.app/jobs/api/search"
COUNTRY = "India"
MAX_QUERIES = 5
MAX_PAGES = 3


def queries(profile: Profile) -> list[str]:
    """A few distinct searches from your role keywords ("back-end" and "back end" count as "backend")."""
    out: list[str] = []
    for kw in profile.title_keywords:
        q = re.sub(r"\bback[- ]end\b", "backend", kw.strip().lower())
        if q and q not in out:
            out.append(q)
    return out[:MAX_QUERIES] or ["backend engineer"]


def parse_item(item: dict) -> Job | None:
    title = (item.get("title") or "").strip()
    company = (item.get("companyName") or "").strip()
    url = safe_url(item.get("applicationLink"))
    expires = item.get("expiryDate")
    if not (title and company and url):
        return None
    if isinstance(expires, (int, float)) and expires < time.time():
        return None
    places = [str(p) for p in item.get("locationRestrictions") or [] if p]
    zones = [z for z in item.get("timezoneRestrictions") or [] if isinstance(z, (int, float))]
    india_zone = not zones or 5.5 in zones          # Himalayas: open to a country only if its UTC offset is listed
    if not places and not india_zone:
        location, countries, scope = f"Remote, UTC{min(zones):+g} to UTC{max(zones):+g} only (excludes India)", [], "restricted"
    elif not places:
        location, countries, scope = "Remote, worldwide", [], "worldwide"
    else:
        countries = infer_countries(", ".join(places))
        if "India" in places:
            countries = ["IN"] + [c for c in countries if c != "IN"]
            location = "Remote: India" + (f" + {len(places) - 1} more countries" if len(places) > 1 else "")
        else:
            location = "Remote: " + ", ".join(places[:3]) + (f" +{len(places) - 3}" if len(places) > 3 else "")
        scope = "restricted"
    return Job(
        source="himalayas",
        external_id=str(item.get("guid") or url),
        title=title,
        company=company,
        url=url,
        location=location,
        countries=",".join(countries),
        work_mode="remote",
        remote_scope=scope,
        description=html_to_text(item.get("description") or item.get("excerpt")),
        posted_at=iso_from_epoch(item.get("pubDate")),
        expires_at=iso_from_epoch(expires) if isinstance(expires, (int, float)) else None,
    )


def fetch(client: httpx.Client, profile: Profile, settings: Settings) -> list[Job]:
    key = os.environ.get("HIMALAYAS_API_KEY", "").strip()
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    jobs: dict[str, Job] = {}
    for qi, q in enumerate(queries(profile)):
        for page in range(1, MAX_PAGES + 1):
            if qi or page > 1:
                polite_sleep(1.0)
            resp = client.get(SEARCH_URL, params={"q": q, "country": COUNTRY, "page": page,
                                                  "sort": "recent"}, headers=headers)
            resp.raise_for_status()
            items = (resp.json() or {}).get("jobs") or []
            if not items:            # the docs say: keep paging until a page is empty
                break
            for item in items:
                job = parse_item(item)
                if job:
                    jobs.setdefault(job.external_id, job)
    return list(jobs.values())
