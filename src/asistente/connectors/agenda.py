"""Agenda unificada de varias cuentas de Google Calendar (6.3.1).

Consulta `list_events` en cada cuenta en paralelo, elimina duplicados (mismo `iCalUID`,
o mismo título, inicio y fin) e indica la cuenta de origen de cada evento.
"""

import asyncio
import json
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


def dedup_key(event: dict) -> tuple:
    uid = event.get("iCalUID") or event.get("icalUid") or event.get("iCalUid")
    if uid:
        return ("uid", uid)
    return ("fallback", event.get("summary") or event.get("title"), _start(event), _end(event))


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
    return sorted(merged.values(), key=_start)


def _list_events_tool(conn: LoadedConnector) -> BaseTool | None:
    return next((t for t in conn.tools if t.name.endswith("__list_events")), None)


def build_agenda_tool(manager: ConnectorManager, spec_name: str = "calendar") -> BaseTool | None:
    accounts = [c for c in manager.accounts_of(spec_name) if _list_events_tool(c)]
    if not accounts:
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

    async def agenda(start_time: str, end_time: str, time_zone: str | None = None) -> str:
        args = AgendaArgs(start_time=start_time, end_time=end_time, time_zone=time_zone)
        results = await asyncio.gather(*(fetch(c, args) for c in accounts))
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
            "Agenda unificada de todas las cuentas de Google Calendar del usuario "
            f"({', '.join(c.account.label for c in accounts)}), sin duplicados y con la cuenta "
            "de origen de cada evento. Úsala para cualquier pregunta de agenda, disponibilidad, "
            "huecos o solapamientos."
        ),
        args_schema=AgendaArgs,
    )
