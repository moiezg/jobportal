"""Company career pages through the public job-board feeds of Greenhouse, Lever, Ashby,
SmartRecruiters, Recruitee and Personio. You list the boards you care about in Job rules ->
Company boards, e.g.

    greenhouse:gitlab
    lever:spotify
    ashby:ramp
    smartrecruiters:Freshworks
    recruitee:bunq
    personio:personio

The slug is the company part of its careers URL (boards.greenhouse.io/<slug>, jobs.lever.co/<slug>,
jobs.ashbyhq.com/<slug>, jobs.smartrecruiters.com/<slug>, <slug>.recruitee.com,
<slug>.jobs.personio.de). Unknown slugs are reported and skipped.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import httpx

from ..config import Settings
from ..geo import infer_countries, infer_work_mode
from ..matching import title_ok
from ..models import Job, Profile
from ..textutil import html_to_text, safe_url
from .base import Coverage, FetchResult, SourceSkipped, iso_from_ms, norm_date, polite_sleep

SPEC = re.compile(r"^(greenhouse|lever|lever-eu|ashby|smartrecruiters|recruitee|personio):([A-Za-z0-9_.-]{1,80})$")
SR_MAX_PAGES = 3          # 100 postings per page
SR_MAX_DETAILS = 15       # full descriptions fetched only for titles that match your role keywords


def parse_spec(spec: str) -> tuple[str, str] | None:
    m = SPEC.match(spec.strip())
    return (m.group(1), m.group(2)) if m else None


def _pretty(slug: str) -> str:
    return re.sub(r"[-_.]+", " ", slug).title()


def _finish(source: str, ext: str, title: str, company: str, url: str, location: str,
            mode_hint: str | None, description: str, posted: str | None) -> Job | None:
    url = safe_url(url)
    if not (title and url):
        return None
    mode = infer_work_mode(location, title, description, explicit=mode_hint)
    return Job(
        source=source, external_id=ext, title=title.strip(), company=company, url=url,
        location=location.strip(), countries=",".join(infer_countries(location)),
        work_mode=mode, remote_scope="restricted" if mode == "remote" else "n/a",
        description=description, posted_at=posted,
    )


def parse_greenhouse(data: dict, slug: str, company: str) -> list[Job]:
    out = []
    for j in (data or {}).get("jobs") or []:
        loc = ((j.get("location") or {}).get("name") or "")
        job = _finish("greenhouse", f"{slug}:{j.get('id')}", j.get("title") or "", company,
                      j.get("absolute_url") or "", loc, None, html_to_text(j.get("content")),
                      norm_date(j.get("first_published") or j.get("updated_at")))
        if job:
            out.append(job)
    return out


def parse_lever(data: list, slug: str) -> list[Job]:
    out = []
    company = _pretty(slug)
    for p in data or []:
        cats = p.get("categories") or {}
        locs = cats.get("allLocations") or ([cats["location"]] if cats.get("location") else [])
        location = "; ".join(str(x) for x in locs)
        desc = p.get("descriptionPlain") or html_to_text(p.get("description"))
        extra = p.get("additionalPlain") or ""
        for lst in p.get("lists") or []:
            extra += "\n" + html_to_text(lst.get("content"))
        job = _finish("lever", f"{slug}:{p.get('id')}", p.get("text") or "", company,
                      p.get("hostedUrl") or "", location, p.get("workplaceType"),
                      (desc + "\n" + extra).strip(), iso_from_ms(p.get("createdAt")))
        if job:
            out.append(job)
    return out


def parse_ashby(data: dict, slug: str) -> list[Job]:
    out = []
    company = _pretty(slug)
    for j in (data or {}).get("jobs") or []:
        if j.get("isListed") is False:
            continue
        loc = j.get("location") or ""
        for sec in j.get("secondaryLocations") or []:
            name = sec.get("location") if isinstance(sec, dict) else sec
            if name:
                loc += f"; {name}"
        hint = j.get("workplaceType") or ("remote" if j.get("isRemote") else None)
        job = _finish("ashby", f"{slug}:{j.get('id')}", j.get("title") or "", company,
                      j.get("jobUrl") or "", loc, hint,
                      j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml")),
                      norm_date(j.get("publishedAt")))
        if job:
            out.append(job)
    return out


def _finish_known(job: Job | None, country_code: str, remote: bool, hybrid: bool) -> Job | None:
    """Apply structured location data that some boards provide instead of free text."""
    if not job:
        return None
    code = (country_code or "").upper()
    if code and code not in job.country_list:
        job.countries = ",".join([code] + job.country_list)
    if remote:
        job.work_mode, job.remote_scope = "remote", "restricted"
    elif hybrid and job.work_mode == "unknown":
        job.work_mode = "hybrid"
    return job


def parse_smartrecruiters_posting(p: dict, details: dict | None, slug: str) -> Job | None:
    loc = p.get("location") or {}
    company = (p.get("company") or {}).get("name") or _pretty(slug)
    ident = (p.get("company") or {}).get("identifier") or slug
    url = (details or {}).get("postingUrl") or f"https://jobs.smartrecruiters.com/{ident}/{p.get('id')}"
    sections = ((details or {}).get("jobAd") or {}).get("sections") or {}
    desc = "\n\n".join(html_to_text(sec.get("text")) for sec in sections.values() if isinstance(sec, dict))
    location = (loc.get("fullLocation") or ", ".join(x for x in (loc.get("city"), loc.get("country")) if x))
    location = re.sub(r"(,\s*)+", ", ", location).strip(", ")
    job = _finish("smartrecruiters", f"{slug}:{p.get('id')}", p.get("name") or "", company, url, location,
                  None, desc, norm_date(p.get("releasedDate")))
    return _finish_known(job, loc.get("country") or "", bool(loc.get("remote")), bool(loc.get("hybrid")))


def parse_recruitee(data: dict, slug: str) -> list[Job]:
    out = []
    for o in (data or {}).get("offers") or []:
        desc = html_to_text(o.get("description")) + "\n\n" + html_to_text(o.get("requirements"))
        job = _finish("recruitee", f"{slug}:{o.get('id')}", o.get("title") or "",
                      o.get("company_name") or _pretty(slug), o.get("careers_url") or "",
                      o.get("location") or "", None, desc.strip(),
                      norm_date(str(o.get("published_at") or "").replace(" UTC", "")))
        job = _finish_known(job, o.get("country_code") or "", bool(o.get("remote")), bool(o.get("hybrid")))
        if job:
            out.append(job)
    return out


def parse_personio(xml_text: str, slug: str) -> list[Job]:
    out = []
    root = ET.fromstring(xml_text)
    for pos in root.iter("position"):
        def text(tag: str) -> str:
            return (pos.findtext(tag) or "").strip()
        offices = [text("office")] + [(o.text or "").strip() for o in pos.findall("additionalOffices/office")]
        location = "; ".join(o for o in offices if o)
        desc = "\n\n".join(f"{(d.findtext('name') or '').strip()}\n{html_to_text(d.findtext('value'))}"
                            for d in pos.findall("jobDescriptions/jobDescription"))
        job = _finish("personio", f"{slug}:{text('id')}", text("name"), text("subcompany") or _pretty(slug),
                      f"https://{slug}.jobs.personio.de/job/{text('id')}", location, None, desc,
                      norm_date(text("createdAt")))
        if job:
            out.append(job)
    return out


def _fetch_smartrecruiters(client: httpx.Client, slug: str, profile: Profile) -> tuple[list[Job], bool]:
    """(jobs, complete): complete is False when the board has more postings than the page cap reads."""
    base = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
    postings = []
    complete = False
    for page in range(SR_MAX_PAGES):
        r = client.get(base, params={"limit": 100, "offset": page * 100})
        r.raise_for_status()
        data = r.json() or {}
        batch = data.get("content") or []
        postings += batch
        total = data.get("totalFound")
        if len(batch) < 100 or (isinstance(total, int) and len(postings) >= total):
            complete = True
            break
    jobs, details_left = [], SR_MAX_DETAILS
    for p in postings:
        details = None
        if details_left and title_ok(p.get("name") or "", profile)[0]:
            d = client.get(f"{base}/{p.get('id')}")
            details = d.json() if d.status_code == 200 else None
            details_left -= 1
        job = parse_smartrecruiters_posting(p, details, slug)
        if job:
            jobs.append(job)
    return jobs, complete


def _board_ids(jobs: list[Job], prefix: str) -> set[str]:
    return {j.external_id for j in jobs if j.external_id.startswith(prefix)}


def fetch(client: httpx.Client, profile: Profile, settings: Settings) -> list[Job]:
    specs = [parse_spec(s) for s in profile.ats_boards]
    specs = [s for s in specs if s]
    if not specs:
        raise SourceSkipped("No company boards configured (Profile -> Company boards)")
    jobs: list[Job] = []
    errors: list[str] = []
    coverage: list[Coverage] = []
    for ats, slug in specs:
        before = len(jobs)
        source, mode = ("lever" if ats == "lever-eu" else ats), "complete"
        try:
            if ats == "greenhouse":
                info = client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}")
                name = (info.json().get("name") if info.status_code == 200 else None) or _pretty(slug)
                r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
                               params={"content": "true"})
                r.raise_for_status()
                jobs += parse_greenhouse(r.json(), slug, name)
            elif ats in ("lever", "lever-eu"):
                host = "api.eu.lever.co" if ats == "lever-eu" else "api.lever.co"
                r = client.get(f"https://{host}/v0/postings/{slug}", params={"mode": "json"})
                r.raise_for_status()
                jobs += parse_lever(r.json(), slug)
            elif ats == "ashby":
                r = client.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
                r.raise_for_status()
                jobs += parse_ashby(r.json(), slug)
            elif ats == "smartrecruiters":
                got, complete = _fetch_smartrecruiters(client, slug, profile)
                jobs += got
                mode = "complete" if complete else "verify"   # capped boards: re-check missing jobs one by one
            elif ats == "recruitee":
                r = client.get(f"https://{slug}.recruitee.com/api/offers/")
                r.raise_for_status()
                jobs += parse_recruitee(r.json(), slug)
            else:
                r = client.get(f"https://{slug}.jobs.personio.de/xml", params={"language": "en"})
                r.raise_for_status()
                jobs += parse_personio(r.text, slug)
            # the board's feed is its whole current list: anything we stored and it no longer has is closed
            coverage.append(Coverage(source, _board_ids(jobs[before:], f"{slug}:"), prefix=f"{slug}:", mode=mode))
        except httpx.HTTPStatusError as exc:
            errors.append(f"{ats}:{slug} HTTP {exc.response.status_code}")
        except httpx.HTTPError:
            errors.append(f"{ats}:{slug} network error")
        except (ET.ParseError, ValueError):
            errors.append(f"{ats}:{slug} unreadable response")
        polite_sleep(1.0)   # Lever asks for ~1 request/second
    if errors and not jobs:
        raise RuntimeError("; ".join(errors))
    return FetchResult(jobs, coverage)


# Boards verified on 2026-12-03 to have live postings in Bangalore / India or the UK, EU, AU, NZ.
RECOMMENDED_BOARDS = {
    "India (Bangalore engineering teams)": [
        "greenhouse:stripe", "greenhouse:databricks", "greenhouse:okta", "greenhouse:rubrik", "greenhouse:gitlab",
        "greenhouse:mongodb", "greenhouse:elastic", "greenhouse:twilio", "greenhouse:coinbase",
        "greenhouse:airbnb", "greenhouse:celonis", "greenhouse:samsara", "greenhouse:datadog",
        "greenhouse:razorpaysoftwareprivatelimited", "greenhouse:groww", "lever:cred", "lever:meesho",
        "lever:zeta", "lever:paytm", "lever:mindtickle", "ashby:openai", "ashby:clickhouse", "ashby:airwallex",
        "ashby:elevenlabs", "ashby:atlan", "ashby:notion", "smartrecruiters:Freshworks",
        "smartrecruiters:ServiceNow", "smartrecruiters:BoschGroup", "smartrecruiters:NielsenIQ",
    ],
    "UK, EU, Australia, New Zealand": [
        "greenhouse:monzo", "greenhouse:adyen", "greenhouse:n26", "greenhouse:intercom", "greenhouse:deliveroo",
        "greenhouse:hellofresh", "greenhouse:sumup", "greenhouse:contentful", "greenhouse:gocardless",
        "greenhouse:cultureamp", "greenhouse:canonical", "lever:spotify", "lever:palantir", "ashby:cohere",
        "ashby:multiverse", "ashby:synthesia", "ashby:linear", "smartrecruiters:Canva",
        "smartrecruiters:DeliveryHero", "recruitee:bunq",
    ],
}
