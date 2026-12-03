"""Read a master resume from an uploaded .txt/.md/.docx/.pdf file."""
from __future__ import annotations

import io

MAX_UPLOAD_BYTES = 5 * 1024 * 1024


class ResumeReadError(Exception):
    pass


def extract_text(filename: str, data: bytes) -> str:
    if len(data) > MAX_UPLOAD_BYTES:
        raise ResumeReadError("File is larger than 5 MB.")
    name = (filename or "").lower()
    try:
        if name.endswith((".txt", ".md")):
            return data.decode("utf-8", errors="replace").strip()
        if name.endswith(".docx"):
            from docx import Document

            doc = Document(io.BytesIO(data))
            lines = [p.text for p in doc.paragraphs]
            for table in doc.tables:
                for row in table.rows:
                    lines.append(" | ".join(c.text.strip() for c in row.cells))
            return "\n".join(lines).strip()
        if name.endswith(".pdf"):
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            if len(reader.pages) > 15:
                raise ResumeReadError("PDF has more than 15 pages.")
            return "\n".join((page.extract_text() or "") for page in reader.pages).strip()
    except ResumeReadError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ResumeReadError(f"Could not read that file ({type(exc).__name__}).") from exc
    raise ResumeReadError("Unsupported file type. Use .docx, .pdf, .txt or .md, or paste the text.")
