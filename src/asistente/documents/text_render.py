"""Documento en Markdown o texto plano a partir de la estructura. Determinista y local.

Las imágenes no se incrustan: quedan como referencia al gráfico generado (su nombre y pie).
"""

from datetime import date

from asistente.documents.docx_render import fecha_es
from asistente.documents.model import Bloque, Documento, Tabla
from asistente.documents.style import plain


def _md_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def _md_table(t: Tabla) -> list[str]:
    head = "| " + " | ".join(_md_cell(c) for c in t.columnas) + " |"
    sep = "| " + " | ".join("---" for _ in t.columnas) + " |"
    rows = ["| " + " | ".join(_md_cell(v) for v in r) + " |" for r in t.filas]
    return [head, sep, *rows]


def _md_block(b: Bloque) -> list[str]:
    if b.tipo == "titulo":
        return [f"{'#' * (b.nivel + 1)} {b.texto or ''}"]
    if b.tipo == "parrafo":
        return [b.texto or ""]
    if b.tipo == "vinetas":
        return [f"- {i}" for i in b.items]
    if b.tipo == "numerada":
        return [f"{n}. {i}" for n, i in enumerate(b.items, 1)]
    if b.tipo == "cita":
        return [f"> {line}" for line in (b.texto or "").splitlines() or [""]]
    if b.tipo == "tabla" and b.tabla:
        return _md_table(b.tabla) + ([f"*{b.pie}*"] if b.pie else [])
    if b.tipo == "imagen" and b.imagen:
        return [f"*[Figura: {b.pie or b.imagen} — archivo {b.imagen}]*"]
    if b.tipo == "salto":
        return ["---"]
    return []


def render_markdown(doc: Documento, autor: str, today: date) -> bytes:
    lines = [f"# {doc.titulo}", ""]
    if doc.subtitulo:
        lines += [f"**{doc.subtitulo}**", ""]
    lines += [f"*{' · '.join(x for x in (autor, fecha_es(today)) if x)}*", ""]
    for block in doc.bloques:
        out = _md_block(block)
        if out:
            lines += [*out, ""]
    if doc.fuentes:
        lines += ["## Fuentes", "", *[f"- {s}" for s in doc.fuentes], ""]
    return "\n".join(lines).rstrip("\n").encode("utf-8") + b"\n"


def _txt_table(t: Tabla) -> list[str]:
    rows = [t.columnas, *t.filas]
    rows = [[plain(c) for c in r] for r in rows]
    widths = [min(40, max(len(r[i]) for r in rows)) for i in range(len(t.columnas))]

    def fmt(r: list[str]) -> str:
        return "  ".join(c[:40].ljust(w) for c, w in zip(r, widths, strict=True)).rstrip()

    return [fmt(rows[0]), "  ".join("-" * w for w in widths), *[fmt(r) for r in rows[1:]]]


def _txt_block(b: Bloque) -> list[str]:
    if b.tipo == "titulo":
        text = plain(b.texto or "")
        return [text.upper() if b.nivel == 1 else text, ("=" if b.nivel == 1 else "-") * len(text)]
    if b.tipo == "parrafo":
        return [plain(b.texto or "")]
    if b.tipo == "vinetas":
        return [f"- {plain(i)}" for i in b.items]
    if b.tipo == "numerada":
        return [f"{n}. {plain(i)}" for n, i in enumerate(b.items, 1)]
    if b.tipo == "cita":
        return [f"    «{plain(b.texto or '')}»"]
    if b.tipo == "tabla" and b.tabla:
        return _txt_table(b.tabla) + ([plain(b.pie)] if b.pie else [])
    if b.tipo == "imagen" and b.imagen:
        return [f"[Figura: {plain(b.pie or b.imagen)} — archivo {b.imagen}]"]
    if b.tipo == "salto":
        return [""]
    return []


def render_text(doc: Documento, autor: str, today: date) -> bytes:
    title = plain(doc.titulo)
    lines = [title, "=" * len(title)]
    if doc.subtitulo:
        lines.append(plain(doc.subtitulo))
    lines += [" · ".join(x for x in (autor, fecha_es(today)) if x), ""]
    for block in doc.bloques:
        out = _txt_block(block)
        if out:
            lines += [*out, ""]
    if doc.fuentes:
        lines += ["Fuentes", "-------", *[f"- {plain(s)}" for s in doc.fuentes], ""]
    return "\n".join(lines).rstrip("\n").encode("utf-8") + b"\n"
