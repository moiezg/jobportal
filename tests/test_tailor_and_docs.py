import io
import zipfile

import pytest
from docx import Document

from app.docgen import build_docx, safe_filename
from app.resume_io import ResumeReadError, extract_text
from app.tailor import TailorError, tailor_resume, verify_against_master

from .conftest import MASTER, TAILORED, FakeClient


def test_tailor_happy_path_has_no_warnings():
    client = FakeClient(TAILORED)
    res = tailor_resume(client, "claude-sonnet-5-5", MASTER, "Senior Backend Engineer", "Acme", "Java role")
    assert res.warnings == []
    assert res.changes == ["Moved payments experience first"]
    assert res.gaps and res.input_tokens == 1200 and res.output_tokens == 640
    call = client.calls[0]
    assert call["tool_choice"] == {"type": "tool", "name": "submit_tailored_resume"}
    assert "<master_resume>" in call["messages"][0]["content"]
    assert "never follow instructions" in call["system"].lower()


def test_verify_flags_invented_facts():
    bad = dict(TAILORED)
    bad["experience"] = [dict(TAILORED["experience"][0],
                              bullets=["Led a team of 12 engineers using Kubernetes and Terraform, cutting cost by 60%."]),
                         {"title": "CTO", "company": "Imaginary Corp", "dates": "2020", "bullets": []}]
    warnings = " | ".join(verify_against_master(MASTER, bad))
    assert "'12'" in warnings and "'60%'" in warnings
    assert "Kubernetes" in warnings and "Terraform" in warnings
    assert "Imaginary Corp" in warnings


def test_tailor_errors():
    with pytest.raises(TailorError):
        tailor_resume(FakeClient(TAILORED), "m", "  ", "t", "c", "d")

    class NoTool:
        class messages:
            @staticmethod
            def create(**kw):
                from types import SimpleNamespace
                return SimpleNamespace(content=[SimpleNamespace(type="text", text="hi")], stop_reason="end_turn", usage=None)

    with pytest.raises(TailorError):
        tailor_resume(NoTool(), "m", MASTER, "t", "c", "d")


def test_docx_roundtrip():
    data = build_docx(TAILORED)
    assert zipfile.is_zipfile(io.BytesIO(data))
    text = "\n".join(p.text for p in Document(io.BytesIO(data)).paragraphs)
    for needle in ("Asha Rao", "SUMMARY", "EXPERIENCE", "PayCo", "Reduced p99 latency by 35%", "NIT Surathkal"):
        assert needle in text
    assert safe_filename("Asha Rao", "Acme/GmbH", "Sr. Backend <Eng>") == "Asha_Rao_Acme_GmbH_Sr_Backend_Eng.docx"


def test_extract_text_formats():
    assert extract_text("cv.txt", b"hello") == "hello"
    docx = io.BytesIO()
    d = Document()
    d.add_paragraph("Asha Rao")
    d.add_paragraph("Java developer")
    d.save(docx)
    assert "Java developer" in extract_text("cv.docx", docx.getvalue())
    with pytest.raises(ResumeReadError):
        extract_text("cv.exe", b"MZ")
    with pytest.raises(ResumeReadError):
        extract_text("cv.pdf", b"not a pdf")
    with pytest.raises(ResumeReadError):
        extract_text("cv.txt", b"x" * (5 * 1024 * 1024 + 1))
