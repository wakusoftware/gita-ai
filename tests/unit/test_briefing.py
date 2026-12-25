"""Briefing diario (9.1) y portafolio de proyectos (10.2): sin el modelo salvo el párrafo
«Lo más importante», que solo ve fichas."""

import asyncio
import json
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import aiosqlite
import httpx
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

from asistente.briefing.portfolio import (
    BriefingConfig,
    Portfolio,
    at_risk,
    board_stats,
    changes,
    project_rows,
    snapshot_of,
)
from asistente.briefing.service import BriefingService
from asistente.briefing.store import BriefingStore
from asistente.connectors.monday_boards import load_boards
from asistente.db import SqliteDatabase
from asistente.knowledge.sources import MondayReader
from asistente.meetings.store import Meeting

CONFIG = Path(__file__).parents[2] / "config"
TZ = "America/Caracas"
TODAY = date(2026, 12, 21)  # lunes
BOARDS = {b.key: b for b in load_boards(CONFIG)}
CFG = BriefingConfig.load(CONFIG)


def item(i, name, group="🔄 Transformación Funcional", **cols):
    ids = {
        "fase": "color_mm5be4rk",
        "riesgo": "color_mm5bnhv5",
        "real": "numeric_mm5bkyqz",
        "gsi_esperado": "numeric_mm5z8bh1",
        "gita_esperado": "numeric_mm5zazr7",
        "cronograma": "timerange_mm5bhm1x",
        "subgerencia": "text_mm5zg717",
        "lider": "text_mm5z2844",
    }
    return {
        "id": str(i),
        "name": name,
        "url": f"https://monday/p/{i}",
        "group": {"title": group},
        "column_values": [{"id": ids[k], "type": "x", "text": v} for k, v in cols.items()],
    }


GITA = [
    item(1, "Portal de datos", fase="En ejecución", riesgo="Alto"),
    item(
        2, "Firma digital", fase="Planeación", riesgo="Medio", cronograma="2026-11-01 - 2026-12-30"
    ),
    item(3, "Chatbot interno", fase="Completado", riesgo="Alto"),
    item(
        4, "Laboratorio IA", "💡 Ideas GITA", fase="En Conceptualización (Definición del proyecto)"
    ),
]
GSI = [
    item(10, "Migración de servidores", fase="En ejecución", real="53", gsi_esperado="100",
         cronograma="2025-06-02 - 2026-07-31", subgerencia="Subgerencia de Servicios"),
    item(11, "Mesa de servicio", fase="En ejecución", real="60", gsi_esperado="70",
         subgerencia="Subgerencia de Servicios"),
    item(12, "Cableado", fase="En ejecución", real="40", gsi_esperado="42",
         subgerencia="Subgerencia de Sistemas"),
    item(13, "Respaldo", fase="Completado", real="100", gsi_esperado="100",
         subgerencia="GSI"),
]  # fmt: skip


def test_risk_rules_and_board_stats():
    gita = project_rows(BOARDS["proyectos_gita"], GITA, CFG, TODAY)
    by_name = {r["nombre"]: r for r in gita}
    assert by_name["Portal de datos"]["nivel"] == "alto"
    assert by_name["Firma digital"]["nivel"] == "medio"  # Riesgo Medio y cierra en 9 días
    assert any("Cierra en 9 días" in m for m in by_name["Firma digital"]["motivos"])
    assert (
        by_name["Chatbot interno"]["activo"] is False
        and by_name["Chatbot interno"]["nivel"] is None
    )
    assert by_name["Laboratorio IA"]["fase"] == "En conceptualización"  # variante unificada
    assert by_name["Laboratorio IA"]["grupo"] == "Ideas GITA"  # sin el emoji del grupo

    stats = board_stats(BOARDS["proyectos_gita"], gita, CFG)
    assert stats["activos"] == 3 and stats["en_riesgo"] == 1 and stats["atencion"] == 1
    assert stats["avance"] is None and stats["avance_promedio"] is None  # GITA sin avance
    assert {r["nivel"]: r["n"] for r in stats["por_riesgo"]} == {
        "Alto": 1, "Medio": 1, "Bajo": 0, "Sin dato": 1
    }  # fmt: skip
    phases = [p["fase"] for p in stats["por_fase"]]
    assert (
        phases.index("En conceptualización")
        < phases.index("Planeación")
        < phases.index("Completado")
    )

    gsi = project_rows(BOARDS["proyectos_gsi"], GSI, CFG, TODAY)
    g = board_stats(BOARDS["proyectos_gsi"], gsi, CFG)
    assert g["por_riesgo"] is None  # GSI no tiene columna Riesgo
    assert [r["nombre"] for r in g["avance"]] == ["Migración de servidores", "Mesa de servicio",
                                                  "Cableado"]  # fmt: skip
    first = {r["nombre"]: r for r in gsi}["Migración de servidores"]
    assert first["nivel"] == "alto" and first["desvio"] == 47
    assert any(m.startswith("Cronograma vencido") for m in first["motivos"])
    assert {r["nombre"]: r for r in gsi}["Mesa de servicio"]["nivel"] == "medio"  # 10 puntos
    assert {r["nombre"]: r for r in gsi}["Cableado"]["nivel"] is None
    assert g["vencidos"] == 1 and g["avance_promedio"] == 51.0
    assert {x["grupo"] for x in g["por_grupo"]} == {
        "Subgerencia de Servicios",
        "Subgerencia de Sistemas",
    }

    ranked = at_risk(gita + gsi)
    assert [r["nombre"] for r in ranked][:2] == ["Migración de servidores", "Portal de datos"]


