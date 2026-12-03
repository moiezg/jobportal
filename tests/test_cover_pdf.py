import re
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import candidate, db, pdfgen
from app.local_cover import MAX_WORDS, MIN_WORDS, write_local_cover
from app.main import create_app

from .conftest import PASSWORD, token
from .test_app import post, seed
from .test_candidate import PROFILE_FORM

LETTER = {"greeting": "Dear Acme Hiring Team,", "paragraphs": ["First <b>para</b>.", "Second para."],
          "closing": "Kind regards,"}
JOB_TEXT = ("We build payment APIs in Java with Kafka and PostgreSQL on Kubernetes. Experience with Rust and "
            "Elixir is a plus. Visa sponsorship available.")
PREFS = {"facts": "Based in Bengaluru, India\nOpen to relocation to the EU\nRequires visa sponsorship to work outside India"}


def rich_profile():
    p = candidate.profile_from_form(PROFILE_FORM)
    p["experience"][0]["bullets"] += ["Mentored 4 engineers on Kafka consumer design and PostgreSQL tuning",
                                      "Owned on-call for the payments platform and its Kafka pipelines"]
    p["experience"].append({"title": "Software Engineer", "company": "ShopFast", "location": "", "dates": "2017-2021",
                            "bullets": ["Developed order services in Java with PostgreSQL and Kafka",
                                        "Cut checkout errors by 20% with idempotent payment retries"]})
    return p


def test_cover_template_renders_and_escapes():
    profile = candidate.profile_from_form(PROFILE_FORM)
    html = pdfgen.render_cover_html(LETTER, profile, "Acme GmbH", "Senior Backend Engineer", today="3 December 2026")
    assert "Asha Rao" in html and "Re: Senior Backend Engineer at Acme GmbH" in html
    assert "Second para." in html and "3 December 2026" in html
    assert "&lt;b&gt;para&lt;/b&gt;" in html and "<b>para</b>" not in html
    assert "<aside" not in html and "<script" not in html
    assert pdfgen.render_html(profile).startswith("<!doctype html>")        # resume rendering unchanged


def test_local_letter_uses_only_profile_facts():
    p = rich_profile()
    letter = write_local_cover(p, PREFS, "Senior Backend Engineer", "Acme GmbH", JOB_TEXT, ["DE"])
    text = " ".join([letter["greeting"], *letter["paragraphs"]])
    source = candidate.profile_text(p) + PREFS["facts"] + "Acme GmbH Senior Backend Engineer"
    for n in re.findall(r"\d[\d,.%+]*", text):
        assert n.rstrip(".,") in source, n
    words = sum(len(x.split()) for x in letter["paragraphs"])
    assert 100 <= words <= MAX_WORDS, words          # MIN_WORDS is reached only when the profile has enough material
    assert MIN_WORDS < MAX_WORDS
    assert "I am a backend engineer with 8 years in payments" in text
    assert "relocation to the EU" in text and "Rust" not in text and "Elixir" not in text
    assert any("Rust" in g for g in letter["gaps"]) and letter["greeting"] == "Dear Acme GmbH Hiring Team,"


def test_relocation_only_abroad_and_learning_skills_not_claimed():
    p = rich_profile()
    p["skills"].append({"category": "Learning", "items": ["Python (learning)"]})
    india = write_local_cover(p, PREFS, "Backend Engineer", "Acme", JOB_TEXT + " Python.", ["IN"])
    text = " ".join(india["paragraphs"])
    assert "relocation" not in text.lower() and "visa" not in text.lower()
    assert "Python" not in text and any("Python" in g for g in india["gaps"])


def test_local_route_without_ai_key_and_pdf_download(settings, monkeypatch):
    bare = replace(settings, anthropic_api_key="")
    app = create_app(bare)
    c = TestClient(app, follow_redirects=False)
    assert c.post("/login", data={"password": PASSWORD, "csrf_token": token(c)}).status_code == 303
    seed(bare)
    r = post(c, "/jobs/1/cover-letter-local", page="/jobs/1")
    assert r.headers["location"] == "/me"                                   # no saved profile yet
    post(c, "/me", PROFILE_FORM, page="/me")
    page = c.get("/jobs/1").text
    assert "Quick cover letter (free, no AI)" in page and "aistudio.google.com" in page
    r = post(c, "/jobs/1/cover-letter-local", page="/jobs/1")
    assert r.status_code == 303 and r.headers["location"].startswith("/cover/")
    with db.session(bare) as conn:
        row = conn.execute("SELECT model, input_tokens FROM cover_letters").fetchone()
    assert row["model"] == "Local engine (no AI)" and row["input_tokens"] == 0
    view = c.get(r.headers["location"]).text
    assert "Download PDF" in view and "Written by Local engine (no AI)." in view

    monkeypatch.setattr("app.main.build_cover_pdf", lambda letter, profile, company, role: (b"%PDF-1.7 " + company.encode(), 1))
    dl = c.get(r.headers["location"] + "/download.pdf")
    assert dl.status_code == 200 and dl.headers["content-type"] == "application/pdf"
    assert dl.content.startswith(b"%PDF") and b"Acme GmbH" in dl.content and "Cover_letter" in dl.headers["content-disposition"]

    def broken(*a):
        raise pdfgen.PdfError("PDF export needs Google Chrome")
    monkeypatch.setattr("app.main.build_cover_pdf", broken)
    r2 = c.get(r.headers["location"] + "/download.pdf")
    assert r2.status_code == 303 and "needs Google Chrome" in c.get(r.headers["location"]).text


@pytest.mark.skipif(pdfgen.find_chrome() is None, reason="needs Chrome or Chromium")
def test_real_chrome_prints_a_one_page_letter():
    p = rich_profile()
    letter = write_local_cover(p, PREFS, "Senior Backend Engineer", "Acme GmbH", JOB_TEXT, ["DE"])
    pdf, pages = pdfgen.build_cover_pdf(letter, p, "Acme GmbH", "Senior Backend Engineer")
    assert pdf.startswith(b"%PDF") and pages == 1
