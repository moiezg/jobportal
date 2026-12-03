import httpx
import pytest

from app import db
from app.models import Profile
from app.sources import ats, reed, remote_boards
from app.sources.base import SourceSkipped

from .test_app import post

SR_POSTING = {"id": "744", "name": "Senior Backend Engineer", "company": {"identifier": "Freshworks", "name": "Freshworks"},
              "releasedDate": "2026-12-02T18:19:42.709Z",
              "location": {"city": "Bengaluru", "country": "in", "remote": False, "hybrid": True,
                           "fullLocation": "Bengaluru, , India"}}
SR_DETAILS = {"postingUrl": "https://jobs.smartrecruiters.com/Freshworks/744-senior-backend-engineer",
              "jobAd": {"sections": {"jobDescription": {"text": "<p>Java and Kafka. Hybrid in Bengaluru.</p>"}}}}
RECRUITEE = {"offers": [{"id": 1, "title": "Backend Engineer", "careers_url": "https://careers.bunq.com/o/backend",
                         "location": "Amsterdam, North Holland, Netherlands", "country_code": "NL", "remote": False,
                         "hybrid": True, "published_at": "2026-11-27 15:40:24 UTC", "company_name": "bunq",
                         "description": "<p>We offer visa sponsorship.</p>", "requirements": "<p>Go</p>"}]}
PERSONIO = """<?xml version="1.0" encoding="UTF-8"?><workzag-jobs><position><id>29</id>
<subcompany>Personio SE</subcompany><office>Munich</office><additionalOffices><office>Dublin</office></additionalOffices>
<name>Senior Software Engineer</name><jobDescriptions><jobDescription><name>The role</name>
<value><![CDATA[<p>Relocation support available.</p>]]></value></jobDescription></jobDescriptions>
<createdAt>2026-11-26T16:55:38+00:00</createdAt></position></workzag-jobs>"""
WWR = """<?xml version="1.0"?><rss version="2.0"><channel><item><title>GitLab: Backend Engineer (Go)</title>
<region>Anywhere in the World</region><link>https://weworkremotely.com/remote-jobs/gitlab-backend</link>
<guid>https://weworkremotely.com/remote-jobs/gitlab-backend</guid><pubDate>Mon, 01 Dec 2026 18:33:49 +0000</pubDate>
<description>&lt;p&gt;Go and Postgres&lt;/p&gt;</description></item>
<item><title>No company separator</title><link>https://weworkremotely.com/x</link></item></channel></rss>"""
NOMAD = {"url": "https://www.workingnomads.com/job/go/1/", "title": "Senior Back-end Developer", "company_name": "Acme",
         "location": "EU, India, Singapore", "pub_date": "2026-11-27T11:15:47-05:00", "description": "<p>Python</p>"}
REED_ITEM = {"jobId": 555, "employerName": "Bank Ltd", "jobTitle": "Senior Backend Engineer", "locationName": "London",
             "date": "01/12/2026", "jobDescription": "Short snippet", "jobUrl": "https://www.reed.co.uk/jobs/555"}


def test_smartrecruiters_recruitee_personio_parsers():
    j = ats.parse_smartrecruiters_posting(SR_POSTING, SR_DETAILS, "Freshworks")
    assert (j.countries, j.location, j.work_mode) == ("IN", "Bengaluru, India", "hybrid")
    assert j.url.endswith("744-senior-backend-engineer") and "Kafka" in j.description
    bare = ats.parse_smartrecruiters_posting(SR_POSTING, None, "Freshworks")
    assert bare.url == "https://jobs.smartrecruiters.com/Freshworks/744" and bare.description == ""
    r = ats.parse_recruitee(RECRUITEE, "bunq")[0]
    assert (r.countries, r.work_mode, r.company, r.posted_at) == ("NL", "hybrid", "bunq", "2026-11-27T15:40:24")
    p = ats.parse_personio(PERSONIO, "personio")[0]
    assert p.location == "Munich; Dublin" and p.countries == "DE,IE" and "Relocation support" in p.description
    assert p.url == "https://personio.jobs.personio.de/job/29"
    assert ats.parse_spec("smartrecruiters:Freshworks") and ats.parse_spec("personio:acme")
    assert ats.parse_spec("workday:acme") is None


def test_smartrecruiters_fetch_only_details_for_matching_titles(settings, monkeypatch):
    monkeypatch.setattr(ats, "polite_sleep", lambda s: None)
    seen = []

    def handler(req):
        seen.append(req.url.path)
        if req.url.path.endswith("/postings"):
            other = dict(SR_POSTING, id="745", name="Sales Manager")
            return httpx.Response(200, json={"content": [SR_POSTING, other]})
        return httpx.Response(200, json=SR_DETAILS)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    jobs = ats.fetch(client, Profile(ats_boards=["smartrecruiters:Freshworks"]), settings)
    assert len(jobs) == 2 and sum(p.endswith("/744") for p in seen) == 1 and not any(p.endswith("/745") for p in seen)


