"""Pendientes de Monday en una sola llamada (`asignaciones_pendientes`).

Para "¿qué tengo hoy?" el modelo exploraba Monday en varias rondas (tipos de columna,
información del tablero, páginas de elementos): 10 a 15 s por pregunta. Esta herramienta
lee por GraphQL de **solo lectura** el tablero Asignaciones y los de proyectos, aplica la
regla de pendiente de `config/monday_boards.yaml` y devuelve lo ya clasificado.
"""

import asyncio
import json
import unicodedata
from datetime import date, datetime
from zoneinfo import ZoneInfo

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from asistente.connectors.monday_boards import Board
from asistente.knowledge.sources import MondayReader

TOOL_NAME = "asignaciones_pendientes"
PROJECT_KEYS = ("proyectos_gita", "proyectos_gsi")
DONE = {"completada", "completado", "terminado", "terminada", "cerrado", "cerrada", "hecho", "done"}
MAX_ITEMS = 40  # por lista, para no inflar el contexto

ITEMS_QUERY = """
query($board: [ID!], $cursor: String) {
  boards(ids: $board) {
    name
    items_page(limit: 500, cursor: $cursor) {
      cursor
      items { id name url column_values { id type text } }
    }
  }
}
"""
NEXT_QUERY = """
query($cursor: String!) {
  next_items_page(limit: 500, cursor: $cursor) {
    cursor
    items { id name url column_values { id type text } }
  }
}
"""
ME_QUERY = "query { me { id name } }"


class PendingArgs(BaseModel):
    desde: str | None = Field(
        default=None, description="Inicio del período, AAAA-MM-DD (por omisión, hoy)"
    )
    hasta: str | None = Field(
        default=None, description="Fin del período, AAAA-MM-DD (por omisión, igual a desde)"
    )


def _fold(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in nfkd if not unicodedata.combining(c)).strip().lower()


def _label(description: str) -> str:
    """'Estado (status): En curso | …' -> 'estado'."""
    return _fold(description.split("(")[0].split(":")[0])


def _column(board: Board, *labels: str) -> str | None:
    for col_id, desc in board.columns.items():
        if _label(desc) in labels:
            return col_id
    return None


def _date(text: str | None) -> date | None:
    try:
        return date.fromisoformat((text or "").strip()[:10])
    except ValueError:
        return None


async def _items(reader: MondayReader, board_id: int) -> list[dict]:
    data = await reader._query(ITEMS_QUERY, {"board": [str(board_id)], "cursor": None})
    boards = data.get("boards") or []
    if not boards:
        return []
    page = boards[0]["items_page"]
    items, cursor = list(page["items"]), page.get("cursor")
    while cursor:
        nxt = (await reader._query(NEXT_QUERY, {"cursor": cursor}))["next_items_page"]
        items += nxt["items"]
        cursor = nxt.get("cursor")
    return items


def _values(item: dict) -> dict[str, str]:
    return {c["id"]: (c.get("text") or "").strip() for c in item.get("column_values") or []}


def classify_assignments(board: Board, items: list[dict], start: date, end: date, today: date):
    status = _column(board, "estado")
    owner = _column(board, "responsable")
    due = _column(board, "entrega")
    priority = _column(board, "prioridad")
    overdue, in_range, blocked, undated = [], [], [], 0
    total = 0
    for item in items:
        v = _values(item)
        state = v.get(status or "", "")
        if _fold(state) in DONE:
            continue
        total += 1
        when = _date(v.get(due or ""))
        row = {
            "nombre": item.get("name", ""),
            "enlace": item.get("url", ""),
            "estado": state or "(vacío)",
            "responsable": v.get(owner or "") or "(sin responsable)",
            "entrega": when.isoformat() if when else None,
            "prioridad": v.get(priority or "") or None,
        }
        if _fold(state) == "vencida" or (when and when < today):
            row["dias_atraso"] = (today - when).days if when and when < today else None
            overdue.append(row)
        elif when and start <= when <= end:
            in_range.append(row)
        elif _fold(state) == "bloqueada":
            blocked.append(row)
        elif not when:
            undated += 1
    overdue.sort(key=lambda r: -(r.get("dias_atraso") or 0))
    in_range.sort(key=lambda r: r["entrega"])
    return {
        "pendientes_total": total,
        "vencidas": overdue[:MAX_ITEMS],
        "vencidas_total": len(overdue),
        "vencen_en_el_periodo": in_range[:MAX_ITEMS],
        "bloqueadas": blocked[:MAX_ITEMS],
        "pendientes_sin_fecha": undated,
    }


def assigned_projects(board: Board, items: list[dict], me: str) -> list[dict]:
    """Elementos de un tablero de proyectos con el usuario en una columna de personas."""
    status = _column(board, "estado")
    mine = _fold(me)
    out = []
    for item in items:
        people = [
            c.get("text") or ""
            for c in item.get("column_values") or []
            if c.get("type") == "people"
        ]
        if not mine or not any(mine in _fold(p) for p in people):
            continue
        v = _values(item)
        state = v.get(status or "", "")
        if _fold(state) in DONE:
            continue
        out.append(
            {
                "proyecto": item.get("name", ""),
                "enlace": item.get("url", ""),
                "estado": state or None,
            }
        )
    return out[:MAX_ITEMS]


def build_pending_tool(reader: MondayReader, boards: list[Board], timezone: str) -> BaseTool | None:
    by_key = {b.key: b for b in boards}
    assignments = by_key.get("asignaciones")
    if assignments is None:
        return None
    projects = [by_key[k] for k in PROJECT_KEYS if k in by_key]
    tz = ZoneInfo(timezone)

    async def run(desde: str | None = None, hasta: str | None = None) -> str:
        today = datetime.now(tz).date()
        start = _date(desde) or today
        end = max(_date(hasta) or start, start)

        async def me() -> str:
            data = await reader._query(ME_QUERY, {})
            return (data.get("me") or {}).get("name") or ""

        results = await asyncio.gather(
            _items(reader, assignments.id),
            me(),
            *(_items(reader, b.id) for b in projects),
            return_exceptions=True,
        )
        out: dict = {"corte": today.isoformat(), "periodo": [start.isoformat(), end.isoformat()]}
        first = results[0]
        if isinstance(first, BaseException):
            out["asignaciones"] = {"error": f"No se pudo leer Asignaciones: {first}"}
        else:
            out["asignaciones"] = {
                "tablero": assignments.name,
                "enlace": assignments.url,
                **classify_assignments(assignments, first, start, end, today),
            }
        name = results[1] if isinstance(results[1], str) else ""
        mine = []
        for board, items in zip(projects, results[2:], strict=True):
            if isinstance(items, BaseException):
                mine.append({"tablero": board.name, "error": "No se pudo leer el tablero."})
                continue
            found = assigned_projects(board, items, name)
            if found:
                mine.append({"tablero": board.name, "elementos": found})
        out["proyectos_asignados_a_ti"] = mine
        return json.dumps(out, ensure_ascii=False)

    return StructuredTool.from_function(
        coroutine=run,
        name=TOOL_NAME,
        description=(
            "Pendientes de Monday en una sola llamada (solo lectura, en vivo): del tablero "
            "Asignaciones, las vencidas (con días de atraso), las que vencen en el período y "
            "las bloqueadas, sin filtrar por responsable; y los proyectos de los tableros "
            "Proyectos GITA y GSI asignados al usuario. Úsala para '¿qué tengo hoy/mañana/esta "
            "semana?' y '¿qué está pendiente o vencido?' en vez de recorrer el tablero."
        ),
        args_schema=PendingArgs,
    )
