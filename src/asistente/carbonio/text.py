"""Extracción de texto de documentos (nunca se ejecuta nada del archivo)."""

import csv
import io
import re

MAX_CHARS = 60_000
TEXT_TYPES = ("text/", "application/json", "application/xml", "application/csv")


SUPPORTED = ("txt", "md", "csv", "json", "xml", "pdf", "docx", "xlsx")


def extract_text(
    content: bytes, mime: str, name: str = "", max_chars: int | None = MAX_CHARS
) -> str:
    """Texto del documento; `max_chars=None` lo devuelve completo (indexación, H4c)."""
    mime = (mime or "").split(";")[0].strip().lower()
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if mime.startswith(TEXT_TYPES) or ext in ("txt", "md", "csv", "json", "xml"):
        text = content.decode("utf-8", errors="replace")
    elif mime == "application/pdf" or ext == "pdf":
        text = _pdf(content)
    elif "wordprocessingml" in mime or ext == "docx":
        text = _docx(content)
    elif "spreadsheetml" in mime or ext == "xlsx":
        text = _xlsx(content)
    else:
        raise ValueError(f"No sé leer archivos de tipo {mime or ext or 'desconocido'}.")
    return _cap(text, max_chars)


def _cap(text: str, max_chars: int | None = MAX_CHARS) -> str:
    if max_chars is None or len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n[… recortado: {len(text) - max_chars} caracteres más]"


def _pdf(content: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(content))
    return "\n\n".join(
        f"[Página {i}]\n{_spaces(page.extract_text() or '')}"
        for i, page in enumerate(reader.pages, 1)
    )


def _spaces(text: str) -> str:
    """Algunos PDF separan las palabras con tabuladores o espacios dobles."""
    return "\n".join(re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in text.splitlines())


def _docx(content: bytes) -> str:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(io.BytesIO(content))
    parts = []
    # En el orden real del documento: cada tabla queda bajo su sección (H4c).
    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(child, doc)
            style = (p.style.name if p.style is not None else "") or ""
            # Los títulos se marcan como Markdown: sirven para citar la sección.
            if p.text.strip() and style.lower().startswith(
                ("heading", "título", "titulo", "title")
            ):
                parts.append(f"## {p.text.strip()}")
            else:
                parts.append(p.text)
        elif tag == "tbl":
            parts.append("")
            for row in Table(child, doc).rows:
                cells = [" ".join(c.text.split()) for c in row.cells]
                # Celdas combinadas se repiten en python-docx: se quitan duplicados seguidos.
                dedup = [c for i, c in enumerate(cells) if i == 0 or c != cells[i - 1]]
                parts.append("| " + " | ".join(dedup) + " |")
            parts.append("")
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
