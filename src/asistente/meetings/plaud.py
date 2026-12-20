"""Lectura de grabaciones de Plaud (cuenta 4.0) a través de las herramientas MCP ya cargadas.

Familia 4.0: `list_recordings` (paginado por cursor, más recientes primero), `get_recording`
(inventario de contenidos) y `read_content` (texto por páginas). Las respuestas llegan
envueltas en un bloque `<untrusted-user-data-…>` con JSON dentro.
"""

import json
import re
from collections.abc import AsyncIterator
from typing import Any

from langchain_core.tools import BaseTool

from asistente.connectors.agenda import _text_of

PAGE = 50
MAX_PAGES = 40
MAX_CONTENT_CHARS = 60_000
CONTENT_LIMIT = 16_000  # máximo por página que admite read_content
# Preferencia: el resumen de Plaud; si no hay, la transcripción pulida y luego la cruda.
CONTENT_ORDER = ("SUMMARY", "POLISHED_TRANSCRIPT", "TRANSCRIPT")
# El preámbulo menciona la etiqueta sin atributos; la apertura real lleva `source=…`.
_BLOCK = re.compile(r"<(untrusted-user-data-[0-9a-f]+)\s[^>]*>\n?(.*)\n?</\1>", re.S)


class PlaudError(Exception):
    pass


def unwrap(result: Any) -> dict:
    """JSON del bloque de datos; error si la herramienta devolvió un fallo en texto."""
    text = _text_of(result)
    m = _BLOCK.search(text)
    body = m.group(2) if m else text
    try:
        data = json.loads(body)
    except ValueError:
        raise PlaudError(text.strip()[:300]) from None
    if not isinstance(data, dict):
        raise PlaudError("respuesta de Plaud sin formato reconocido")
    return data


def _items_text(items: list) -> str:
    """Transcripciones en lista de segmentos → «Hablante: texto» por línea."""
    lines = []
    for it in items:
        if isinstance(it, dict):
            who = it.get("speaker") or it.get("speaker_name") or ""
            said = it.get("content") or it.get("text") or ""
            if said:
                lines.append(f"{who}: {said}" if who else str(said))
        elif it:
            lines.append(str(it))
    return "\n".join(lines)


class PlaudReader:
    def __init__(self, tools: dict[str, BaseTool]):
        self._list = tools["list_recordings"]
        self._get = tools["get_recording"]
        self._read = tools["read_content"]

    @classmethod
    def from_manager(cls, manager) -> "PlaudReader | None":
        names = ("list_recordings", "get_recording", "read_content")
        tools = {n: manager.tool(n) for n in names}
        return cls(tools) if all(tools.values()) else None

    async def recordings(self, since_ms: int) -> AsyncIterator[dict]:
        """Grabaciones desde `since_ms` (más recientes primero)."""
        cursor = None
        for _ in range(MAX_PAGES):
            args: dict = {"limit": PAGE}
            if cursor:
                args["cursor"] = cursor
            data = unwrap(await self._list.ainvoke(args))
            for rec in data.get("recordings") or []:
                start = rec.get("start_at_ms") or rec.get("created_at_ms") or 0
                if start < since_ms:
                    return
                yield rec
            cursor = data.get("next_cursor")
            if not cursor:
                return

    async def recording(self, file_id: str) -> dict:
        return unwrap(await self._get.ainvoke({"file_id": file_id}))

    async def content(self, detail: dict) -> tuple[str | None, str]:
        """(tipo, texto) del mejor contenido disponible; (None, "") si aún no hay ninguno."""
        by_type = {
            c.get("content_type"): c
            for c in detail.get("contents") or []
            if c.get("availability") == "available"
        }
        for kind in CONTENT_ORDER:
            c = by_type.get(kind)
            if c is None:
                continue
            content_id = c.get("content_id") or c.get("object_id")
            text = await self._read_all(detail["metadata"]["file_id"], content_id)
            if text.strip():
                return kind, text
        return None, ""

    async def _read_all(self, file_id: str, content_id: str) -> str:
        parts: list[str] = []
        cursor, size = None, 0
        for _ in range(20):
            args: dict = {"file_id": file_id, "content_id": content_id, "limit": CONTENT_LIMIT}
            if cursor:
                args["cursor"] = cursor
            data = unwrap(await self._read.ainvoke(args))
            piece = data.get("text")
            if piece is None and isinstance(data.get("items"), list):
                piece = _items_text(data["items"])
            parts.append(piece or "")
            size += len(piece or "")
            cursor = data.get("next_cursor")
            if not cursor or size >= MAX_CONTENT_CHARS:
                break
        return "\n".join(parts)[:MAX_CONTENT_CHARS]


