"""Closed / expired jobs: feed reconciliation, expiry dates, liveness checks and what the UI hides."""
import httpx
import pytest

from app import db, liveness, pipeline
from app.models import Job, Profile
from app.pipeline import classify, reconcile
from app.sources import arbeitnow, ats, himalayas, remote_boards
from app.sources.base import Coverage

from .test_app import post


def J(source, ext, title="Senior Backend Engineer", posted="2026-12-01T10:00:00+00:00", url=None, **kw):
    return Job(source=source, external_id=ext, title=title, company="Acme", url=url or f"https://jobs.test/{ext}",
               location="Bengaluru, India", countries="IN", work_mode="hybrid", description="Java, Kafka",
               posted_at=posted, **kw)


def seed(settings, *jobs):
    db.init_db(settings)
    with db.session(settings) as conn:
        for j in jobs:
            db.save_job(conn, classify(j, Profile(), None))
        return {r["external_id"]: r["id"] for r in conn.execute("SELECT id, external_id FROM jobs")}


def row(settings, job_id):
    with db.session(settings) as conn:
        return conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()


# ---- reconciliation --------------------------------------------------------------------

def test_complete_board_closes_only_its_own_missing_jobs(settings):
    ids = seed(settings, J("greenhouse", "acme:1"), J("greenhouse", "acme:2"), J("greenhouse", "other:9"),
               J("lever", "acme:1"))
    with db.session(settings) as conn:
        closed, verify = reconcile(conn, [Coverage("greenhouse", {"acme:1"}, prefix="acme:")], "Company boards")
    assert (closed, verify) == (1, [])
    assert "Greenhouse (acme)" in row(settings, ids["acme:2"])["closed_reason"]
    assert row(settings, ids["other:9"])["closed_at"] is None          # another board: not re-read
    with db.session(settings) as conn:
        assert conn.execute("SELECT closed_at FROM jobs WHERE source='lever'").fetchone()[0] is None


def test_window_feed_closes_only_inside_the_covered_span(settings):
    ids = seed(settings, J("remoteok", "new", posted="2026-12-02T10:00:00+00:00"),
               J("remoteok", "old", posted="2026-11-01T10:00:00+00:00"), J("remoteok", "nodate", posted=None))
    with db.session(settings) as conn:
        closed, _ = reconcile(conn, [Coverage("remoteok", {"x"}, mode="window", since="2026-11-27T00:00:00+00:00")],
                              "Remote OK")
    assert closed == 1
    assert row(settings, ids["new"])["closed_at"]
    assert row(settings, ids["old"])["closed_at"] is None and row(settings, ids["nodate"])["closed_at"] is None


def test_capped_or_empty_listing_never_closes_only_queues_checks(settings):
    ids = seed(settings, J("smartrecruiters", "Bosch:1"), J("smartrecruiters", "Bosch:2"), J("ashby", "acme:5"))
    with db.session(settings) as conn:
        closed, verify = reconcile(conn, [Coverage("smartrecruiters", {"Bosch:1"}, prefix="Bosch:", mode="verify"),
                                          Coverage("ashby", set(), prefix="acme:")], "Company boards")
    assert closed == 0
    assert sorted(verify) == sorted([ids["Bosch:2"], ids["acme:5"]])


def test_listed_again_reopens_but_explicit_evidence_sticks(settings):
    ids = seed(settings, J("wwr", "a"), J("wwr", "b"))
    with db.session(settings) as conn:
        db.close_job(conn, ids["a"], f"{db.NOT_LISTED} on We Work Remotely any more")
        db.close_job(conn, ids["b"], 'Posting page says "this job has expired"')
        db.save_job(conn, J("wwr", "a"))
        db.save_job(conn, J("wwr", "b"))
    assert row(settings, ids["a"])["closed_at"] is None
    assert row(settings, ids["b"])["closed_at"]


def test_expiry_dates_close_and_purge_keeps_tracked(settings):
    ids = seed(settings, J("himalayas", "gone", expires_at="2026-01-01T00:00:00+00:00"),
               J("reed", "today", expires_at="2999-01-01"), J("reed", "past", expires_at="2020-05-01"),
               J("himalayas", "tracked", expires_at="2020-01-01T00:00:00+00:00"))
    with db.session(settings) as conn:
        conn.execute("INSERT INTO applications(job_id, status, updated_at) VALUES(?, 'applied', ?)",
                     (ids["tracked"], db.now_iso()))
        assert db.close_expired(conn) == 3
        assert db.purge_stale(conn) == 2
        left = {r["external_id"]: r["closed_at"] for r in conn.execute("SELECT * FROM jobs")}
    assert set(left) == {"today", "tracked"} and left["today"] is None and left["tracked"]


