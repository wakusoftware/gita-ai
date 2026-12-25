"""Paneles del modo HUD (spec 10.2): agenda de hoy y compromisos abiertos.

Se arman sin el modelo: la agenda combinada (las tres fuentes, D12) y los compromisos que
salen tal cual de las minutas de Plaud. Nada de esto viaja a OpenAI; solo se muestra en la
pantalla local. Se guarda en caché un minuto para no golpear los calendarios en cada
refresco."""

import json
import logging
import re
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

CACHE_S = 60
COMMITMENT_DAYS = 60
MAX_COMMITMENTS = 12


class HudPanels:
    def __init__(self, agenda_tool, meetings, timezone: str, followup=None):
        self.agenda_tool = agenda_tool
        self.meetings = meetings
        self.followup = followup  # cruce con Asignaciones (9.2): solo lo que no tiene tarea
        self.tz = ZoneInfo(timezone)
        self._cache: tuple[float, dict] | None = None

    async def snapshot(self, fresh: bool = False) -> dict[str, Any]:
        if not fresh and self._cache and time.monotonic() - self._cache[0] < CACHE_S:
            return self._cache[1]
        data = {
            "generado": datetime.now(self.tz).isoformat(timespec="seconds"),
            "agenda": await self._agenda(),
            "compromisos": await self._commitments(),
        }
        self._cache = (time.monotonic(), data)
        return data

    async def _agenda(self) -> dict[str, Any]:
        if self.agenda_tool is None:
            return {"ok": False, "detalle": "Sin calendarios conectados.", "eventos": []}
        today = datetime.now(self.tz).replace(hour=0, minute=0, second=0, microsecond=0)
        try:
            raw = await self.agenda_tool.ainvoke(
                {
                    "start_time": today.isoformat(),
                    "end_time": (today + timedelta(days=1)).isoformat(),
                    "time_zone": str(self.tz),
                }
            )
            payload = json.loads(raw)
        except Exception as exc:  # un calendario caído no tumba el HUD
            log.warning("HUD: no se pudo leer la agenda: %s", exc)
            return {"ok": False, "detalle": "No se pudo leer la agenda.", "eventos": []}
        events = []
        for e in payload.get("eventos", []):
            start = e.get("start") or e.get("startTime") or {}
            end = e.get("end") or e.get("endTime") or {}
            events.append(
                {
                    "titulo": e.get("summary") or e.get("title") or "(sin título)",
                    "inicio": _when(start),
                    "fin": _when(end),
                    "dia_completo": isinstance(start, dict) and "date" in start,
                    "lugar": e.get("location") or "",
                    "fuentes": e.get("cuentas", []),
                }
            )
        problems = payload.get("cuentas_con_problemas") or {}
        return {
            "ok": True,
            "eventos": events,
            "detalle": (f"Sin respuesta de: {', '.join(problems)}." if problems else ""),
        }

    async def _commitments(self) -> dict[str, Any]:
        if self.followup is not None:
            try:
                data = await self.followup.review()
            except Exception as exc:
                log.warning("HUD: no se pudieron cruzar los compromisos: %s", exc)
                data = {"ok": False}
            if data.get("ok"):
                # Dudosos primero (son pocos y piden una revisión); luego los sin tarea.
                rows = [c for c in data["compromisos"] if c["clase"] == "dudoso"] + [
                    c for c in data["compromisos"] if c["clase"] == "sin_tarea"
                ]
                return {
                    "ok": True,
                    "cruzado": True,
                    "totales": data["totales"],
                    "detalle": "",
                    "items": [
                        {
                            "texto": c["que"],
                            "reunion": c["reunion"],
                            "fecha": c["reunion_fecha"],
                            "clase": c["clase"],
                            "vencido": c["vencido"],
                            "tarea": (c.get("tarea") or {}).get("nombre"),
                        }
                        for c in rows[:MAX_COMMITMENTS]
                    ],
                }
            # Sin Monday: los compromisos abiertos de siempre, sin cruzar.
        if self.meetings is None:  # las minutas se guardan con la memoria (embeddings)
            detail = "Minutas no disponibles: la memoria local no arrancó."
            return {"ok": False, "detalle": detail, "items": []}
        since = (datetime.now(self.tz) - timedelta(days=COMMITMENT_DAYS)).astimezone()
        try:
            meetings = await self.meetings.between(desde=since.isoformat())
        except Exception as exc:
            log.warning("HUD: no se pudieron leer las minutas: %s", exc)
            return {"ok": False, "detalle": "No se pudieron leer las minutas.", "items": []}
        items = []
        for m in meetings:  # de la más reciente a la más antigua
            for c in m.compromisos:
                if c.get("hecho"):
                    continue
                text = " ".join(str(c.get("texto", "")).replace("**", "").split())
                title = re.sub(r"^\d{1,2}-\d{1,2}\s+", "", m.titulo)  # Plaud antepone la fecha
                items.append({"texto": text, "reunion": title, "fecha": m.inicio})
                if len(items) >= MAX_COMMITMENTS:
                    break
            if len(items) >= MAX_COMMITMENTS:
                break
        return {"ok": True, "items": items, "detalle": ""}


def _when(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("dateTime") or value.get("date") or "")
    return str(value or "")