def test_changes_between_two_snapshots():
    before = snapshot_of({"proyectos_gsi": project_rows(BOARDS["proyectos_gsi"], GSI, CFG, TODAY)})
    later = [dict(i) for i in GSI]
    later[2] = item(12, "Cableado", fase="Revisión", real="20", gsi_esperado="42",
                    subgerencia="Subgerencia de Sistemas")  # fmt: skip
    after = snapshot_of({"proyectos_gsi": project_rows(BOARDS["proyectos_gsi"], later, CFG, TODAY)})
    diff = changes(before, after)
    assert len(diff) == 1 and diff[0]["nombre"] == "Cableado" and diff[0]["peor"]
    assert "Fase: En ejecución → Revisión" in diff[0]["cambio"]
    assert "Avance: 40 → 20 %" in diff[0]["cambio"] and "Pasó a en riesgo" in diff[0]["cambio"]
    assert changes(None, after) == []


ASSIGNMENTS = [
    {
        "id": "a1",
        "name": "Informe de incidentes",
        "url": "https://monday/a1",
        "column_values": [
            {"id": "color_mm5b5cbt", "type": "status", "text": "En curso"},
            {"id": "date_mm5bwdcg", "type": "date", "text": "2026-12-15"},
            {"id": "multiple_person_mm5bz16e", "type": "people", "text": "Ana Pérez"},
        ],
    }
]


def monday_transport(calls: list):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["query"].lstrip().startswith("query")  # solo lectura
        board = (body.get("variables") or {}).get("board", [""])[0]
        calls.append(board)
        items = {
            str(BOARDS["asignaciones"].id): ASSIGNMENTS,
            str(BOARDS["proyectos_gita"].id): GITA,
            str(BOARDS["proyectos_gsi"].id): GSI,
        }.get(board, [])
        page = {"cursor": None, "items": items}
        return httpx.Response(200, json={"data": {"boards": [{"name": "x", "items_page": page}]}})

    return httpx.MockTransport(handler)


def agenda():
    async def run(start_time: str, end_time: str, time_zone: str | None = None) -> str:
        att = [{"displayName": "Luis Gómez"}, {"displayName": "Ana Pérez"}]
        return json.dumps(
            {
                "eventos": [
                    {
                        "summary": "Comité SOC",
                        "start": {"dateTime": "2026-12-21T09:00:00-04:00"},
                        "end": {"dateTime": "2026-12-21T10:00:00-04:00"},
                        "attendees": att,
                        "htmlLink": "https://cal/1",
                    },
                    {
                        "summary": "Llamada proveedor",
                        "start": {"dateTime": "2026-12-21T09:30:00-04:00"},
                        "end": {"dateTime": "2026-12-21T10:30:00-04:00"},
                    },
                ]
            }
        )

    return StructuredTool.from_function(coroutine=run, name="agenda_combinada", description="x")