# ---- sources report what they fully re-read ---------------------------------------------------

def _client(routes):
    def handler(request):
        for key, resp in routes.items():
            if key in str(request.url):
                return resp(request) if callable(resp) else resp
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_ats_coverage_per_board_and_failed_board_is_left_alone(settings, monkeypatch):
    monkeypatch.setattr(ats, "polite_sleep", lambda *_: None)
    gh = {"jobs": [{"id": 1, "title": "Backend Engineer", "absolute_url": "https://x.test/1", "location": {"name": "Remote"}}]}
    client = _client({"boards/acme/jobs": httpx.Response(200, json=gh),
                      "boards/acme": httpx.Response(200, json={"name": "Acme"}),
                      "boards/broken": httpx.Response(500)})
    res = ats.fetch(client, Profile(ats_boards=["greenhouse:acme", "greenhouse:broken"]), settings)
    assert [(c.source, c.prefix, c.mode, c.seen) for c in res.coverage] == [("greenhouse", "acme:", "complete", {"acme:1"})]


def test_smartrecruiters_capped_board_is_verify_and_small_board_complete(settings, monkeypatch):
    monkeypatch.setattr(ats, "polite_sleep", lambda *_: None)
    posting = lambda i: {"id": str(i), "name": "Sales Manager", "location": {"country": "in"}}  # noqa: E731
    big = {"totalFound": 5000, "content": [posting(i) for i in range(100)]}
    small = {"totalFound": 2, "content": [posting(1), posting(2)]}
    client = _client({"companies/Big/postings": httpx.Response(200, json=big),
                      "companies/Small/postings": httpx.Response(200, json=small)})
    res = ats.fetch(client, Profile(ats_boards=["smartrecruiters:Big", "smartrecruiters:Small"]), settings)
    assert {c.prefix: c.mode for c in res.coverage} == {"Big:": "verify", "Small:": "complete"}


def test_arbeitnow_complete_only_when_the_pages_run_out(settings, monkeypatch):
    monkeypatch.setattr(arbeitnow, "polite_sleep", lambda *_: None)
    item = {"slug": "a-1", "title": "Backend Engineer", "company_name": "Acme", "url": "https://www.arbeitnow.com/a-1",
            "location": "Berlin", "created_at": 1796000000}
    pages = {1: [item], 2: []}
    client = _client({"job-board-api": lambda r: httpx.Response(
        200, json={"data": pages.get(int(r.url.params["page"]), [item])})})
    assert arbeitnow.fetch(client, Profile(), settings).coverage[0].mode == "complete"
    pages[2] = [dict(item, slug="b-2", created_at=1795000000)]
    cov = arbeitnow.fetch(client, Profile(), settings, max_pages=2).coverage[0]
    assert cov.mode == "verify" and cov.since.startswith("2026-11-18") and cov.seen == {"a-1", "b-2"}


def test_remote_feeds_window_and_expiry_fields(settings):
    data = [{"legal": "x"}] + [{"id": i, "position": "Backend Engineer", "company": "Acme", "url": f"https://r.test/{i}",
                                 "date": f"2026-11-{10 + i:02d}T00:00:00+00:00"} for i in range(20)]
    res = remote_boards.fetch_remoteok(_client({"remoteok": httpx.Response(200, json=data)}), Profile(), settings)
    cov = res.coverage[0]
    assert cov.mode == "window" and cov.since == "2026-11-12T00:00:00+00:00"   # oldest 10% ignored
    wwr = """<rss><channel><item><title>Acme: Backend Engineer</title><link>https://weworkremotely.com/x</link>
    <guid>https://weworkremotely.com/x</guid><pubDate>Mon, 01 Dec 2026 18:33:49 +0000</pubDate>
    <expires_at>Thu, 31 Dec 2026 18:33:49 +0000</expires_at></item></channel></rss>"""
    assert remote_boards.parse_wwr(wwr)[0].expires_at == "2026-12-31T18:33:49+00:00"
    hj = himalayas.parse_item({"title": "Backend Engineer", "companyName": "Acme", "applicationLink": "https://h.test/1",
                               "expiryDate": 4102444800, "guid": "g1"})
    assert hj.expires_at.startswith("2100-01-01")
    assert remote_boards.fetch_remotive(_client({"remotive": httpx.Response(200, json={"jobs": []})}),
                                        Profile(), settings) == []                     # a sample: no coverage


