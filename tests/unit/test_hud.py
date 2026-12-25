"""Paneles del HUD (10.2): agenda de hoy y compromisos abiertos, sin el modelo."""

import asyncio
import json

from langchain_core.tools import StructuredTool

from asistente.api.hud import HudPanels
from asistente.meetings.store import Meeting


def agenda_tool(calls: list, fail: bool = False):
    async def agenda(start_time: str, end_time: str, time_zone: str | None = None) -> str:
        calls.append((start_time, end_time, time_zone))
        if fail:
            raise RuntimeError("calendario caído")
        return json.dumps(
            {
                "eventos": [
                    {
                        "summary": "Comité de riesgos",
                        "start": {"dateTime": "2026-12-21T09:00:00-04:00"},
                        "end": {"dateTime": "2026-12-21T10:00:00-04:00"},
                        "cuentas": ["personal", "Carbonio"],
                    },
                    {"summary": "Feriado", "start": {"date": "2026-12-21"}, "end": {}},
                ],
                "cuentas_con_problemas": {"asistente": "sin token"},
            }
        )

    return StructuredTool.from_function(coroutine=agenda, name="agenda_combinada", description="x")


class Meetings:
    async def between(self, desde=None, hasta=None):
        return [
            Meeting(
                plaud_id="1",
                titulo="12-18 Seguimiento SOC",
                inicio="2026-12-18T14:00:00+00:00",
                compromisos=[
                    {"texto": "Enviar el informe de incidentes", "hecho": False},
                    {"texto": "Revisar contratos", "hecho": True},
                ],
            )
        ]


def test_snapshot_has_today_agenda_and_open_commitments():
    calls: list = []
    hud = HudPanels(agenda_tool(calls), Meetings(), "America/Caracas")
    data = asyncio.run(hud.snapshot())
    events = data["agenda"]["eventos"]
    assert [e["titulo"] for e in events] == ["Comité de riesgos", "Feriado"]
    assert events[0]["fuentes"] == ["personal", "Carbonio"] and events[1]["dia_completo"]
    assert "asistente" in data["agenda"]["detalle"]
    assert [c["texto"] for c in data["compromisos"]["items"]] == ["Enviar el informe de incidentes"]
    assert data["compromisos"]["items"][0]["reunion"] == "Seguimiento SOC"
    assert calls[0][2] == "America/Caracas"
    asyncio.run(hud.snapshot())  # en caché: no vuelve a consultar
    assert len(calls) == 1


def test_a_broken_calendar_does_not_break_the_hud():
    hud = HudPanels(agenda_tool([], fail=True), None, "America/Caracas")
    data = asyncio.run(hud.snapshot())
    assert data["agenda"]["ok"] is False and data["agenda"]["eventos"] == []
    assert data["compromisos"]["ok"] is False
    assert "memoria" in data["compromisos"]["detalle"]  # no culpa a Plaud


def test_commitments_panel_shows_only_gaps_when_crossed():
    """Con el cruce (9.2), el panel muestra solo los sin tarea y los dudosos."""

    class Follow:
        def __init__(self, ok=True):
            self.ok = ok

        async def review(self, dias=None, today=None):
            if not self.ok:
                return {"ok": False, "compromisos": []}
            base = {"reunion": "Seguimiento SOC", "reunion_fecha": "2026-12-18",
                    "vencido": False}  # fmt: skip
            return {
                "ok": True,
                "totales": {"sin_tarea": 1, "dudoso": 1, "con_tarea": 1},
                "compromisos": [
                    {**base, "que": "Contratar auditoría", "clase": "sin_tarea"},
                    {**base, "que": "Informe", "clase": "dudoso", "tarea": {"nombre": "X"}},
                    {**base, "que": "Ya está", "clase": "con_tarea"},
                ],
            }

    panels = HudPanels(None, Meetings(), "America/Caracas", Follow())
    c = asyncio.run(panels.snapshot())["compromisos"]
    assert c["cruzado"] and c["totales"]["sin_tarea"] == 1
    assert [(i["texto"], i["clase"], i["tarea"]) for i in c["items"]] == [
        ("Informe", "dudoso", "X"),
        ("Contratar auditoría", "sin_tarea", None),
    ]
    # Sin Monday, vuelve a los compromisos abiertos sin cruzar.
    c = asyncio.run(HudPanels(None, Meetings(), "America/Caracas", Follow(False)).snapshot())
    assert not c["compromisos"].get("cruzado")
    assert [i["texto"] for i in c["compromisos"]["items"]] == ["Enviar el informe de incidentes"]
