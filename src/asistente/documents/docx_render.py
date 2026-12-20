"""Documento Word a partir de la estructura (python-docx). Determinista y local."""

import io
from datetime import date

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_PARAGRAPH_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

from asistente.documents.model import Bloque, Documento, Tabla
from asistente.documents.style import Style, runs

MESES = [
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
]


def fecha_es(d: date) -> str:
    return f"{d.day} de {MESES[d.month - 1]} de {d.year}"


def _rgb(hex_color: str) -> RGBColor:
    return RGBColor.from_string(hex_color.upper())


def _shade(cell, hex_color: str) -> None:
    props = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_color)
    props.append(shd)


def _add_runs(paragraph, text: str, size: float | None = None, color: str | None = None):
    for chunk, bold, italic in runs(text):
        run = paragraph.add_run(chunk)
        run.bold = bold or None
        run.italic = italic or None
        if size:
            run.font.size = Pt(size)
        if color:
            run.font.color.rgb = _rgb(color)
    return paragraph


def _page_number(paragraph) -> None:
    run = paragraph.add_run()
    for kind, text in (("begin", None), (None, "PAGE"), ("end", None)):
        if kind:
            el = OxmlElement("w:fldChar")
            el.set(qn("w:fldCharType"), kind)
        else:
            el = OxmlElement("w:instrText")
            el.set(qn("xml:space"), "preserve")
            el.text = text
        run._r.append(el)


def _setup(doc, style: Style) -> None:
    normal = doc.styles["Normal"]
    normal.font.name = style.fuente_cuerpo
    normal.font.size = Pt(11)
    normal.font.color.rgb = _rgb(style.texto)
    # Fuente también para el texto de Asia oriental (si no, Word usa otra en algunos equipos).
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), style.fuente_cuerpo)
    for name, size in (("Title", 26), ("Heading 1", 16), ("Heading 2", 13), ("Heading 3", 11.5)):
        st = doc.styles[name]
        st.font.name = style.fuente_titulos
        st.font.size = Pt(size)
        st.font.color.rgb = _rgb(style.primario)
        st.font.bold = True
    section = doc.sections[0]
    section.orientation = WD_ORIENT.PORTRAIT
    section.left_margin = section.right_margin = Inches(1)
    section.top_margin = section.bottom_margin = Inches(0.9)


def _footer(doc, documento: Documento, style: Style) -> None:
    footer = doc.sections[0].footer.paragraphs[0]
    footer.text = ""
    footer.alignment = WD_PARAGRAPH_ALIGNMENT.RIGHT
    run = footer.add_run(f"{style.pie} · {documento.titulo[:80]} · ")
    run.font.size = Pt(8)
    run.font.color.rgb = _rgb(style.suave)
    _page_number(footer)


def _table(doc, tabla: Tabla, style: Style, pie: str | None) -> None:
    table = doc.add_table(rows=1, cols=len(tabla.columnas))
    table.style = doc.styles["Table Grid"]
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    size = 10 if len(tabla.columnas) <= 5 else 8.5
    for cell, name in zip(table.rows[0].cells, tabla.columnas, strict=True):
        cell.text = ""
        p = cell.paragraphs[0]
        r = p.add_run(name)
        r.bold = True
        r.font.size = Pt(size)
        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        _shade(cell, style.tabla_cabecera)
    # La fila de cabecera se repite en cada página.
    tr_pr = table.rows[0]._tr.get_or_add_trPr()
    header = OxmlElement("w:tblHeader")
    header.set(qn("w:val"), "true")
    tr_pr.append(header)
    for i, row in enumerate(tabla.filas):
        cells = table.add_row().cells
        for cell, value in zip(cells, row, strict=True):
            cell.text = ""
            _add_runs(cell.paragraphs[0], value, size=size)
            if i % 2 == 1:
                _shade(cell, style.tabla_cebra)
    if pie:
        _caption(doc, pie, style)
    else:
        doc.add_paragraph()


def _caption(doc, text: str, style: Style) -> None:
    p = _add_runs(doc.add_paragraph(), text, size=9, color=style.suave)
    for run in p.runs:
        run.italic = True


def _block(doc, b: Bloque, style: Style, images: dict[str, bytes]) -> None:
    if b.tipo == "titulo":
        _add_runs(doc.add_heading(level=b.nivel), b.texto or "")
    elif b.tipo == "parrafo":
        _add_runs(doc.add_paragraph(), b.texto or "")
    elif b.tipo in ("vinetas", "numerada"):
        list_style = "List Bullet" if b.tipo == "vinetas" else "List Number"
        for item in b.items:
            _add_runs(doc.add_paragraph(style=list_style), item)
    elif b.tipo == "cita":
        p = _add_runs(doc.add_paragraph(style="Quote"), b.texto or "")
        p.paragraph_format.left_indent = Inches(0.4)
    elif b.tipo == "tabla" and b.tabla:
        _table(doc, b.tabla, style, b.pie)
    elif b.tipo == "imagen" and b.imagen:
        data = images.get(b.imagen)
        if data is None:
            _add_runs(doc.add_paragraph(), f"[Imagen no disponible: {b.imagen}]", color=style.suave)
            return
        doc.add_picture(io.BytesIO(data), width=Inches(6.2))
        doc.paragraphs[-1].alignment = WD_PARAGRAPH_ALIGNMENT.CENTER
        if b.pie:
            _caption(doc, b.pie, style)


def render_docx(
    documento: Documento, style: Style, images: dict[str, bytes], today: date, autor: str
) -> bytes:
    doc = Document(str(style.base_docx)) if style.base_docx else Document()
    _setup(doc, style)
    _footer(doc, documento, style)
    core = doc.core_properties
    core.title = documento.titulo
    core.author = autor
    core.comments = "Generado por el asistente"

    title = doc.add_paragraph(style="Title")
    _add_runs(title, documento.titulo)
    if documento.subtitulo:
        _add_runs(doc.add_paragraph(), documento.subtitulo, size=13, color=style.acento)
    meta = doc.add_paragraph()
    _add_runs(meta, f"{autor} · {fecha_es(today)}", size=10, color=style.suave)

    new_page = False
    for block in documento.bloques:
        if block.tipo == "salto":
            new_page = True  # el siguiente bloque empieza página (sin páginas en blanco)
            continue
        if new_page and block.tipo in ("tabla", "imagen"):
            doc.add_paragraph().paragraph_format.page_break_before = True
            new_page = False
        before = len(doc.paragraphs)
        _block(doc, block, style, images)
        if new_page and len(doc.paragraphs) > before:
            doc.paragraphs[before].paragraph_format.page_break_before = True
            new_page = False

    if documento.fuentes:
        doc.add_heading("Fuentes", level=2)
        for source in documento.fuentes:
            _add_runs(doc.add_paragraph(style="List Bullet"), source, size=9.5)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
