"""Agenda unificada de varias cuentas de Google Calendar (6.3.1).

Consulta `list_events` en cada cuenta en paralelo, elimina duplicados (mismo `iCalUID`,
o mismo título, inicio y fin) e indica la cuenta de origen de cada evento.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from asistente.connectors.loader import ConnectorManager, LoadedConnector

TOOL_NAME = "agenda_combinada"
PAGE_SIZE = 250
MAX_PAGES = 10


class UnknownFormat(Exception):
    """La respuesta de list_events no tiene el formato esperado."""


class AgendaArgs(BaseModel):
    start_time: str = Field(
        description="Inicio del rango, RFC 3339 (ej. 2026-12-18T00:00:00-04:00)"
    )
    end_time: str = Field(description="Fin del rango, RFC 3339")
    time_zone: str | None = Field(default=None, description="Zona horaria IANA de la respuesta")


def _text_of(result: Any) -> str:
    """Texto de un resultado de herramienta MCP (bloques de contenido o cadena)."""
    if isinstance(result, str):
        return result
    if isinstance(result, list):
        return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in result)
    return str(result)


def _events_of(payload: Any) -> list[dict] | None:
    if isinstance(payload, list):
        return [e for e in payload if isinstance(e, dict)]
    if isinstance(payload, dict):
        for key in ("events", "items"):
            if isinstance(payload.get(key), list):
                return [e for e in payload[key] if isinstance(e, dict)]
        # Google omite `events` cuando el rango no tiene eventos: llega solo la metadata.
        if "accessRole" in payload or "timeZone" in payload:
            return []
    return None


def _when(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("dateTime") or value.get("date") or "")
    return str(value or "")


def _start(e: dict) -> str:
    return _when(e.get("start") or e.get("startTime"))


def _end(e: dict) -> str:
    return _when(e.get("end") or e.get("endTime"))


def _norm_time(value: str) -> str:
    """Misma hora escrita distinto (Google con -04:00, Carbonio en otra zona) → UTC."""
    if "T" not in value:
        return value  # fecha de día completo
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    if dt.tzinfo is None:
        return dt.isoformat()
    return dt.astimezone(UTC).isoformat()


def dedup_key(event: dict) -> tuple:
    # Google no entrega iCalUID en list_events: se compara título, inicio y fin normalizados,
    # que sirve igual entre Google y Carbonio.
    title = " ".join(str(event.get("summary") or event.get("title") or "").lower().split())
    return (title, _norm_time(_start(event)), _norm_time(_end(event)))


def merge_events(per_account: dict[str, list[dict]]) -> list[dict]:
    merged: dict[tuple, dict] = {}
    for label, events in per_account.items():
        for event in events:
            key = dedup_key(event)
            if key in merged:
                if label not in merged[key]["cuentas"]:
                    merged[key]["cuentas"].append(label)
            else:
                merged[key] = {**event, "cuentas": [label]}
    return sorted(merged.values(), key=lambda e: _norm_time(_start(e)))


def _list_events_tool(conn: LoadedConnector) -> BaseTool | None:
    return next((t for t in conn.tools if t.name.endswith("__list_events")), None)


ExtraSource = tuple[str, Callable[[str, str], Awaitable[list[dict]]]]


def build_agenda_tool(
    manager: ConnectorManager,
    spec_name: str = "calendar",
    extra_sources: list[ExtraSource] | None = None,
) -> BaseTool | None:
    """Agenda única: cuentas de Google + otras fuentes (p. ej. el calendario de Carbonio)."""
    accounts = [c for c in manager.accounts_of(spec_name) if _list_events_tool(c)]
    extras = list(extra_sources or [])
    carbonio = manager.natives.get("carbonio")
    if carbonio is not None and getattr(carbonio, "calendar", None) is not None:
        extras.append(("Carbonio", carbonio.calendar.events))
    if not accounts and not extras:
        return None

    async def fetch_calendar(conn: LoadedConnector, calendar_id: str, args: AgendaArgs):
        tool = _list_events_tool(conn)
        events: list[dict] = []
        page_token = None
        for _ in range(MAX_PAGES):
            payload: dict[str, Any] = {
                "calendarId": calendar_id,
                "startTime": args.start_time,
                "endTime": args.end_time,
                "pageSize": PAGE_SIZE,
            }
            if args.time_zone:
                payload["timeZone"] = args.time_zone
            if page_token:
                payload["pageToken"] = page_token
            text = _text_of(await tool.ainvoke(payload))
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                data = None
            parsed = _events_of(data)
            if parsed is None:
                raise UnknownFormat(text[:20_000])
            events += parsed
            page_token = data.get("nextPageToken") if isinstance(data, dict) else None
            if not page_token:
                break
        return events

    async def fetch(conn: LoadedConnector, args: AgendaArgs) -> tuple[str, Any]:
        label = conn.account.label
        try:
            lists = await asyncio.gather(
                *(fetch_calendar(conn, cal, args) for cal in conn.account.calendars)
            )
        except UnknownFormat as exc:
            return label, {"sin_formato_reconocido": str(exc)}
        except Exception as exc:  # noqa: BLE001 - una cuenta caída no anula la otra
            return label, {"error": f"{type(exc).__name__}: {exc}"[:300]}
        return label, [e for events in lists for e in events]

    async def fetch_extra(source: ExtraSource, args: AgendaArgs) -> tuple[str, Any]:
        label, events = source
        try:
            return label, await events(args.start_time, args.end_time)
        except Exception as exc:  # noqa: BLE001 - una fuente caída no anula las otras
            return label, {"error": f"{type(exc).__name__}: {exc}"[:300]}

    async def agenda(start_time: str, end_time: str, time_zone: str | None = None) -> str:
        args = AgendaArgs(start_time=start_time, end_time=end_time, time_zone=time_zone)
        results = await asyncio.gather(
            *(fetch(c, args) for c in accounts), *(fetch_extra(s, args) for s in extras)
        )
        ok = {label: r for label, r in results if isinstance(r, list)}
        problems = {label: r for label, r in results if not isinstance(r, list)}
        return json.dumps(
            {
                "rango": {"inicio": start_time, "fin": end_time},
                "cuentas_consultadas": [label for label, _ in results],
                "eventos": merge_events(ok),
                "cuentas_con_problemas": problems,
            },
            ensure_ascii=False,
        )

    return StructuredTool.from_function(
        coroutine=agenda,
        name=TOOL_NAME,
        description=(
            "Agenda única del usuario: junta todos sus calendarios "
            f"({', '.join([c.account.label for c in accounts] + [label for label, _ in extras])}), "
            "sin duplicados y con el origen de cada evento. Úsala para cualquier pregunta de "
            "agenda, disponibilidad, huecos o solapamientos."
        ),
        args_schema=AgendaArgs,
    )
