import httpx
import pytest

from app import db
from app.matching import evaluate
from app.models import Profile
from app.pipeline import refresh_all
from app.sources import adzuna, arbeitnow, ats, remote_boards
from app.sources.base import SourceSkipped, describe_error
from app.uk_register import UKRegister, find_csv_url, normalize_name, parse_register, replace_register

ARBEIT = {"slug": "be-senior-berlin", "company_name": "Acme GmbH", "title": "Senior Backend Engineer",
          "description": "<p>We offer <b>visa sponsorship</b> and relocation support.</p>",
          "remote": False, "url": "https://www.arbeitnow.com/jobs/be-senior-berlin", "tags": ["Java"],
          "job_types": ["Full Time"], "location": "Berlin", "created_at": 1764000000}


def test_arbeitnow_parse():
    job = arbeitnow.parse_item(ARBEIT, "arbeitnow")
    assert job.countries == "DE" and job.work_mode == "unknown"
    assert "visa sponsorship" in job.description and "Tags: Java" in job.description
    assert job.posted_at and job.posted_at.startswith("2025")
    assert arbeitnow.parse_item({"title": "x"}, "arbeitnow") is None
    bad = dict(ARBEIT, url="javascript:alert(1)")
    assert arbeitnow.parse_item(bad, "arbeitnow") is None
    uk = arbeitnow.parse_item(dict(ARBEIT, location="Remote", remote=True), "arbeitnow_uk")
    assert uk.countries == "GB" and uk.work_mode == "remote"


def test_adzuna_parse_and_skip(settings):
    item = {"id": "42", "title": "Senior <strong>Backend</strong> Engineer", "redirect_url": "https://adz.test/42",
            "company": {"display_name": "Zed Ltd"}, "location": {"display_name": "London, UK"},
            "description": "Great role. Hybrid.", "created": "2026-11-20T10:00:00Z"}
    job = adzuna.parse_item(item, "gb")
    assert job.title == "Senior Backend Engineer" and job.countries == "GB" and job.work_mode == "hybrid"
    assert job.external_id == "gb:42" and job.posted_at == "2026-11-20T10:00:00Z"
    # Adzuna stamps are the market's local time labelled "Z": 10:00 IST is 04:30 UTC
    india = adzuna.parse_item(dict(item, id="43"), "in")
    assert india.posted_at == "2026-11-20T04:30:00Z"
    # an explicit offset is already unambiguous and must be left alone
    offset = adzuna.parse_item(dict(item, id="44", created="2026-11-20T10:00:00+05:30"), "in")
    assert offset.posted_at == "2026-11-20T10:00:00+05:30"
    with pytest.raises(SourceSkipped):
        adzuna.fetch(httpx.Client(), Profile(), settings.__class__(**{**settings.__dict__, "adzuna_app_id": ""}))


def test_remote_boards_parse():
    rem = {"id": 7, "url": "https://remotive.com/j/7", "title": "Backend Engineer", "company_name": "R Co",
           "candidate_required_location": "Worldwide", "publication_date": "2026-11-30T08:00:00",
           "description": "<p>Remote</p>"}
    j = remote_boards.parse_remotive(rem)
    assert j.remote_scope == "worldwide" and j.countries == "" and j.work_mode == "remote"
    us = remote_boards.parse_remotive(dict(rem, candidate_required_location="USA Only"))
    assert us.remote_scope == "restricted" and us.countries == "US"
    eu = remote_boards.parse_remotive(dict(rem, candidate_required_location="Europe"))
    assert eu.countries == "EU"
    assert remote_boards.parse_remoteok({"legal": "notice"}) is None
    ok = remote_boards.parse_remoteok({"id": "9", "position": "Python Engineer", "company": "OK Co",
                                       "url": "https://remoteok.com/9", "location": "", "date": "2026-11-29T00:00:00+00:00",
                                       "description": "<p>x</p>"})
    assert ok.remote_scope == "unknown" and ok.work_mode == "remote"
    # live Remote OK posting: region-only location must not count as "eligibility unclear"
    latam = remote_boards.parse_remoteok({"id": "10", "position": "Senior Backend Engineer", "company": "OK Co",
                                          "url": "https://remoteok.com/10", "location": "Latin America",
                                          "date": "2026-11-29T00:00:00+00:00", "description": "<p>x</p>"})
    assert latam.remote_scope == "restricted" and latam.countries == "LATAM"
    assert evaluate(latam, Profile())[0] == 0


