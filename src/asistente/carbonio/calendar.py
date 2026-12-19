"""Calendario de Carbonio como fuente de la agenda única (no es una herramienta aparte).

Devuelve los eventos con la misma forma que Google (`summary`, `start`, `end`), para que
`agenda_combinada` los junte y deduplique.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from asistente.carbonio.client import CarbonioClient

MAX_APPTS = 500
RESPONSE = {"AC": "aceptada", "TE": "tentativa", "DE": "rechazada", "NE": "sin responder"}
STATUS = {"CONF": "confirmada", "TENT": "tentativa", "CANC": "cancelada"}


def _to_ms(iso: str) -> int:
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp() * 1000)


class CarbonioCalendar:
    def __init__(self, client: CarbonioClient, timezone: str):
        self._c = client
        self._tz = ZoneInfo(timezone)
        self._folders: list[str] | None = None

    async def _calendar_folders(self) -> list[str]:
        if self._folders is None:
            resp = await self._c.soap("GetFolderRequest", {"view": "appointment"})
            ids: list[str] = []

            def walk(node: dict) -> None:
                for f in node.get("folder") or []:
                    if f.get("view") == "appointment":
                        ids.append(str(f["id"]))
                    walk(f)
                ids.extend(str(link["id"]) for link in node.get("link") or [])

            for root in resp.get("folder") or []:
                walk(root)
            self._folders = ids or ["10"]
        return self._folders

    def _iso(self, ms: int, all_day: bool) -> dict:
        dt = datetime.fromtimestamp(ms / 1000, tz=self._tz)
        return {"date": dt.date().isoformat()} if all_day else {"dateTime": dt.isoformat()}

    async def events(self, start_iso: str, end_iso: str) -> list[dict]:
        query = " OR ".join(f"inid:{f}" for f in await self._calendar_folders())
        resp = await self._c.soap(
            "SearchRequest",
            {
                "query": query,
                "types": "appointment",
                "calExpandInstStart": _to_ms(start_iso),
                "calExpandInstEnd": _to_ms(end_iso),
                "limit": MAX_APPTS,
            },
        )
        events = []
        for appt in resp.get("appt") or []:
            all_day = bool(appt.get("allDay"))
            duration = int(appt.get("dur") or 0)
            for inst in appt.get("inst") or []:
                start = int(inst.get("s") or 0)
                event = {
                    "summary": appt.get("name", ""),
                    "start": self._iso(start, all_day),
                    "end": self._iso(start + duration, all_day),
                    "origen": "Carbonio",
                }
                if appt.get("loc"):
                    event["location"] = appt["loc"]
                if appt.get("ptst") in RESPONSE:
                    event["mi_respuesta"] = RESPONSE[appt["ptst"]]
                if appt.get("status") in STATUS:
                    event["estado"] = STATUS[appt["status"]]
                events.append(event)
        return events