class Meetings:
    async def between(self, desde=None, hasta=None):
        return [
            Meeting(
                plaud_id="p1",
                titulo="12-20 Seguimiento SOC",
                inicio="2026-12-20T14:00:00+00:00",
                compromisos=[
                    {"texto": "Enviar el **informe** de incidentes", "hecho": False},
                    {"texto": "Cerrar contrato", "hecho": True},
                ],
                evento={"titulo": "Comité SOC", "inicio": "2026-12-14T09:00:00-04:00",
                        "asistentes": ["Ana Pérez", "Luis Gómez"]},
            )
        ]  # fmt: skip


async def service(tmp_path, seen: list, calls: list):
    from asistente.privacy.engine import PrivacyConfig, PrivacyEngine

    conn = await aiosqlite.connect(tmp_path / "b.db")
    store = BriefingStore(SqliteDatabase(conn))
    await store.setup()
    engine = PrivacyEngine(PrivacyConfig.load(CONFIG))

    async def no_entities(text):
        return []

    engine.detector.detect = no_entities  # sin Qwen en pruebas: la bóveda ya conoce los nombres

    class Model:
        async def ainvoke(self, messages):
            seen.append(messages[-1].content)
            return AIMessage("Hoy prepara el Comité SOC con PERSONA_1; hay una asignación vencida.")

    reader = MondayReader("t", monday_transport(calls))
    boards = list(BOARDS.values())
    svc = BriefingService(
        store,
        CFG,
        TZ,
        time(7, 30),
        agenda_tool=agenda(),
        meetings=Meetings(),
        reader=reader,
        boards=boards,
        portfolio=Portfolio(reader, boards, CFG),
        model=Model(),
        privacy=engine,
    )
    return svc, engine, conn


def test_generate_builds_every_section_and_hides_names_from_the_model(tmp_path):
    asyncio.run(_generate(tmp_path))


async def _generate(tmp_path):
    seen: list[str] = []
    calls: list = []
    svc, engine, conn = await service(tmp_path, seen, calls)
    vault = engine.vault("briefing:2026-12-21")
    vault.token_for("Ana Pérez", "PERSONA")
    vault.token_for("Luis Gómez", "PERSONA")
    now = datetime(2026, 12, 21, 7, 30, tzinfo=ZoneInfo(TZ))
    content = await svc.generate(now)

    events = content["dia"]["agenda"]["eventos"]
    assert [e["solapa"] for e in events] == [True, True]
    gaps = content["dia"]["agenda"]["huecos"]
    assert gaps[0]["inicio"] == "2026-12-21T08:00-04:00" and gaps[0]["fin"].startswith(
        "2026-12-21T09:00"
    )
    assert content["dia"]["asignaciones"]["vencidas_total"] == 1
    assert content["dia"]["asignaciones"]["vencidas"][0]["dias_atraso"] == 6

    prep = content["preparar"]
    assert len(prep) == 1 and prep[0]["evento"] == "Comité SOC"
    assert prep[0]["minuta"] == "Seguimiento SOC" and prep[0]["motivo"] == "mismos asistentes"
    assert prep[0]["compromisos"] == ["Enviar el informe de incidentes"]
    assert content["reuniones"][0]["titulo"] == "Seguimiento SOC"

    p = content["proyectos"]
    assert p["ok"] and p["primera_foto"] and p["cambios"] == []
    assert p["en_riesgo"][0]["nombre"] == "Migración de servidores"
    assert {b["key"] for b in p["tableros"]} == {"proyectos_gita", "proyectos_gsi"}

    # «Lo más importante»: el modelo vio fichas, la pantalla muestra los nombres reales.
    assert seen and all("Ana Pérez" not in s and "Luis Gómez" not in s for s in seen)
    assert "https://" not in seen[0]
    assert "Ana Pérez" in content["destacado"] or "Luis Gómez" in content["destacado"]

    # Guardado: el de hoy es el último; al día siguiente se comparan las fotos.
    assert (await svc.latest())["fecha"] == "2026-12-21"
    GSI[2] = item(12, "Cableado", fase="Revisión", real="20", gsi_esperado="42",
                  subgerencia="Subgerencia de Sistemas")  # fmt: skip
    try:
        svc.portfolio._cache = None
        tomorrow = datetime(2026, 12, 22, 7, 30, tzinfo=ZoneInfo(TZ))
        nxt = await svc.generate(tomorrow)
    finally:
        GSI[2] = item(12, "Cableado", fase="En ejecución", real="40", gsi_esperado="42",
                      subgerencia="Subgerencia de Sistemas")  # fmt: skip
    assert not nxt["proyectos"]["primera_foto"]
    assert [c["nombre"] for c in nxt["proyectos"]["cambios"]] == ["Cableado"]
    assert await svc.store.dates() == ["2026-12-22", "2026-12-21"]
    trend = await svc.store.trend()
    assert [t["fecha"] for t in trend if t["key"] == "proyectos_gsi"] == [
        "2026-12-21",
        "2026-12-22",
    ]
    await conn.close()


