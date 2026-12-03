"""Resume PDF in the owner's design (navy header, dark sidebar), printed by headless Chrome.

The same template and fonts every time, so every tailored resume has the identical layout; only
the content changes. The HTML is written to a private temp file and printed locally (never served),
so the app's CSP does not apply to it. CHROME_PATH overrides where Chrome/Chromium is found.
"""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from pypdf import PdfReader

TEMPLATES = Path(__file__).resolve().parent / "templates"
_env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape(["html"]))
_CANDIDATES = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
               "/Applications/Chromium.app/Contents/MacOS/Chromium",
               "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"]


class PdfError(Exception):
    """User-presentable failure."""


def find_chrome() -> str | None:
    configured = os.environ.get("CHROME_PATH", "").strip()
    for c in ([configured] if configured else []) + _CANDIDATES:
        path = c if os.path.isabs(c) else shutil.which(c)
        if path and os.path.exists(path):
            return path
    return None


def render_html(resume: dict, template: str = "resume_pdf.html", **ctx) -> str:
    return _env.get_template(template).render(r=resume, **ctx)


def render_cover_html(letter: dict, profile: dict, company: str = "", role: str = "", today: str = "") -> str:
    if not today:
        from datetime import date
        today = date.today().strftime("%d %B %Y").lstrip("0")
    return render_html(profile, "cover_pdf.html", letter=letter, company=company, role=role, today=today)


def html_to_pdf(html: str, timeout: int = 60) -> bytes:
    chrome = find_chrome()
    if not chrome:
        raise PdfError("PDF export needs Google Chrome or Chromium (set CHROME_PATH). DOCX download still works.")
    with tempfile.TemporaryDirectory(prefix="jp-pdf-") as tmp:
        src, out = Path(tmp, "resume.html"), Path(tmp, "resume.pdf")
        src.write_text(html, encoding="utf-8")
        cmd = [chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
               f"--user-data-dir={tmp}/profile", "--no-pdf-header-footer", "--print-to-pdf-no-header",
               f"--print-to-pdf={out}", src.as_uri()]
        # containers usually can't give Chromium its sandbox (no user namespaces); the input is our own HTML
        if os.environ.get("CHROME_NO_SANDBOX") == "1" or (hasattr(os, "geteuid") and os.geteuid() == 0):
            cmd.insert(1, "--no-sandbox")
        try:
            subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise PdfError("Chrome took too long to print the PDF.") from exc
        if not out.exists() or out.stat().st_size == 0:
            raise PdfError("Chrome did not produce a PDF.")
        return out.read_bytes()


def page_count(pdf: bytes) -> int:
    return len(PdfReader(io.BytesIO(pdf)).pages)


ATS_TEMPLATE = "resume_ats.html"     # one column in strict reading order, for upload to job portals


def build_pdf(resume: dict, template: str = "resume_pdf.html") -> tuple[bytes, int]:
    """(pdf bytes, number of pages)."""
    pdf = html_to_pdf(render_html(resume, template))
    return pdf, page_count(pdf)


def build_cover_pdf(letter: dict, profile: dict, company: str = "", role: str = "") -> tuple[bytes, int]:
    """Cover letter in the resume's design: (pdf bytes, number of pages)."""
    pdf = html_to_pdf(render_cover_html(letter, profile, company, role))
    return pdf, page_count(pdf)