def test_ats_parsers():
    assert ats.parse_spec("greenhouse:gitlab") == ("greenhouse", "gitlab")
    assert ats.parse_spec("lever:../etc") is None
    assert ats.parse_spec("workday:x") is None
    gh = ats.parse_greenhouse({"jobs": [{"id": 1, "title": "Backend Engineer", "location": {"name": "Dublin, Ireland"},
                                         "absolute_url": "https://boards.greenhouse.io/x/jobs/1",
                                         "content": "&lt;p&gt;Relocation assistance provided.&lt;/p&gt;",
                                         "first_published": "2026-11-01T00:00:00Z"}]}, "x", "X Inc")
    assert gh[0].countries == "IE" and "Relocation assistance" in gh[0].description
    lv = ats.parse_lever([{"id": "a", "text": "Platform Engineer", "hostedUrl": "https://jobs.lever.co/x/a",
                           "categories": {"allLocations": ["Remote - India", "Berlin"]}, "workplaceType": "remote",
                           "descriptionPlain": "Do things", "createdAt": 1764000000000}], "x")
    assert lv[0].countries == "IN,DE" and lv[0].work_mode == "remote"
    ab = ats.parse_ashby({"jobs": [{"id": "1", "title": "Software Engineer", "location": "Sydney", "isRemote": False,
                                    "jobUrl": "https://jobs.ashbyhq.com/x/1", "descriptionPlain": "Visa support available",
                                    "isListed": True}, {"id": "2", "title": "Hidden", "jobUrl": "https://x.test", "isListed": False}]}, "x")
    assert len(ab) == 1 and ab[0].countries == "AU"


def test_error_descriptions_hide_secrets():
    req = httpx.Request("GET", "https://api.adzuna.com/x?app_key=SECRET123&app_id=ID9")
    resp = httpx.Response(401, request=req)
    err = httpx.HTTPStatusError("boom", request=req, response=resp)
    assert describe_error(err) == "HTTP 401"
    assert "SECRET123" not in describe_error(ValueError("failed app_key=SECRET123&x=1"))


def test_uk_register():
    html = '<a href="https://assets.publishing.service.gov.uk/media/abc/2026-11-05_-_Worker_and_Temporary_Worker.csv">CSV</a>'
    assert find_csv_url(html).endswith("Worker_and_Temporary_Worker.csv")
    assert find_csv_url("<p>nothing</p>") is None
    assert normalize_name("Monzo Bank Ltd.") == "monzo bank"
    assert normalize_name("The ACME Holdings (UK) Limited") == "acme"
    csv_text = ("Organisation Name,Town/City,County,Type & Rating,Route\n"
                "Monzo Bank Limited,London,,Worker (A rating),Skilled Worker\n"
                "Acme Catering Ltd,Leeds,,Worker (A rating),Skilled Worker\n"
                "Student Co,Bath,,Student,Student\n")
    rows = parse_register(csv_text)
    assert len(rows) == 2


def test_uk_lookup(settings):
    db.init_db(settings)
    with db.session(settings) as conn:
        replace_register(conn, parse_register(
            "Organisation Name,Town/City,County,Type & Rating,Route\n"
            "Monzo Bank Limited,London,,Worker (A rating),Skilled Worker\n"))
        uk = UKRegister(conn)
        assert uk.find("Monzo Bank")[0] == "licensed"
        assert uk.find("Monzo")[0] == "possible"           # prefix of a licensed name: flagged, not asserted
        assert uk.find("Mon")[0] == "not_found"            # too short to guess
        assert uk.find("Totally Unknown Co")[0] == "not_found"


def _mock_transport():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "arbeitnow.com" in url:
            page = request.url.params.get("page")
            return httpx.Response(200, json={"data": [ARBEIT] if page == "1" else []})
        if "arbeitnow.co.uk" in url:
            return httpx.Response(200, json={"data": []})
        if "remotive.com" in url:
            return httpx.Response(200, json={"jobs": [{"id": 7, "url": "https://remotive.com/j/7",
                                                      "title": "Senior Backend Engineer", "company_name": "R Co",
                                                      "candidate_required_location": "Worldwide",
                                                      "publication_date": "2026-11-30T08:00:00", "description": "<p>Remote</p>"}]})
        if "remoteok.com" in url:
            return httpx.Response(500)
        return httpx.Response(404)
    return httpx.MockTransport(handler)


def test_refresh_pipeline_isolated_sources(settings, monkeypatch):
    for mod in (arbeitnow, adzuna, ats):
        monkeypatch.setattr(mod, "polite_sleep", lambda *_: None)
    db.init_db(settings)
    client = httpx.Client(transport=_mock_transport())
    summary = refresh_all(settings, force=True, client=client)
    assert summary["arbeitnow"]["status"] == "ok" and summary["arbeitnow"]["fits"] == 1
    assert summary["remotive"]["status"] == "ok" and summary["remotive"]["fits"] == 1
    assert summary["remoteok"]["status"] == "error" and summary["remoteok"]["detail"] == "HTTP 500"
    assert summary["adzuna"]["status"] == "skipped" and summary["ats"]["status"] == "skipped"
    with db.session(settings) as conn:
        rows = conn.execute("SELECT source, sponsorship, match FROM jobs ORDER BY source").fetchall()
        assert [(r["source"], r["sponsorship"], r["match"]) for r in rows] == [
            ("arbeitnow", "both", 1), ("remotive", "unknown", 1)]
        # a second, non-forced run respects the minimum interval
    again = refresh_all(settings, client=client)
    assert again["remotive"]["status"] == "skipped"
