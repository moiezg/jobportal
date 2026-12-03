"""Reed.co.uk Jobseeker API (UK). Needs a key from https://www.reed.co.uk/developers/jobseeker,
sent as the HTTP Basic username with an empty password. Search results only carry a snippet, so
full descriptions (needed for the visa / relocation check) are fetched for titles that match your
role keywords. Written from the public docs; not yet run against the live API.
"""
from __future__ import annotations

import os
from datetime import datetime

import httpx

from ..config import Settings
from ..matching import title_ok
from ..models import Job, Profile
from ..textutil import html_to_text, safe_url
from .base import SourceSkipped, polite_sleep

SEARCH_URL = "https://www.reed.co.uk/api/1.0/search"
DETAILS_URL = "https://www.reed.co.uk/api/1.0/jobs/{}"
MAX_QUERIES = 3
MAX_DETAILS = 30


def _date(value) -> str | None:
    try:
        return datetime.strptime(str(value), "%d/%m/%Y").date().isoformat()
    except (TypeError, ValueError):
        return None


def parse_item(item: dict, details: dict | None = None) -> Job | None:
    title = (item.get("jobTitle") or "").strip()
    company = (item.get("employerName") or "").strip()
    url = safe_url((details or {}).get("externalUrl") or item.get("jobUrl")
                   or (f"https://www.reed.co.uk/jobs/{item.get('jobId')}" if item.get("jobId") else ""))
    if not (title and company and url):
        return None
    location = (item.get("locationName") or "").strip()
    text = (details or {}).get("jobDescription") or item.get("jobDescription")
    return Job(
        source="reed", external_id=str(item.get("jobId") or url), title=title, company=company, url=url,
        location=f"{location}, UK" if location else "UK", countries="GB", work_mode="unknown",
        remote_scope="n/a", description=html_to_text(text), posted_at=_date(item.get("date")),
        applicants=item.get("applications") if isinstance(item.get("applications"), int) else None,
        expires_at=_date(item.get("expirationDate")),
    )


def queries(profile: Profile) -> list[str]:
    out: list[str] = []
    for kw in profile.title_keywords:
        q = kw.strip().lower().replace("back-end", "backend").replace("back end", "backend")
        if q and q not in out:
            out.append(q)
    return out[:MAX_QUERIES] or ["backend engineer"]


def fetch(client: httpx.Client, profile: Profile, settings: Settings) -> list[Job]:
    key = os.environ.get("REED_API_KEY", "").strip()
    if not key:
        raise SourceSkipped("Reed key not set (REED_API_KEY)")
    auth = httpx.BasicAuth(key, "")
    jobs: dict[str, Job] = {}
    details_left = MAX_DETAILS
    for q in queries(profile):
        resp = client.get(SEARCH_URL, params={"keywords": q, "resultsToTake": 100}, auth=auth)
        resp.raise_for_status()
        for item in (resp.json() or {}).get("results") or []:
            if str(item.get("jobId")) in jobs:
                continue
            details = None
            if details_left and title_ok(item.get("jobTitle") or "", profile)[0]:
                d = client.get(DETAILS_URL.format(item.get("jobId")), auth=auth)
                details = d.json() if d.status_code == 200 else None
                details_left -= 1
            job = parse_item(item, details)
            if job:
                jobs[job.external_id] = job
        polite_sleep(1.0)
    return list(jobs.values())
