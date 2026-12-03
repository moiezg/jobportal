import pytest

from app import pdfgen

from .conftest import MASTER, TAILORED, FakeClient
from .test_app import post, seed


def test_template_renders_every_section_in_reading_order():
    resume = dict(TAILORED, key_achievements=[{"title": "Kafka pipelines", "text": "cut lock contention 60%"}],
                  languages=["English — Professional"], publications=["Paper, 2015"])
    html = pdfgen.render_html(resume)
    assert "Asha Rao" in html and "Kafka pipelines" in html and "English — Professional" in html
    assert html.index("Professional Experience") < html.index("<aside>")       # main column first, for ATS parsers
    assert "<script" not in html
    assert "&lt;b&gt;" in pdfgen.render_html(dict(TAILORED, summary="<b>x</b>"))  # content is escaped


def test_missing_chrome_is_reported(monkeypatch):
    monkeypatch.setattr(pdfgen, "find_chrome", lambda: None)
    with pytest.raises(pdfgen.PdfError, match="Chrome"):
        pdfgen.html_to_pdf("<p>x</p>")


def test_pdf_downloads(authed, app, settings, monkeypatch):
    monkeypatch.setattr("app.main.build_pdf", lambda resume, *a: (b"%PDF-1.7 fake " + resume["name"].encode(), 2))
    seed(settings)
    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")
    fake = FakeClient(TAILORED)
    app.state.llm_factory = lambda key: fake
    loc = post(authed, "/jobs/1/tailor", {}, page="/jobs/1").headers["location"]
    assert "Download PDF" in authed.get(loc).text
    r = authed.get(loc + "/download.pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.content.startswith(b"%PDF") and b"Asha Rao" in r.content and r.headers["x-resume-pages"] == "2"
    assert authed.get("/me/preview.pdf").headers["location"] == "/me"          # no saved profile yet

    def broken(resume, *a):
        raise pdfgen.PdfError("PDF export needs Google Chrome")
    monkeypatch.setattr("app.main.build_pdf", broken)
    r = authed.get(loc + "/download.pdf")
    assert r.status_code == 303 and "needs Google Chrome" in authed.get(loc).text


@pytest.mark.skipif(pdfgen.find_chrome() is None, reason="needs Chrome or Chromium")
def test_real_chrome_prints_a_pdf():
    pdf, pages = pdfgen.build_pdf(TAILORED)
    assert pdf.startswith(b"%PDF") and pages >= 1


def test_ats_variant_route_and_template(authed, app, settings, monkeypatch):
    calls = []

    def fake(resume, template="resume_pdf.html"):
        calls.append(template)
        return b"%PDF-1.7 fake", 2
    monkeypatch.setattr("app.main.build_pdf", fake)
    seed(settings)
    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")
    app.state.llm_factory = lambda key: FakeClient(TAILORED)
    loc = post(authed, "/jobs/1/tailor", {}, page="/jobs/1").headers["location"]
    assert "Download PDF (ATS-safe)" in authed.get(loc).text and "Designed version (for emailing people)" in authed.get(loc).text
    r = authed.get(loc + "/download.pdf?ats=1")
    assert r.status_code == 200 and "_ATS.pdf" in r.headers["content-disposition"] and calls[-1] == "resume_ats.html"
    html = pdfgen.render_html(TAILORED, "resume_ats.html")
    assert html.index("Professional Summary") < html.index("Skills") < html.index("Professional Experience")
    assert "aside" not in html and "letter-spacing" not in html and '"liga" 0' in html


@pytest.mark.skipif(pdfgen.find_chrome() is None, reason="needs Chrome or Chromium")
def test_pdfs_extract_as_clean_lines_for_parsers():
    pdfminer = pytest.importorskip("pdfminer.high_level")
    import io
    for template in ("resume_pdf.html", "resume_ats.html"):
        text = pdfminer.extract_text(io.BytesIO(pdfgen.html_to_pdf(pdfgen.render_html(TAILORED, template))))
        lines = [l for l in text.splitlines() if l.strip()]
        assert any("Asha Rao" in l for l in lines), template                       # name on one line
        assert any("PROFESSIONAL EXPERIENCE" in l for l in lines), template        # headings not split
        assert not any(c in text for c in "ﬀﬁﬂﬃﬄ"), template   # no ligature glyphs


def test_ats_safe_is_the_default_download_and_preview(authed, app, settings, monkeypatch):
    calls = []
    monkeypatch.setattr("app.main.build_pdf", lambda resume, template="resume_pdf.html": calls.append(template) or (b"%PDF x", 2))
    seed(settings)
    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")
    app.state.llm_factory = lambda key: FakeClient(TAILORED)
    loc = post(authed, "/jobs/1/tailor", {}, page="/jobs/1").headers["location"]
    authed.get(loc + "/download.pdf")
    authed.get(loc + "/download.pdf?ats=0")
    authed.get(loc + "/preview.pdf")
    authed.get(loc + "/preview.pdf?ats=0")
    assert calls[-4:] == ["resume_ats.html", "resume_pdf.html", "resume_ats.html", "resume_pdf.html"]
    page = authed.get(loc).text
    assert "Preview: ATS-safe version (for job portals)" in page and 'href="?design=1"' in page
    assert "designed version (for people)" in authed.get(loc + "?design=1").text
