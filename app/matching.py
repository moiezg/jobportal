"""Decide whether a job fits *your* rules.

Rules (editable in the Profile page):
  1. India: remote anywhere in India, or any work mode (office, hybrid, remote) in your home city
     (Bangalore by default).
  2. Remote and open worldwide.
  3. Destination countries (EU, UK, Australia, NZ by default), any work mode, but only
     with visa sponsorship and/or relocation stated in the posting.

match: 1 = fits, 2 = worth a look (needs a human check), 0 = does not fit.
"""
from __future__ import annotations

import re

from .geo import india_eligibility
from .models import Job, Profile


def _kw_regex(words: list[str]) -> re.Pattern | None:
    words = [w.strip() for w in words if w.strip()]
    if not words:
        return None
    return re.compile(r"(?<![\w])(?:" + "|".join(re.escape(w) for w in words) + r")(?![\w])", re.I)


def title_ok(title: str, profile: Profile) -> tuple[bool, str]:
    inc = _kw_regex(profile.title_keywords)
    exc = _kw_regex(profile.exclude_keywords)
    if exc and exc.search(title):
        return False, "Title contains an excluded word"
    if inc and not inc.search(title):
        return False, "Title doesn't match your role keywords"
    return True, ""


def evaluate(job: Job, profile: Profile) -> tuple[int, str]:
    ok, why = title_ok(job.title, profile)
    if not ok:
        return 0, why

    countries = job.country_list
    dest = set(profile.destination_countries)
    mode = job.work_mode

    # 1. India
    if "IN" in countries:
        loc = job.location.lower()
        in_home = any(c.lower() in loc for c in profile.home_cities)
        if mode == "remote":
            return 1, "Remote in India"
        if in_home:
            label = {"hybrid": "Hybrid", "onsite": "In-office"}.get(mode, "Office or hybrid")
            return 1, f"{label} in your home city"
        return 0, "India role outside your home city and not remote"

    # 2. Remote, open worldwide: the posting text must not shut out candidates in India
    if mode == "remote" and job.remote_scope in ("worldwide", "unknown") and not countries:
        status, evidence = india_eligibility(job.location, job.description, job.countries, job.title)
        if status == "excluded":
            return 0, f"Remote, but not open to India: \u201c{evidence}\u201d"
        if status == "doubtful":
            return 2, f"Remote, but the posting hints at a US/EU-only hire: \u201c{evidence}\u201d"
        if job.remote_scope == "worldwide":
            return 1, "Remote, open to candidates worldwide (no location limits found in the posting)"

    # 3. Destination countries need stated sponsorship / relocation
    hits = [c for c in countries if c in dest]
    if hits:
        where = hits[0]
        kind = job.sponsorship
        if kind in ("visa", "relocation", "both"):
            label = {"visa": "visa sponsorship", "relocation": "relocation support",
                     "both": "visa sponsorship and relocation"}[kind]
            return 1, f"{where}: posting states {label}"
        if kind == "none":
            return 0, f"{where}: posting rules out sponsorship or needs existing work rights"
        if "GB" in hits and job.uk_sponsor in ("licensed", "possible"):
            return 2, "UK licensed sponsor, but the posting doesn't confirm sponsorship"
        return 0, f"{where}: sponsorship / relocation not confirmed in the posting"

    if mode == "remote" and job.remote_scope == "restricted" and not countries:
        return 0, f"Remote, but limited: {job.location}"

    # 4. Remote with unclear eligibility
    if mode == "remote" and not countries and job.remote_scope == "unknown":
        return 2, "Remote, but eligible countries aren't stated (no limits found in the text either)"

    if countries:
        return 0, "Outside your target regions"
    return 0, "Location unclear"
