"""Fragmentación de documentos para la búsqueda semántica (7.6, H4c).

Fragmentos de ~1500 caracteres con solapamiento, cortados en límites de párrafo u oración.
Cada fragmento recuerda su ubicación: página (marcas `[Página N]` de los PDF), hoja
(`[Hoja X]` de los Excel) o la última sección (`## Título` de los Word y Markdown).
"""

import re
from dataclasses import dataclass

CHUNK_CHARS = 1500
OVERLAP_CHARS = 200
MIN_CHARS = 40

MARK = re.compile(r"^\[(Página|Hoja) ([^\]]+)\]\s*$")
HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$")


@dataclass
class Chunk:
    texto: str
    ubicacion: str | None  # "página 12", "hoja Presupuesto", "sección Objetivos"


def _blocks(text: str):
    """(ubicación, párrafo) en orden, siguiendo marcas de página/hoja y títulos."""
    page = heading = None
    para: list[str] = []

    def where() -> str | None:
        parts = [p for p in (page, f"sección {heading}" if heading else None) if p]
        return ", ".join(parts) or None

    for line in text.splitlines():
        m = MARK.match(line.strip())
        if m:
            if para:
                yield where(), "\n".join(para)
                para = []
            page = f"{m.group(1).lower()} {m.group(2)}"
            heading = None
            continue
        h = HEADING.match(line.strip())
        if h:
            if para:
                yield where(), "\n".join(para)
                para = []
            heading = h.group(1)[:80]
            para.append(line.strip())
            continue
        if not line.strip():
            if para:
                yield where(), "\n".join(para)
                para = []
            continue
        para.append(line.rstrip())
    if para:
        yield where(), "\n".join(para)


def _split_long(text: str, size: int) -> list[str]:
    """Corta un párrafo enorme por oraciones (o a la fuerza si no hay puntos)."""
    sentences = re.split(r"(?<=[.!?;:])\s+", text)
    out, cur = [], ""
    for s in sentences:
        while len(s) > size:
            if cur:
                out.append(cur)
                cur = ""
            out.append(s[:size])
            s = s[size:]
        if len(cur) + len(s) + 1 > size and cur:
            out.append(cur)
            cur = s
        else:
            cur = f"{cur} {s}".strip()
    if cur:
        out.append(cur)
    return out


def chunk_text(text: str, size: int = CHUNK_CHARS, overlap: int = OVERLAP_CHARS) -> list[Chunk]:
    chunks: list[Chunk] = []
    cur: list[str] = []  # párrafos del fragmento en curso (puede empezar con el solapamiento)
    cur_len = 0
    fresh = False  # True si hay texto nuevo, no solo el solapamiento
    cur_where: str | None = None

    def flush(keep_tail: bool, final: bool = False) -> None:
        nonlocal cur, cur_len, fresh
        body = "\n\n".join(cur).strip()
        # Fragmentos mínimos se descartan, salvo que el documento entero sea así de corto.
        if fresh and body and (len(body) >= MIN_CHARS or (final and not chunks)):
            chunks.append(Chunk(body, cur_where))
        tail = body[-overlap:] if keep_tail and overlap and body else ""
        cur, cur_len, fresh = ([tail] if tail else []), len(tail), False

    for where, para in _blocks(text):
        for piece in _split_long(para, size) if len(para) > size else [para]:
            if where != cur_where:
                # Otra página u hoja: se cierra el fragmento y no se arrastra solapamiento.
                flush(keep_tail=False)
                cur_where = where
            elif cur_len + len(piece) > size and fresh:
                flush(keep_tail=True)
            cur.append(piece)
            cur_len += len(piece) + 2
            fresh = True
    flush(keep_tail=False, final=True)
    return chunks
