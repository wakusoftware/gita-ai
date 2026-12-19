"""Extracción de texto de documentos (nunca se ejecuta nada del archivo)."""

import csv
import io

MAX_CHARS = 60_000
TEXT_TYPES = ("text/", "application/json", "application/xml", "application/csv")


def extract_text(content: bytes, mime: str, name: str = "") -> str:
    mime = (mime or "").split(";")[0].strip().lower()
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if mime.startswith(TEXT_TYPES) or ext in ("txt", "md", "csv", "json", "xml"):
        return _cap(content.decode("utf-8", errors="replace"))
    if mime == "application/pdf" or ext == "pdf":
        return _cap(_pdf(content))
    if "wordprocessingml" in mime or ext == "docx":
        return _cap(_docx(content))
    if "spreadsheetml" in mime or ext == "xlsx":
        return _cap(_xlsx(content))
    raise ValueError(f"No sé leer archivos de tipo {mime or ext or 'desconocido'}.")


def _cap(text: str) -> str:
    if len(text) <= MAX_CHARS:
        return text
    return text[:MAX_CHARS] + f"\n[… recortado: {len(text) - MAX_CHARS} caracteres más]"


def _pdf(content: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(content))
    return "\n\n".join(
        f"[Página {i}]\n{page.extract_text() or ''}" for i, page in enumerate(reader.pages, 1)
    )


def _docx(content: bytes) -> str:
    from docx import Document

    doc = Document(io.BytesIO(content))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        parts += [" | ".join(c.text for c in row.cells) for row in table.rows]
    return "\n".join(parts)


def _xlsx(content: bytes) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        buf = io.StringIO()
        writer = csv.writer(buf)
        for row in ws.iter_rows(values_only=True):
            writer.writerow(["" if v is None else v for v in row])
        out.append(f"[Hoja {ws.title}]\n{buf.getvalue()}")
    return "\n\n".join(out)
