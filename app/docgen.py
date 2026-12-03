"""Render a tailored resume (dict) to an ATS-friendly DOCX and to plain text."""
from __future__ import annotations

import io
import re

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt

FONT = "Calibri"


def _run(p, text: str, bold: bool = False, size: float = 10.5, italic: bool = False):
    r = p.add_run(text)
    r.bold = bold
    r.italic = italic
    r.font.size = Pt(size)
    r.font.name = FONT
    r._element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
    return r


def _spacing(p, before: float = 0, after: float = 2) -> None:
    p.paragraph_format.space_before = Pt(before)
    p.paragraph_format.space_after = Pt(after)


def _heading(doc: Document, text: str) -> None:
    p = doc.add_paragraph()
    _spacing(p, before=8, after=3)
    _run(p, text.upper(), bold=True, size=11)
    pPr = p._p.get_or_add_pPr()
    border = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    for k, v in (("w:val", "single"), ("w:sz", "6"), ("w:space", "1"), ("w:color", "808080")):
        bottom.set(qn(k), v)
    border.append(bottom)
    pPr.append(border)


def _bullet(doc: Document, text: str) -> None:
    p = doc.add_paragraph(style="List Bullet")
    _spacing(p, after=1)
    p.paragraph_format.left_indent = Inches(0.25)
    _run(p, text)


def build_docx(resume: dict) -> bytes:
    doc = Document()
    sec = doc.sections[0]
    sec.left_margin = sec.right_margin = Inches(0.75)
    sec.top_margin = sec.bottom_margin = Inches(0.7)
    doc.styles["Normal"].font.name = FONT
    doc.styles["Normal"].font.size = Pt(10.5)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _spacing(p, after=0)
    _run(p, resume.get("name") or "Your Name", bold=True, size=18)
    if resume.get("headline"):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _spacing(p, after=0)
        _run(p, resume["headline"], size=11.5)
    if resume.get("contact"):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _spacing(p, after=2)
        _run(p, "  |  ".join(str(c) for c in resume["contact"]), size=10)

    if resume.get("summary"):
        _heading(doc, "Summary")
        p = doc.add_paragraph()
        _spacing(p)
        _run(p, resume["summary"])

    if resume.get("skills"):
        _heading(doc, "Skills")
        for s in resume["skills"]:
            p = doc.add_paragraph()
            _spacing(p, after=1)
            _run(p, f"{s.get('category', '')}: ", bold=True)
            _run(p, ", ".join(str(i) for i in s.get("items") or []))

    if resume.get("experience"):
        _heading(doc, "Experience")
        for e in resume["experience"]:
            p = doc.add_paragraph()
            _spacing(p, before=4, after=1)
            _run(p, e.get("title", ""), bold=True)
            line = ", ".join(x for x in (e.get("company"), e.get("location")) if x)
            if line:
                _run(p, f" - {line}")
            if e.get("dates"):
                _run(p, f"  ({e['dates']})", italic=True)
            for b in e.get("bullets") or []:
                _bullet(doc, str(b))

    if resume.get("projects"):
        _heading(doc, "Projects")
        for pr in resume["projects"]:
            p = doc.add_paragraph()
            _spacing(p, before=3, after=1)
            _run(p, pr.get("name", ""), bold=True)
            for b in pr.get("bullets") or []:
                _bullet(doc, str(b))

    if resume.get("education"):
        _heading(doc, "Education")
        for ed in resume["education"]:
            p = doc.add_paragraph()
            _spacing(p, after=1)
            _run(p, ed.get("degree", ""), bold=True)
            if ed.get("institution"):
                _run(p, f" - {ed['institution']}")
            if ed.get("dates"):
                _run(p, f"  ({ed['dates']})", italic=True)
            if ed.get("details"):
                p2 = doc.add_paragraph()
                _spacing(p2, after=1)
                _run(p2, ed["details"])

    if resume.get("certifications"):
        _heading(doc, "Certifications")
        for c in resume["certifications"]:
            _bullet(doc, str(c))

    if resume.get("key_achievements"):
        _heading(doc, "Key Achievements")
        for a in resume["key_achievements"]:
            if isinstance(a, dict):
                _bullet(doc, f"{a.get('title')}: {a.get('text')}" if a.get("title") else str(a.get("text", "")))

    if resume.get("publications"):
        _heading(doc, "Publications")
        for c in resume["publications"]:
            _bullet(doc, str(c))

    if resume.get("languages"):
        _heading(doc, "Languages")
        p = doc.add_paragraph()
        _run(p, " · ".join(str(x) for x in resume["languages"]))

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def build_cover_docx(letter: dict, name: str = "", contact: list[str] | None = None,
                     company: str = "", role: str = "") -> bytes:
    doc = Document()
    sec = doc.sections[0]
    sec.left_margin = sec.right_margin = Inches(1)
    sec.top_margin = sec.bottom_margin = Inches(0.9)
    doc.styles["Normal"].font.name = FONT
    doc.styles["Normal"].font.size = Pt(11)
    if name:
        p = doc.add_paragraph()
        _spacing(p, after=0)
        _run(p, name, bold=True, size=16)
    if contact:
        p = doc.add_paragraph()
        _spacing(p, after=10)
        _run(p, " | ".join(contact), size=9.5)
    if company or role:
        p = doc.add_paragraph()
        _spacing(p, after=10)
        _run(p, " - ".join(x for x in (role, company) if x), italic=True)
    for text in [letter.get("greeting", ""), *letter.get("paragraphs", [])]:
        if text:
            p = doc.add_paragraph()
            _spacing(p, after=8)
            _run(p, text, size=11)
    p = doc.add_paragraph()
    _spacing(p, before=4, after=0)
    _run(p, letter.get("closing") or "Kind regards,", size=11)
    if name:
        p = doc.add_paragraph()
        _run(p, name, size=11)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def safe_filename(*parts: str, ext: str = "docx") -> str:
    name = "_".join(re.sub(r"[^A-Za-z0-9]+", "_", p).strip("_") for p in parts if p)
    return f"{name[:80] or 'resume'}.{ext}"