# ---- liveness checks --------------------------------------------------------------------

def _job(source, ext, url="https://jobs.test/posting/12345"):
    return {"id": 1, "source": source, "external_id": ext, "url": url}


def test_smartrecruiters_inactive_posting_is_closed():
    c = _client({"postings/744": httpx.Response(200, json={"id": "744", "active": False}),
                 "postings/745": httpx.Response(200, json={"id": "745", "active": True})})
    assert liveness.check_job(c, _job("smartrecruiters", "BoschGroup:744")).status == "closed"
    assert liveness.check_job(c, _job("smartrecruiters", "BoschGroup:745")).status == "open"


def test_board_membership_and_lever_404():
    c = _client({"boards/acme/jobs": httpx.Response(200, json={"jobs": [{"id": 1}]}),
                 "postings/acme/dead": httpx.Response(404), "postings/acme/live": httpx.Response(200, json={})})
    boards = liveness.BoardCache()
    assert liveness.check_job(c, _job("greenhouse", "acme:1"), boards).status == "open"
    assert liveness.check_job(c, _job("greenhouse", "acme:2"), boards).status == "closed"
    assert liveness.check_job(c, _job("lever", "acme:dead")).status == "closed"
    assert liveness.check_job(c, _job("lever", "acme:live")).status == "open"


@pytest.mark.parametrize("resp,expected", [
    (httpx.Response(404), "closed"),
    (httpx.Response(410), "closed"),
    (httpx.Response(200, html="<h1>Sorry, this job has expired</h1>"), "closed"),
    (httpx.Response(200, html="<p>We are no longer accepting applications.</p>"), "closed"),
    (httpx.Response(200, html="<p>Open until the position has been filled.</p>"), "open"),
    (httpx.Response(200, html="<script>var s='this job has expired'</script><p>Apply now</p>"), "open"),
    (httpx.Response(403), "unknown"),
    (httpx.Response(503), "unknown"),
])
def test_posting_page_evidence(resp, expected):
    c = _client({"jobs.test": resp})
    assert liveness.check_job(c, _job("wwr", "x")).status == expected


def test_network_error_never_closes():
    def boom(request):
        raise httpx.ConnectTimeout("slow")
    c = httpx.Client(transport=httpx.MockTransport(boom))
    assert liveness.check_job(c, _job("smartrecruiters", "Bosch:1")).status == "unknown"
    assert liveness.check_job(c, _job("remoteok", "1")).status == "unknown"


def test_redirect_to_generic_careers_page():
    assert liveness.generic_redirect("https://boards.greenhouse.io/stripe/jobs/6012345",
                                     "https://stripe.com/careers/search")
    assert liveness.generic_redirect("https://jobs.test/job/123456", "https://jobs.test/?error=true")
    assert not liveness.generic_redirect("https://www.adzuna.co.uk/land/ad/4455667", "https://acme.com/jobs/backend-eng")
    assert not liveness.generic_redirect("https://jobs.test/job/123456", "https://jobs.test/job/123456-backend")


def test_sweep_records_and_skips_recent(settings):
    ids = seed(settings, J("smartrecruiters", "Bosch:744"), J("smartrecruiters", "Bosch:745"),
               J("remoteok", "9", url="https://r.test/remote-jobs/999999"))
    c = _client({"postings/744": httpx.Response(200, json={"active": False}),
                 "postings/745": httpx.Response(200, json={"active": True}), "r.test": httpx.Response(500)})
    res = liveness.sweep(settings, client=c, delay=0, workers=2)
    assert res["by_source"]["smartrecruiters"] == {"checked": 2, "closed": 1, "open": 1}
    assert res["by_source"]["remoteok"] == {"checked": 1, "unreachable": 1}
    assert row(settings, ids["Bosch:744"])["closed_at"] and row(settings, ids["9"])["closed_at"] is None
    assert row(settings, ids["9"])["checked_at"]
    assert liveness.sweep(settings, client=c, delay=0)["by_source"] == {}       # all checked within 24h


