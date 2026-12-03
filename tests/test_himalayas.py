import time

import httpx

from app import db
from app.models import Job, Profile
from app.pipeline import classify
from app.sources import himalayas

from .test_app import seed

INDIA = {"title": "Java-Backend Developer", "companyName": "Acme India", "guid": "https://himalayas.app/c/acme/jobs/1",
         "applicationLink": "https://himalayas.app/companies/acme/jobs/java-backend?utm_source=api",
         "locationRestrictions": ["India"], "pubDate": 1796088467, "expiryDate": time.time() + 86400,
         "description": "<p>Java, Spring Boot, Kafka</p>"}
WORLD = dict(INDIA, title="Backend Engineer", guid="g2", applicationLink="https://himalayas.app/j/2",
             locationRestrictions=[])
MANY = dict(INDIA, title="Platform Engineer", guid="g3", applicationLink="https://himalayas.app/j/3",
            locationRestrictions=["Germany", "India", "Brazil"])


def test_parse_india_worldwide_many_and_expired():
    j = himalayas.parse_item(INDIA)
    assert (j.countries, j.location, j.remote_scope, j.work_mode) == ("IN", "Remote: India", "restricted", "remote")
    assert j.url == INDIA["applicationLink"]                 # Apply must use applicationLink unchanged
    assert j.posted_at.startswith("2026-") and "Spring Boot" in j.description
    w = himalayas.parse_item(WORLD)
    assert (w.countries, w.location, w.remote_scope) == ("", "Remote, worldwide", "worldwide")
    m = himalayas.parse_item(MANY)
    assert m.countries.split(",")[0] == "IN" and m.location == "Remote: India + 2 more countries"
    assert himalayas.parse_item(dict(INDIA, expiryDate=time.time() - 60)) is None
    assert himalayas.parse_item(dict(INDIA, applicationLink="javascript:x")) is None
    assert classify(j, Profile(), None).match == 1 and classify(w, Profile(), None).match == 1


def test_queries_from_role_keywords():
    p = Profile(title_keywords=["back-end", "Back End", "backend", "software engineer", "java", "sde", "go"])
    assert himalayas.queries(p) == ["backend", "software engineer", "java", "sde", "go"]


def test_fetch_pages_until_empty_dedupes_and_sends_key(settings, monkeypatch):
    monkeypatch.setattr(himalayas, "polite_sleep", lambda s: None)
    monkeypatch.setenv("HIMALAYAS_API_KEY", "hk-secret")
    calls = []

    def handler(req):
        calls.append(dict(req.url.params))
        assert req.headers["authorization"] == "Bearer hk-secret" and req.url.params["country"] == "India"
        page = int(req.url.params["page"])
        return httpx.Response(200, json={"jobs": [INDIA, WORLD] if page == 1 else []})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    jobs = himalayas.fetch(client, Profile(title_keywords=["backend", "java"]), settings)
    assert len(jobs) == 2                                      # same guids across queries count once
    assert [(c["q"], c["page"]) for c in calls] == [("backend", "1"), ("backend", "2"), ("java", "1"), ("java", "2")]


def test_india_country_filter_includes_worldwide_remote(authed, settings):
    seed(settings)
    with db.session(settings) as conn:
        db.save_job(conn, classify(himalayas.parse_item(INDIA), Profile(), None))
    page = authed.get("/jobs?show=all&country=india").text
    assert "Java-Backend Developer" in page and "Worldwide Inc" in page and "Acme GmbH" not in page
    assert "India + worldwide remote (2)" in page and ">India (1)<" in page and ">Germany (1)<" in page
    de = authed.get("/jobs?show=all&country=DE").text
    assert "Acme GmbH" in de and "Java-Backend Developer" not in de


def test_timezone_limits_exclude_india():
    us_hours = dict(WORLD, guid="g9", timezoneRestrictions=[-8, -7, -6, -5])
    j = himalayas.parse_item(us_hours)
    assert j.remote_scope == "restricted" and "excludes India" in j.location
    assert classify(j, Profile(), None).match == 0
    ist = himalayas.parse_item(dict(WORLD, guid="g10", timezoneRestrictions=[1, 2, 5.5]))
    assert ist.remote_scope == "worldwide" and classify(ist, Profile(), None).match == 1
