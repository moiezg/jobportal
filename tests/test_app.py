import io
import json

from docx import Document

from app import db
from app.models import Job, Profile
from app.pipeline import classify

from .conftest import MASTER, PASSWORD, TAILORED, FakeClient, token


def seed(settings):
    db.init_db(settings)
    jobs = [
        Job(source="arbeitnow", external_id="1", title="Senior Backend Engineer", company="Acme GmbH",
            url="https://www.arbeitnow.com/jobs/1", location="Berlin", countries="DE", work_mode="onsite",
            description="We offer visa sponsorship and relocation."),
        Job(source="arbeitnow", external_id="2", title="Backend Engineer", company="NoVisa BV",
            url="https://www.arbeitnow.com/jobs/2", location="Amsterdam", countries="NL", work_mode="onsite",
            description="We do not offer visa sponsorship."),
        Job(source="remotive", external_id="3", title="Backend Developer", company="Worldwide Inc",
            url="https://remotive.com/j/3", location="Worldwide", work_mode="remote", remote_scope="worldwide",
            description="Remote <script>alert(1)</script>"),
    ]
    with db.session(settings) as conn:
        for j in jobs:
            db.save_job(conn, classify(j, Profile(), None))


def post(client, path, data=None, page="/jobs", **kw):
    data = dict(data or {})
    data["csrf_token"] = token(client, page)
    return client.post(path, data=data, **kw)


def test_requires_login(client):
    for path in ("/jobs", "/tracker", "/resume", "/profile", "/tailored/1"):
        r = client.get(path)
        assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.get("/healthz").json() == {"ok": True}


def test_login_flow_and_csrf(client):
    t = token(client)
    assert client.post("/login", data={"password": PASSWORD}).status_code == 403          # no csrf
    assert client.post("/login", data={"password": "nope", "csrf_token": t}).status_code == 401
    assert client.post("/login", data={"password": PASSWORD, "csrf_token": t}).status_code == 303
    assert client.get("/jobs").status_code == 200
    # state-changing request without a token is refused even when logged in
    assert client.post("/refresh", data={}).status_code == 403
    r = client.get("/jobs")
    assert r.headers["x-frame-options"] == "DENY" and "default-src 'self'" in r.headers["content-security-policy"]


def test_login_rate_limit(client):
    t = token(client)
    for _ in range(5):
        assert client.post("/login", data={"password": "bad", "csrf_token": t}).status_code == 401
    assert client.post("/login", data={"password": PASSWORD, "csrf_token": t}).status_code == 429


def test_jobs_listing_filters_and_escaping(authed, settings):
    seed(settings)
    html = authed.get("/jobs").text
    assert "Acme GmbH" in html and "Worldwide Inc" in html and "NoVisa BV" not in html
    assert "NoVisa BV" in authed.get("/jobs?show=all").text
    assert "Acme GmbH" not in authed.get("/jobs?show=all&country=NL").text
    assert "Worldwide Inc" in authed.get("/jobs?q=worldwide").text
    page = authed.get("/jobs/3").text
    assert "<script>alert(1)" not in page            # stored text is always escaped on output
    assert "&lt;script&gt;alert(1)" in page
    assert authed.get("/jobs/999").status_code == 404
    assert authed.get("/jobs?page=0").status_code == 422


def test_resume_profile_tracker(authed, settings):
    seed(settings)
    r = post(authed, "/resume", {"resume_text": MASTER}, page="/resume")
    assert r.status_code == 303 and "Asha Rao" in authed.get("/resume").text

    up = authed.post("/resume", data={"csrf_token": token(authed, "/resume"), "resume_text": ""},
                     files={"file": ("cv.txt", io.BytesIO(b"Uploaded resume text"), "text/plain")})
    assert up.status_code == 303 and "Uploaded resume text" in authed.get("/resume").text
    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")

    r = post(authed, "/profile", {"title_keywords": "backend, developer", "exclude_keywords": "junior",
                                  "home_cities": "bangalore", "destination_countries": "de, nl, gb",
                                  "adzuna_countries": "gb", "ats_boards": "greenhouse:gitlab\nbogus:thing"},
             page="/profile")
    assert r.status_code == 303
    html = authed.get("/profile").text
    assert ">greenhouse:gitlab</textarea>" in html          # saved list holds only the valid board
    assert "Ignored invalid company boards: bogus:thing" in html

    assert post(authed, "/jobs/1/track").status_code == 303
    tracker = authed.get("/tracker").text
    assert "Senior Backend Engineer" in tracker
    app_id = db.connect(settings).execute("SELECT id FROM applications").fetchone()["id"]
    r = post(authed, f"/tracker/{app_id}", {"status": "applied", "notes": "Referral from Sam", "applied_on": ""},
             page="/tracker")
    assert r.status_code == 303
    html = authed.get("/tracker").text
    assert "Referral from Sam" in html
    assert post(authed, f"/tracker/{app_id}", {"status": "hacked"}, page="/tracker").status_code == 400
    r = post(authed, f"/tracker/{app_id}", {"status": "applied", "applied_on": "31/12/2026"}, page="/tracker")
    assert r.status_code == 303
    assert post(authed, f"/tracker/{app_id}/delete", page="/tracker").status_code == 303
    assert "Nothing tracked yet" in authed.get("/tracker").text


def test_tailor_flow_download_and_cap(authed, app, settings):
    seed(settings)
    fake = FakeClient(TAILORED)
    app.state.llm_factory = lambda key: fake
    # no profile or master resume yet -> redirect to My profile
    r = post(authed, "/jobs/1/tailor", {"instructions": ""}, page="/jobs/1")
    assert r.status_code == 303 and r.headers["location"] == "/me"
    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")

    r = post(authed, "/jobs/1/tailor", {"instructions": "Lead with payments"}, page="/jobs/1")
    assert r.status_code == 303 and r.headers["location"].startswith("/tailored/")
    assert "Lead with payments" in fake.calls[0]["messages"][0]["content"]
    page = authed.get(r.headers["location"])
    assert page.status_code == 200 and "Asha Rao" in page.text and "Kubernetes is requested" in page.text
    assert "No numbers, tools or employers" in page.text

    dl = authed.get(r.headers["location"] + "/download.docx")
    assert dl.status_code == 200 and "attachment" in dl.headers["content-disposition"]
    assert "PayCo" in "\n".join(p.text for p in Document(io.BytesIO(dl.content)).paragraphs)

    for _ in range(2):
        post(authed, "/jobs/1/tailor", {"instructions": ""}, page="/jobs/1")
    capped = post(authed, "/jobs/1/tailor", {"instructions": ""}, page="/jobs/1")      # 4th > cap of 3
    assert capped.status_code == 303 and len(fake.calls) == 3
    assert "Daily limit" in authed.get("/jobs/1").text


def test_tailor_api_failure_is_reported_without_secrets(authed, app, settings):
    seed(settings)
    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")

    class Boom(Exception):
        status_code = 529

    def factory(key):
        raise Boom("key=test-key overloaded")

    app.state.llm_factory = factory
    r = post(authed, "/jobs/1/tailor", {}, page="/jobs/1")
    assert r.status_code == 303 and r.headers["location"] == "/jobs/1"
    html = authed.get("/jobs/1").text
    assert "Every AI provider failed" in html and "Claude: HTTP 529" in html and "test-key" not in html


def test_request_connection_can_cross_threads(settings):
    import threading
    conn = db.connect(settings)
    errors = []

    def use():
        try:
            conn.execute("SELECT 1").fetchone()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    t = threading.Thread(target=use)
    t.start()
    t.join()
    conn.close()
    assert errors == []