# --- Resumen de Plaud → campos de la minuta ------------------------------------------------
# Plaud usa varias plantillas (encabezados de nivel 2 a 4, con o sin «:», en el idioma de la
# reunión). Se leen sin modelo: se captura la lista bajo cada encabezado reconocido.
_NEXT = re.compile(
    r"pr[oó]xim[oa]s? (?:pasos|acuerdos|gestiones)|siguientes pasos|acuerdos|compromisos|"
    r"elementos de acci[oó]n|acciones|tareas|next (?:arrangements|steps)|action items|"
    r"to-?do|follow[- ]?ups?",
    re.I,
)
_OPEN = re.compile(
    r"pendientes|sin resolver|por (?:definir|resolver)|outstanding|open (?:issues|questions)",
    re.I,
)
_SKIP = re.compile(r"sugerencias|suggestions", re.I)  # ideas de la IA de Plaud, no acuerdos
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*:?\s*$")
_PARTICIPANTS = re.compile(
    r"(?:participantes|participants|attendees|asistentes)\s*:?\**\s*:?\s*(.+)", re.I
)
_SPEAKER = re.compile(r"^\[?speaker \d+\]?$", re.I)
_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[( |x|X)\]\s*)?(.+)$")


def _kind(title: str) -> str | None:
    if _SKIP.search(title):
        return None
    if _OPEN.search(title):
        return "pendientes"
    if _NEXT.search(title):
        return "compromisos"
    return None


def parse_summary(md: str) -> dict:
    """{"compromisos": [{texto, hecho}], "pendientes": [str], "participantes": [str]}."""
    result: dict = {"compromisos": [], "pendientes": [], "participantes": []}
    capture: tuple[str, int] | None = None  # (tipo, nivel del encabezado)
    for line in md.splitlines():
        h = _HEADING.match(line)
        if h:
            level, title = len(h.group(1)), h.group(2).strip("*_ ")
            if capture and level <= capture[1]:
                capture = None
            kind = _kind(title)
            if kind:
                capture = (kind, level)
            elif capture and _SKIP.search(title):
                capture = None
            continue
        if not result["participantes"] and line.lstrip("> ").startswith("**"):
            m = _PARTICIPANTS.match(line.lstrip("> *"))
            if m:
                raw = m.group(1).strip()
                # «[Ana] [Speaker 2]» o «Ana, Luis y Daniel»
                names = re.findall(r"\[([^\]]+)\]", raw)
                rest = re.sub(r"\[[^\]]*\]", ",", raw)
                names += re.split(r",\s*|\s+y\s+|\s+and\s+", rest)
                names = [n.strip(" .*") for n in names]
                result["participantes"] = [n for n in names if n and not _SPEAKER.match(n)]
                continue
        if capture is None:
            continue
        m = _ITEM.match(line)
        if not m:
            continue
        text = m.group(2).strip()
        if capture[0] == "compromisos":
            done = (m.group(1) or "").lower() == "x"
            result["compromisos"].append({"texto": text, "hecho": done})
        else:
            result["pendientes"].append(text)
    return result