def test_schedule_runs_on_configured_weekdays_after_the_hour(tmp_path):
    async def make():
        svc, _, conn = await service(tmp_path, [], [])
        await conn.close()
        return svc

    svc = asyncio.run(make())
    tz = ZoneInfo(TZ)
    assert svc.due(datetime(2026, 12, 21, 7, 31, tzinfo=tz), has_today=False)  # lunes
    assert not svc.due(datetime(2026, 12, 21, 7, 0, tzinfo=tz), has_today=False)  # antes
    assert not svc.due(datetime(2026, 12, 21, 9, 0, tzinfo=tz), has_today=True)  # ya hay
    assert not svc.due(datetime(2026, 12, 26, 9, 0, tzinfo=tz), has_today=False)  # sábado
    assert svc.due(datetime(2026, 12, 21, 15, 0, tzinfo=tz), has_today=False)  # tarde: al arrancar


def test_broken_sources_do_not_break_the_briefing(tmp_path):
    asyncio.run(_broken(tmp_path))


async def _broken(tmp_path):
    svc, _, conn = await service(tmp_path, [], [])

    async def down(**kwargs):
        raise RuntimeError("caído")

    svc.agenda_tool = StructuredTool.from_function(coroutine=down, name="agenda", description="x")
    svc.reader = MondayReader("t", httpx.MockTransport(lambda r: httpx.Response(400)))
    svc.portfolio = None
    svc.model = None
    content = await svc.generate(datetime(2026, 12, 21, 8, 0, tzinfo=ZoneInfo(TZ)))
    await conn.close()
    assert content["dia"]["agenda"]["ok"] is False
    assert content["dia"]["asignaciones"]["ok"] is False
    assert content["proyectos"]["ok"] is False and content["destacado"] is None


def test_briefing_includes_commitments_without_task(tmp_path):
    """«Sin seguimiento» (9.1 punto 5): los sin tarea y los dudosos, y el total al modelo."""

    class Follow:
        class cfg:
            max_lista = 1

        async def review(self, dias=None, today=None):
            row = {"id": "a" * 16, "que": "Contratar auditoría", "quien": None,
                   "cuando": None, "vencido": False, "reunion": "Comité SOC",
                   "reunion_fecha": "2026-12-20", "certeza": "alta"}  # fmt: skip
            return {
                "ok": True,
                "detalle": "",
                "totales": {"sin_tarea": 2, "dudoso": 1, "con_tarea": 1},
                "compromisos": [
                    {**row, "clase": "sin_tarea"},
                    {**row, "id": "b" * 16, "que": "Otro", "clase": "sin_tarea"},
                    {**row, "id": "c" * 16, "clase": "dudoso", "tarea": {"nombre": "X"}},
                    {**row, "id": "d" * 16, "clase": "con_tarea"},
                ],
            }

    async def run():
        seen: list[str] = []
        svc, _engine, conn = await service(tmp_path, seen, [])
        svc.followup = Follow()
        content = await svc.generate(datetime(2026, 12, 21, 7, 30, tzinfo=ZoneInfo(TZ)))
        await conn.close()
        return content, seen

    content, seen = asyncio.run(run())
    s = content["seguimiento"]
    assert s["ok"] and s["totales"]["sin_tarea"] == 2
    assert [c["que"] for c in s["sin_tarea"]] == ["Contratar auditoría"]  # max_lista
    assert s["dudosos"][0]["tarea"] == {"nombre": "X"}
    assert '"compromisos_sin_tarea": {"total": 2' in seen[0]
    assert "a" * 16 not in seen[0]  # sin ids hacia el modelo
