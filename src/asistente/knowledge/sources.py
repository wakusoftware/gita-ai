"""Fuentes del índice documental (H4c). Cada fuente produce `Document` con una versión
que cambia cuando cambia el contenido, para indexar solo lo nuevo o modificado.

- conocimiento: archivos de `data/conocimiento/` (pdf, docx, xlsx, md, txt, csv).
- correo: Carbonio, bandeja de entrada y enviados de los últimos N días.
- tars: carpeta tars de Carbonio Files y subcarpetas (nunca fuera de ella).
- monday: nombres, textos y actualizaciones de los elementos de los tableros configurados.
  Se indexa para encontrar; el estado y las fechas se consultan siempre en vivo.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from asistente.carbonio.mail import _body, _header
from asistente.carbonio.text import SUPPORTED, extract_text
from asistente.knowledge.index import Document

log = logging.getLogger(__name__)

MAX_DOC_CHARS = 2_000_000
# Subirlo cuando cambie la extracción o la fragmentación: fuerza a reindexar los archivos.
EXTRACTION_VERSION = 2  # tope de seguridad por documento
MAIL_PAGE = 100
MAIL_BODY_MAX = 20_000


# --- conocimiento (carpeta local) --------------------------------------------------


def local_files(root: Path) -> dict[str, Path]:
    if not root.exists():
        return {}
    out = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name.startswith((".", "~$")):
            continue
        if path.suffix.lower().lstrip(".") in SUPPORTED:
            out[str(path.relative_to(root))] = path
    return out


def local_version(path: Path) -> str:
    st = path.stat()
    return f"{int(st.st_mtime)}:{st.st_size}:x{EXTRACTION_VERSION}"


async def local_document(root: Path, rel: str) -> Document:
    path = root / rel
    data = await asyncio.to_thread(path.read_bytes)
    text = await asyncio.to_thread(extract_text, data, "", path.name, MAX_DOC_CHARS)
    mtime = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    return Document(
        fuente="conocimiento",
        doc_id=rel,
        titulo=path.stem,
        texto=text,
        version=local_version(path),
        fecha=mtime.date().isoformat(),
        ref=f"data/conocimiento/{rel}",
    )


# --- correo (Carbonio) ----------------------------------------------------------------


async def recent_mail(mail, days: int, known: set[str]) -> AsyncIterator[Document | str]:
    """Correos de entrada y enviados de los últimos `days` días, del más nuevo al más viejo.

    Devuelve `Document` para los nuevos y solo el id (str) para los ya indexados (los correos
    no cambian), así el indexador sabe cuáles siguen vigentes.
    """
    cutoff = datetime.now(UTC) - timedelta(days=days)
    offset = 0
    while True:
        resp = await mail._c.soap(
            "SearchRequest",
            {
                "query": "in:inbox OR in:sent",
                "types": "message",
                "limit": MAIL_PAGE,
                "offset": offset,
                "sortBy": "dateDesc",
            },
        )
        msgs = resp.get("m") or []
        for m in msgs:
            when = datetime.fromtimestamp(int(m.get("d", 0)) / 1000, UTC)
            if when < cutoff:
                return
            mid = str(m.get("id"))
            if mid in known:
                yield mid
                continue
            yield await _mail_document(mail, m)
        if not resp.get("more") or not msgs:
            return
        offset += len(msgs)


async def _mail_document(mail, summary: dict) -> Document:
    full = await mail._c.soap(
        "GetMsgRequest",
        {"m": {"id": summary["id"], "html": 0, "max": MAIL_BODY_MAX, "needExp": 1}},
    )
    m = (full.get("m") or [summary])[0]
    head = _header(m)
    body, attachments = _body({"mp": m.get("mp") or []})
    lines = [
        f"Asunto: {head['asunto']}",
        f"De: {', '.join(head.get('de', []))}",
        f"Para: {', '.join(head.get('para', []))}",
    ]
    if head.get("cc"):
        lines.append(f"CC: {', '.join(head['cc'])}")
    lines.append(f"Fecha: {head['fecha']}")
    if attachments:
        lines.append(f"Adjuntos: {', '.join(attachments)}")
    return Document(
        fuente="correo",
        doc_id=str(head["id"]),
        titulo=head["asunto"] or "(sin asunto)",
        texto="\n".join(lines) + "\n\n" + body,
        version=str(head["id"]),
        fecha=(head["fecha"] or "")[:10] or None,
        ref=str(head["id"]),
        extra={"conversacion": head.get("conversacion")},
    )


# --- tars (Carbonio Files) ------------------------------------------------------------


async def tars_files(files) -> AsyncIterator[dict]:
    """Recorre la carpeta tars (y subcarpetas) usando el acceso acotado de ScopedFiles."""
    pending = [(files.root_id, "")]
    seen = set()
    while pending:
        folder_id, prefix = pending.pop()
        if folder_id in seen:
            continue
        seen.add(folder_id)
        for node in await files.list_folder(folder_id):
            path = f"{prefix}/{node['nombre']}" if prefix else node["nombre"]
            if node.get("tipo") == "Folder":
                pending.append((node["id"], path))
            elif (node.get("nombre") or "").rsplit(".", 1)[-1].lower() in SUPPORTED:
                yield {**node, "ruta": path}


def tars_version(node: dict) -> str:
    return (
        f"{node.get('updated_at')}:{node.get('version')}:{node.get('size')}:x{EXTRACTION_VERSION}"
    )


async def tars_document(files, node: dict) -> Document:
    await files.ensure_inside(node["id"])
    content, mime = await files._c.download(node["id"])
    text = await asyncio.to_thread(
        extract_text, content, node.get("mime_type") or mime, node["nombre"], MAX_DOC_CHARS
    )
    return Document(
        fuente="tars",
        doc_id=node["id"],
        titulo=node["ruta"],
        texto=text,
        version=tars_version(node),
        fecha=_iso_date(node.get("updated_at")),
        ref=node["id"],
    )


def _iso_date(value) -> str | None:
    """updated_at de Files puede venir en milisegundos o como texto ISO."""
    if value is None:
        return None
    if isinstance(value, int | float) or str(value).isdigit():
        return datetime.fromtimestamp(int(value) / 1000, UTC).date().isoformat()
    return str(value)[:10]


# --- Monday (solo lectura) ------------------------------------------------------------

MONDAY_URL = "https://api.monday.com/v2"
ITEMS_QUERY = """
query($board: [ID!], $cursor: String) {
  boards(ids: $board) {
    name
    items_page(limit: 100, cursor: $cursor) {
      cursor
      items {
        id name url updated_at
        group { title }
        column_values { id type text }
        updates(limit: 10) { text_body created_at creator { name } }
      }
    }
  }
}
"""
NEXT_QUERY = """
query($cursor: String!) {
  next_items_page(limit: 100, cursor: $cursor) {
    cursor
    items {
      id name url updated_at
      group { title }
      column_values { id type text }
      updates(limit: 10) { text_body created_at creator { name } }
    }
  }
}
"""
TEXT_TYPES = {"text", "long_text"}


class MondayReader:
    """Lector GraphQL de solo lectura: solo consultas, solo los tableros configurados."""

    def __init__(self, token: str, transport: httpx.AsyncBaseTransport | None = None):
        self._http = httpx.AsyncClient(
            headers={"Authorization": token, "API-Version": "2025-10"},
            timeout=60,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _query(self, query: str, variables: dict) -> dict:
        assert query.lstrip().startswith("query"), "solo lectura"
        for attempt in range(3):
            r = await self._http.post(MONDAY_URL, json={"query": query, "variables": variables})
            if r.status_code == 429 or r.status_code >= 500:
                await asyncio.sleep(2 * (attempt + 1))
                continue
            r.raise_for_status()
            data = r.json()
            if data.get("errors"):
                raise RuntimeError(f"Monday: {data['errors'][0].get('message')}")
            return data["data"]
        raise RuntimeError("Monday no responde.")

    async def items(self, board_id: int) -> tuple[str, list[dict]]:
        data = await self._query(ITEMS_QUERY, {"board": [str(board_id)], "cursor": None})
        boards = data.get("boards") or []
        if not boards:
            return "", []
        name = boards[0]["name"]
        page = boards[0]["items_page"]
        items = list(page["items"])
        cursor = page.get("cursor")
        while cursor:
            nxt = (await self._query(NEXT_QUERY, {"cursor": cursor}))["next_items_page"]
            items += nxt["items"]
            cursor = nxt.get("cursor")
        return name, items


def monday_document(board, board_name: str, item: dict) -> Document:
    lines = [f"Tablero: {board_name}", f"Elemento: {item['name']}"]
    if item.get("group"):
        lines.append(f"Grupo: {item['group']['title']}")
    for col in item.get("column_values") or []:
        # Solo textos libres: el estado, las fechas y el avance se consultan en vivo.
        if col.get("type") in TEXT_TYPES and (col.get("text") or "").strip():
            label = board.columns.get(col["id"], col["id"]).split(" (")[0]
            lines.append(f"{label}: {col['text'].strip()}")
    updates = item.get("updates") or []
    if updates:
        lines.append("\nActualizaciones:")
        for u in updates:
            who = (u.get("creator") or {}).get("name") or "?"
            when = (u.get("created_at") or "")[:10]
            text = (u.get("text_body") or "").strip()
            if text:
                lines.append(f"- {when} {who}: {text}")
    return Document(
        fuente="monday",
        doc_id=str(item["id"]),
        titulo=f"{board_name} · {item['name']}",
        texto="\n".join(lines),
        version=item.get("updated_at") or "",
        fecha=(item.get("updated_at") or "")[:10] or None,
        enlace=item.get("url"),
        ref=str(item["id"]),
        extra={"tablero": board.id},
    )
