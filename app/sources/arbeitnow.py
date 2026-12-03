"""Arbeitnow public job-board API (no key). Europe-focused; a UK site exists too.

Terms ask for a link back to Arbeitnow wherever jobs are shown: each job links to its
Arbeitnow page and is labelled with its source.
"""
from __future__ import annotations

import httpx

from ..config import Settings
from ..geo import infer_countries, infer_work_mode
from ..models import Job, Profile
from ..textutil import html_to_text, safe_url
from .base import Coverage, FetchResult, iso_from_epoch, polite_sleep

ENDPOINTS = {
    "arbeitnow": "https://www.arbeitnow.com/api/job-board-api",
    "arbeitnow_uk": "https://www.arbeitnow.co.uk/api/job-board-api",
}


def parse_item(item: dict, source: str) -> Job | None:
    title = (item.get("title") or "").strip()
    company = (item.get("company_name") or "").strip()
    url = safe_url(item.get("url"))
    if not (title and company and url):
        return None
    location = (item.get("location") or "").strip()
    tags = [str(t) for t in (item.get("tags") or [])]
    job_types = [str(t) for t in (item.get("job_types") or [])]
    description = html_to_text(item.get("description"))
    extras = []
    if tags:
        extras.append("Tags: " + ", ".join(tags))
    if job_types:
        extras.append("Job types: " + ", ".join(job_types))
    if extras:
        description = (description + "\n\n" + "\n".join(extras)).strip()

    countries = infer_countries(location)
    if not countries:
        countries = ["GB"] if source == "arbeitnow_uk" else ["DE"]   # these boards are country-focused
    explicit_mode = "remote" if item.get("remote") is True else None
    mode = infer_work_mode(location, title, description, explicit=explicit_mode)
    return Job(
        source=source,
        external_id=str(item.get("slug") or url),
        title=title,
        company=company,
        url=url,
        location=location,
        countries=",".join(countries),
        work_mode=mode,
        remote_scope="restricted" if mode == "remote" else "n/a",
        description=description,
        posted_at=iso_from_epoch(item.get("created_at")),
        explicit_sponsorship="visa" if item.get("visa_sponsorship") is True else None,
    )


def fetch(client: httpx.Client, profile: Profile, settings: Settings, source: str = "arbeitnow",
          max_pages: int = 4) -> list[Job]:
    url = ENDPOINTS[source]
    jobs: list[Job] = []
    seen: set[str] = set()
    oldest = None
    complete = False
    for page in range(1, max_pages + 1):
        resp = client.get(url, params={"page": page})
        resp.raise_for_status()
        items = (resp.json() or {}).get("data") or []
        if not items:
            complete = True
            break
        for item in items:
            seen.add(str(item.get("slug") or item.get("url")))
            created = item.get("created_at")
            if isinstance(created, (int, float)) and (oldest is None or created < oldest):
                oldest = created
            job = parse_item(item, source)
            if job:
                jobs.append(job)
                seen.add(job.external_id)
        polite_sleep(1.0)
    # The API says it is ordered by created_at, but live pages are only roughly sorted (2026-12-03: 52 of
    # 77 jobs missing from pages 1-4 were on pages 5-7). So a capped read closes nothing; jobs it no longer
    # reaches inside its date span are re-checked one by one instead.
    if complete:
        cov = Coverage(source, seen)
    elif oldest is not None:
        cov = Coverage(source, seen, mode="verify", since=iso_from_epoch(oldest))
    else:
        return FetchResult(jobs)
    return FetchResult(jobs, [cov])