def test_wwr_and_workingnomads():
    jobs = remote_boards.parse_wwr(WWR)
    assert len(jobs) == 1
    j = jobs[0]
    assert (j.company, j.title, j.remote_scope, j.posted_at) == ("GitLab", "Backend Engineer (Go)", "worldwide",
                                                                 "2026-12-01T18:33:49+00:00")
    n = remote_boards.parse_workingnomads(NOMAD)
    assert n.countries.split(",")[0] == "IN" and n.work_mode == "remote"
    assert remote_boards.parse_workingnomads(dict(NOMAD, url="javascript:x")) is None


def test_reed_parse_skip_and_fetch(settings, monkeypatch):
    j = reed.parse_item(REED_ITEM, {"jobDescription": "<p>Visa sponsorship available</p>"})
    assert (j.countries, j.location, j.posted_at) == ("GB", "London, UK", "2026-12-01")
    assert "Visa sponsorship" in j.description
    monkeypatch.delenv("REED_API_KEY", raising=False)
    with pytest.raises(SourceSkipped):
        reed.fetch(httpx.Client(), Profile(), settings)

    monkeypatch.setenv("REED_API_KEY", "rk")
    monkeypatch.setattr(reed, "polite_sleep", lambda s: None)

    def handler(req):
        assert req.headers["authorization"].startswith("Basic ")
        if req.url.path.endswith("/search"):
            return httpx.Response(200, json={"results": [REED_ITEM]})
        return httpx.Response(200, json={"jobDescription": "Full text with relocation"})

    jobs = reed.fetch(httpx.Client(transport=httpx.MockTransport(handler)), Profile(title_keywords=["backend"]), settings)
    assert len(jobs) == 1 and "relocation" in jobs[0].description


def test_recommended_boards_button(authed, settings):
    page = authed.get("/profile").text
    assert "Recommended company boards" in page and "Freshworks" in page
    post(authed, "/profile/boards/recommended", page="/profile")
    with db.session(settings) as conn:
        boards = db.load_profile(conn).ats_boards
    total = sum(len(v) for v in ats.RECOMMENDED_BOARDS.values())
    assert len(boards) == total and all(ats.parse_spec(b) for b in boards)
    post(authed, "/profile/boards/recommended", page="/profile")
    assert "already in your list" in authed.get("/profile").text


def test_reed_applicant_count_is_stored_and_scored(settings):
    from app.pipeline import classify
    from app.scoring import candidate_from_text, score
    job = reed.parse_item(dict(REED_ITEM, applications=420), {"jobDescription": "Java, Kafka. Visa sponsorship available."})
    assert job.applicants == 420
    db.init_db(settings)
    with db.session(settings) as conn:
        db.save_job(conn, classify(job, Profile(), None))
        row = conn.execute("SELECT * FROM jobs WHERE source='reed'").fetchone()
    assert row["applicants"] == 420
    s = score(row, candidate_from_text("Senior Backend Engineer, 13+ years. Java, Kafka, Spring Boot."))
    assert any("420 people have already applied" in w for w in s["why"])


def test_old_database_gets_applicants_column(tmp_path, settings):
    import sqlite3
    path = tmp_path / "portal.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, external_id TEXT NOT NULL, "
                "title TEXT NOT NULL, company TEXT NOT NULL, location TEXT NOT NULL DEFAULT '', countries TEXT NOT NULL DEFAULT '', "
                "work_mode TEXT NOT NULL DEFAULT 'unknown', remote_scope TEXT NOT NULL DEFAULT 'n/a', url TEXT NOT NULL, "
                "description TEXT NOT NULL DEFAULT '', posted_at TEXT, fetched_at TEXT NOT NULL, sponsorship TEXT NOT NULL DEFAULT 'unknown', "
                "sponsorship_evidence TEXT NOT NULL DEFAULT '', uk_sponsor TEXT NOT NULL DEFAULT '', uk_sponsor_note TEXT NOT NULL DEFAULT '', "
                "match INTEGER NOT NULL DEFAULT 0, match_reason TEXT NOT NULL DEFAULT '', UNIQUE (source, external_id))")
    con.commit()
    con.close()
    db.init_db(settings)
    with db.session(settings) as conn:
        assert "applicants" in {r["name"] for r in conn.execute("PRAGMA table_info(jobs)")}
