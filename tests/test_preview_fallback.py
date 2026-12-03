import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import db, pdfgen
from app.main import LOCAL_ENGINE, create_app

from .conftest import MASTER, PASSWORD, TAILORED, FakeClient, token
from .test_app import post, seed
from .test_candidate import PROFILE_FORM

FAKE_PDF = (b"%PDF-1.7 fake", 2)


@pytest.fixture(autouse=True)
def fast_pdf(monkeypatch):
    monkeypatch.setattr("app.main.build_pdf", lambda resume, *a: FAKE_PDF)
    monkeypatch.setattr("app.main.build_cover_pdf", lambda *a, **k: (b"%PDF-1.7 letter", 1))


def login(app):
    c = TestClient(app, follow_redirects=False)
    assert c.post("/login", data={"password": PASSWORD, "csrf_token": token(c)}).status_code == 303
    return c


def no_key_client(settings):
    app = create_app(replace(settings, anthropic_api_key=""))
    return app, login(app)


def rows(settings, table):
    with db.session(settings) as conn:
        return conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()


def test_preview_routes_are_inline_and_only_they_can_be_framed(authed, app, settings):
    seed(settings)
    post(authed, "/me", PROFILE_FORM, page="/me")
    loc = post(authed, "/jobs/1/tailor-local", page="/jobs/1").headers["location"]
    page = authed.get(loc)
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert page.headers["x-frame-options"] == "DENY"
    assert f'<iframe class="pdf-frame" src="{loc}/preview.pdf"' in page.text and "Open the PDF" in page.text

    r = authed.get(loc + "/preview.pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("inline;") and r.content.startswith(b"%PDF")
    assert "frame-ancestors 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "SAMEORIGIN" and "x-frame-preview" not in r.headers
    assert authed.get(loc + "/download.pdf").headers["content-disposition"].startswith("attachment;")

    cloc = post(authed, "/jobs/1/cover-letter-local", page="/jobs/1").headers["location"]
    assert f'src="{cloc}/preview.pdf"' in authed.get(cloc).text
    c = authed.get(cloc + "/preview.pdf")
    assert c.headers["content-disposition"].startswith("inline;") and c.content == b"%PDF-1.7 letter"
    assert "frame-ancestors 'self'" in c.headers["content-security-policy"]


def test_preview_without_chrome_returns_503(authed, settings, monkeypatch):
    seed(settings)
    post(authed, "/me", PROFILE_FORM, page="/me")
    loc = post(authed, "/jobs/1/tailor-local", page="/jobs/1").headers["location"]

    def broken(resume, *a):
        raise pdfgen.PdfError("PDF export needs Google Chrome or Chromium")
    monkeypatch.setattr("app.main.build_pdf", broken)
    r = authed.get(loc + "/preview.pdf")
    assert r.status_code == 503 and "needs Google Chrome" in r.text
    assert authed.get(loc).status_code == 200                      # the HTML version still renders


def test_tailor_without_any_key_falls_back_to_local(settings):
    app, c = no_key_client(settings)
    seed(settings)
    post(c, "/me", PROFILE_FORM, page="/me")
    page = c.get("/jobs/1").text
    assert "No AI key yet: this will use the free local engine" in page and 'action="/jobs/1/tailor"' in page
    r = post(c, "/jobs/1/tailor", {"instructions": ""}, page="/jobs/1")
    assert r.status_code == 303 and r.headers["location"].startswith("/tailored/")
    page = c.get(r.headers["location"]).text
    assert "AI unavailable (no AI key saved yet), so the free local engine made this" in page
    row = rows(settings, "tailored")[-1]
    assert row["model"] == LOCAL_ENGINE and json.loads(row["notes_json"])["fallbacks"] == ["No AI key saved yet"]


def test_failing_providers_fall_back_after_trying(authed, app, settings):
    seed(settings)
    post(authed, "/me", PROFILE_FORM, page="/me")

    class Down(Exception):
        status_code = 503
    calls = []

    def factory(key):
        calls.append(key)
        raise Down()
    app.state.llm_factory = factory
    r = post(authed, "/jobs/1/tailor", {}, page="/jobs/1")
    assert calls and r.headers["location"].startswith("/tailored/")
    assert "AI unavailable (Claude: HTTP 503" in authed.get(r.headers["location"]).text
    assert rows(settings, "tailored")[-1]["model"] == LOCAL_ENGINE

    r = post(authed, "/jobs/1/cover-letter", {}, page="/jobs/1")
    assert r.headers["location"].startswith("/cover/")
    assert "AI unavailable (Claude: HTTP 503" in authed.get(r.headers["location"]).text
    assert rows(settings, "cover_letters")[-1]["model"] == LOCAL_ENGINE


def test_working_ai_is_still_used(authed, app, settings):
    seed(settings)
    post(authed, "/me", PROFILE_FORM, page="/me")
    fake = FakeClient(TAILORED)
    app.state.llm_factory = lambda key: fake
    r = post(authed, "/jobs/1/tailor", {}, page="/jobs/1")
    assert r.headers["location"].startswith("/tailored/") and fake.calls
    assert rows(settings, "tailored")[-1]["model"] != LOCAL_ENGINE


def test_cover_letter_without_key_falls_back(settings):
    app, c = no_key_client(settings)
    seed(settings)
    post(c, "/me", PROFILE_FORM, page="/me")
    r = post(c, "/jobs/1/cover-letter", {}, page="/jobs/1")
    assert r.headers["location"].startswith("/cover/")
    assert rows(settings, "cover_letters")[-1]["model"] == LOCAL_ENGINE


def test_master_resume_only_keeps_the_old_error(settings):
    app, c = no_key_client(settings)
    seed(settings)
    post(c, "/resume", {"resume_text": MASTER}, page="/resume")
    r = post(c, "/jobs/1/tailor", {}, page="/jobs/1")
    assert r.headers["location"] == "/jobs/1" and "No AI provider has a key yet" in c.get("/jobs/1").text
    assert rows(settings, "tailored") == []


def test_group_tailor_falls_back_and_honours_selection(settings):
    from .test_groups import seed_jobs
    app, c = no_key_client(settings)
    seed_jobs(settings)
    post(c, "/me", PROFILE_FORM, page="/me")
    r = post(c, "/groups/java-india/tailor", {"job_ids": ["1", "2"]}, page="/groups")
    assert r.status_code == 303 and r.headers["location"].startswith("/groups/resume/")
    row = rows(settings, "group_resumes")[-1]
    assert row["model"] == LOCAL_ENGINE and sorted(json.loads(row["job_ids_json"])) == [1, 2]
    page = c.get(r.headers["location"]).text
    assert "AI unavailable (no AI key saved yet)" in page and "/preview.pdf" in page
    g = c.get(r.headers["location"] + "/preview.pdf")
    assert g.headers["content-disposition"].startswith("inline;")


@pytest.mark.skipif(pdfgen.find_chrome() is None, reason="needs Chrome or Chromium")
def test_real_preview_pdf(authed, settings, monkeypatch):
    seed(settings)
    post(authed, "/me", PROFILE_FORM, page="/me")
    loc = post(authed, "/jobs/1/tailor-local", page="/jobs/1").headers["location"]
    monkeypatch.setattr("app.main.build_pdf", pdfgen.build_pdf)
    r = authed.get(loc + "/preview.pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF") and int(r.headers["x-resume-pages"]) >= 1