def test_refresh_reconciles_and_checks_missing_jobs(settings, monkeypatch):
    from app.sources.base import FetchResult
    seed(settings, J("smartrecruiters", "Bosch:744"), J("greenhouse", "acme:1"), J("greenhouse", "acme:2"))

    def fake_fetch(client, profile, s):
        return FetchResult([J("greenhouse", "acme:1")],
                           [Coverage("greenhouse", {"acme:1"}, prefix="acme:"),
                            Coverage("smartrecruiters", set(), prefix="Bosch:", mode="verify")])
    monkeypatch.setattr(pipeline, "SOURCES", {"ats": ("Company boards", fake_fetch, 3)})
    monkeypatch.setenv("LIVENESS_CHECKS", "1")
    monkeypatch.setattr(liveness.time, "sleep", lambda *_: None)
    c = _client({"postings/744": httpx.Response(200, json={"active": False}),
                 "boards/acme/jobs": httpx.Response(200, json={"jobs": [{"id": 1}]})})
    summary = pipeline.refresh_all(settings, force=True, client=c)
    assert summary["ats"]["closed"] == 1
    with db.session(settings) as conn:
        left = {r["external_id"] for r in conn.execute("SELECT external_id FROM jobs")}
        last = db.get_setting(conn, "last_refresh")
    assert left == {"acme:1"}                       # closed + untracked = purged
    assert last["closed_by_check"] == 1


# ---- UI ---------------------------------------------------------------------------------

def test_closed_jobs_hidden_but_tracked_ones_show_closed(authed, settings):
    ids = seed(settings, J("greenhouse", "acme:1", title="Open Backend Engineer"),
               J("greenhouse", "acme:2", title="Closed Backend Engineer"),
               J("greenhouse", "acme:3", title="Tracked Closed Backend Engineer"))
    with db.session(settings) as conn:
        conn.execute("INSERT INTO applications(job_id, status, updated_at) VALUES(?, 'applied', ?)",
                     (ids["acme:3"], db.now_iso()))
        for k in ("acme:2", "acme:3"):
            db.close_job(conn, ids[k], 'Posting page says "this job has expired"')
    jobs = authed.get("/jobs?show=all&min_match=0").text
    assert "Open Backend Engineer" in jobs and "Closed Backend Engineer" not in jobs
    tracker = authed.get("/tracker").text
    assert "Tracked Closed Backend Engineer" in tracker and "pill closed" in tracker
    assert "Closed Backend Engineer" not in authed.get("/groups").text.replace("Tracked Closed", "")
    detail = authed.get(f"/jobs/{ids['acme:3']}").text
    assert "This job looks closed" in detail and "this job has expired" in detail


def test_detail_page_checks_stale_jobs_once(authed, settings, monkeypatch):
    ids = seed(settings, J("smartrecruiters", "Bosch:744"))
    calls = []

    def fake(client, job, boards=None, timeout=10.0):
        calls.append(job["id"])
        return liveness.Verdict("closed", "SmartRecruiters API: posting is no longer active (job has expired)")
    monkeypatch.setenv("LIVENESS_CHECKS", "1")
    monkeypatch.setattr(liveness, "check_job", fake)
    html = authed.get(f"/jobs/{ids['Bosch:744']}").text
    assert "This job looks closed" in html and calls == [ids["Bosch:744"]]
    authed.get(f"/jobs/{ids['Bosch:744']}")
    assert len(calls) == 1                           # closed jobs are not re-checked


def test_check_button(authed, settings, monkeypatch):
    ids = seed(settings, J("lever", "acme:1"))
    monkeypatch.setattr(liveness, "check_job", lambda *a, **k: liveness.Verdict("unknown", "timeout"))
    r = post(authed, f"/jobs/{ids['acme:1']}/check", {}, page=f"/jobs/{ids['acme:1']}")
    assert r.status_code == 303
    assert row(settings, ids["acme:1"])["closed_at"] is None
    assert row(settings, ids["acme:1"])["check_note"] == "unknown: timeout"


def test_himalayas_uses_feed_expiry_never_the_cloudflare_page():
    def never(request):
        raise AssertionError("himalayas.app pages must not be fetched")

    c = httpx.Client(transport=httpx.MockTransport(never))
    job = {**_job("himalayas", "h1", "https://himalayas.app/companies/x/jobs/y"), "expires_at": "2099-01-01T00:00:00+00:00"}
    assert liveness.check_job(c, job).status == "open"
    job["expires_at"] = "2020-01-01T00:00:00+00:00"
    assert liveness.check_job(c, job).status == "closed"


def test_cloudflare_challenge_is_neutral_unknown():
    c = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(403, headers={"cf-mitigated": "challenge", "server": "cloudflare"}, text="Just a moment")))
    v = liveness.check_page(c, "https://jobs.test/posting/1", 5)
    assert v.status == "unknown" and "blocks automatic checks" in v.reason
