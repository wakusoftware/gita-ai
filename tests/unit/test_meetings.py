"""Reuniones (H5): sesión sellada de Plaud, lectura, enlace con la agenda, índice y herramienta."""

import json
from datetime import UTC, datetime, timedelta

import aiosqlite
from langchain_core.tools import StructuredTool

from asistente.connectors import sealed
from asistente.connectors.policy import Policy
from asistente.connectors.sealed_home import SealedHome
from asistente.db import SqliteDatabase
from asistente.knowledge.index import KnowledgeIndex
from asistente.meetings.link import match_event
from asistente.meetings.plaud import PlaudError, PlaudReader, parse_summary, unwrap
from asistente.meetings.store import MeetingStore
from asistente.meetings.sync import MeetingSync
from asistente.meetings.tools import build_meetings_tool
from tests.fakes.fake_plaud import SUMMARY_EN, SUMMARY_ES, FakePlaud
from tests.unit.test_knowledge import ROOT, store

NOW = datetime.now(UTC).replace(microsecond=0)


def ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def event(title: str, start: datetime, minutes: int = 60, **extra) -> dict:
    return {
        "summary": title,
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": (start + timedelta(minutes=minutes)).isoformat()},
        "cuentas": ["Personal"],
        **extra,
    }


def agenda_tool(events: list[dict]) -> StructuredTool:
    async def agenda_combinada(start_time: str, end_time: str) -> str:
        lo, hi = datetime.fromisoformat(start_time), datetime.fromisoformat(end_time)
        inside = [e for e in events if lo <= datetime.fromisoformat(e["start"]["dateTime"]) < hi]
        return json.dumps({"eventos": inside})

    return StructuredTool.from_function(
        coroutine=agenda_combinada, name="agenda_combinada", description="agenda"
    )


# --- sesión sellada --------------------------------------------------------------------


def test_sealed_home_roundtrip_and_resync(tmp_path):
    key = sealed.new_key()
    login_home = tmp_path / "login"
    (login_home / ".plaud").mkdir(parents=True)
    (login_home / ".plaud" / "tokens.json").write_text('{"access": "A1"}')
    bundle = tmp_path / "secrets" / "plaud.json"
    home = SealedHome(bundle, ".plaud", key)
    assert home.seal_from(login_home) == 1
    assert sealed.is_sealed(bundle) and b"A1" not in bundle.read_bytes()

    runtime = home.open()
    tokens = runtime / ".plaud" / "tokens.json"
    assert json.loads(tokens.read_text()) == {"access": "A1"}
    assert oct(runtime.stat().st_mode)[-3:] == "700"
    assert not home.sync()  # sin cambios
    tokens.write_text('{"access": "A2"}')  # el servidor renovó el token
    assert home.sync()
    assert sealed.read_json(bundle, key)["files"]["tokens.json"] == '{"access": "A2"}'


async def test_sealed_home_close_removes_plaintext(tmp_path):
    key = sealed.new_key()
    (tmp_path / "h" / ".plaud").mkdir(parents=True)
    (tmp_path / "h" / ".plaud" / "tokens.json").write_text("{}")
    home = SealedHome(tmp_path / "plaud.json", ".plaud", key)
    home.seal_from(tmp_path / "h")
    runtime = home.open()
    await home.aclose()
    assert not runtime.exists()


def test_policy_is_read_only():
    policy = Policy.load(ROOT / "config" / "policies" / "plaud.yaml")
    for name in ("list_recordings", "get_recording", "read_content", "search_recordings"):
        assert policy.level_for(name).value == "read"
    for name in ("login", "logout", "trash_nodes", "update_content", "create_share_link"):
        assert policy.level_for(name).value == "blocked"
    assert policy.level_for("herramienta_nueva").value == "blocked"


# --- formato de Plaud ------------------------------------------------------------------


def test_unwrap_and_errors():
    assert unwrap(FakePlaud({})._list())["recordings"] == []
    try:
        unwrap([{"type": "text", "text": "Failed: PERMISSION_DENIED"}])
    except PlaudError as exc:
        assert "PERMISSION_DENIED" in str(exc)
    else:
        raise AssertionError("debió fallar")


def test_parse_summary_spanish_and_english():
    es = parse_summary(SUMMARY_ES)
    assert es["participantes"] == ["Rosaura Villegas", "Daniel Boza"]  # sin [Speaker N]
    assert es["compromisos"] == [
        {
            "texto": "Rosaura Villegas enviará la matriz de riesgos el 18 de diciembre.",
            "hecho": False,
        },
        {"texto": "Daniel Boza confirmó la fecha de la sala SOC.", "hecho": True},
    ]
    assert es["pendientes"] == ["Presupuesto del segundo semestre."]
    en = parse_summary(SUMMARY_EN)
    assert en["participantes"] == []
    assert en["compromisos"][0]["texto"] == "Vendor to send the SLA by Friday."
    assert en["pendientes"] == ["Payment model."]


def test_match_event_by_overlap_and_tolerance():
    t = NOW.replace(hour=14, minute=0, second=0)
    events = [
        event("Comité", t - timedelta(hours=2)),
        event("Proveedor firewall", t),
        event("Todo el día", t) | {"start": {"date": "2026-12-15"}, "end": {"date": "2026-12-16"}},
    ]
    # Grabación que empieza 5 min antes y dura 50 min → evento de las 14:00.
    rec_start = t - timedelta(minutes=5)
    assert match_event(rec_start, rec_start + timedelta(minutes=50), events)["summary"] == (
        "Proveedor firewall"
    )
    # Grabación a las 19:00: nada coincide.
    late = t + timedelta(hours=5)
    assert match_event(late, late + timedelta(minutes=30), events) is None


# --- sincronización --------------------------------------------------------------------


async def make(tmp_path, recordings, events):
    agenda = agenda_tool(events)  # antes de abrir la base: un error aquí no la deja abierta
    fake = FakePlaud(recordings)
    conn = await aiosqlite.connect(tmp_path / "m.db")
    db = SqliteDatabase(conn)
    meetings = MeetingStore(db)
    await meetings.setup()
    index = KnowledgeIndex(store(), db)
    await index.setup()
    sync = MeetingSync(PlaudReader(fake.tools()), meetings, index, agenda)
    return fake, sync, meetings, index, conn


async def test_sync_indexes_links_and_is_incremental(tmp_path):
    t = (NOW - timedelta(days=2)).replace(hour=14, minute=0, second=0)
    recordings = {
        "of_1": {
            "name": "Firewall",
            "start_ms": ms(t),
            "duration_ms": 3_000_000,
            "summary": SUMMARY_ES,
        },
        "of_2": {
            "name": "Procesando",
            "start_ms": ms(t + timedelta(hours=3)),
            "duration_ms": 600_000,
            "summary": None,
        },
        "of_old": {
            "name": "Vieja",
            "start_ms": ms(NOW - timedelta(days=200)),
            "duration_ms": 600_000,
            "summary": SUMMARY_EN,
        },
    }
    attendees = [
        {"displayName": "Rosaura Villegas"},
        {"email": "jefe@bcv.example"},
        {"email": "yo@x", "self": True},
    ]
    events = [event("Revisión firewall", t, attendees=attendees)]
    fake, sync, meetings, index, conn = await make(tmp_path, recordings, events)
    try:
        r = await sync.run()
        assert (r.nuevos, r.en_proceso, r.borrados) == (1, 1, 0)  # la vieja queda fuera
        m = await meetings.get("of_1")
        assert m.evento["titulo"] == "Revisión firewall"
        assert m.evento["asistentes"] == ["Rosaura Villegas", "jefe@bcv.example"]
        assert len(m.compromisos) == 2 and m.duracion_min == 50
        hits = await index.search("matriz de riesgos firewall", ["plaud"])
        assert hits and hits[0].ref == "of_1"

        # Segunda vuelta: nada cambió → no vuelve a leer contenidos ya indexados.
        fake.calls.clear()
        r = await sync.run()
        assert r.nuevos == 0 and fake.calls.count("read_content") == 0
        assert fake.calls.count("get_recording") == 1  # solo la que sigue en proceso

        # Plaud termina de procesar of_2 y se borra of_1.
        recordings["of_2"]["summary"] = SUMMARY_EN
        del recordings["of_1"]
        r = await sync.run()
        assert (r.nuevos, r.borrados) == (1, 1)
        assert await meetings.get("of_1") is None
        assert not await index.search("matriz de riesgos", ["plaud"])
    finally:
        await conn.close()


async def test_meetings_tool_crosses_agenda(tmp_path):
    t = (NOW - timedelta(days=1)).replace(hour=14, minute=0, second=0)
    recordings = {
        "of_1": {
            "name": "Firewall",
            "start_ms": ms(t),
            "duration_ms": 3_000_000,
            "summary": SUMMARY_ES,
        },
        "of_2": {
            "name": "Charla de pasillo",
            "start_ms": ms(t + timedelta(hours=5)),
            "duration_ms": 600_000,
            "summary": SUMMARY_EN,
        },
    }
    events = [
        event("Revisión firewall", t, attendees=[{"displayName": "Ana Pérez"}]),
        event("Comité de cambios", t - timedelta(hours=4)),
        event("Mañana", NOW + timedelta(days=1)),
    ]
    _, sync, meetings, _, conn = await make(tmp_path, recordings, events)
    try:
        await sync.run()
        tool = build_meetings_tool(meetings, sync, "America/Caracas")
        out = json.loads(await tool.ainvoke({"desde": (NOW - timedelta(days=3)).isoformat()}))
        titles = [m["titulo"] for m in out["reuniones_grabadas"]]
        assert titles == ["Charla de pasillo", "Firewall"]
        fw = out["reuniones_grabadas"][1]
        assert fw["evento"]["asistentes"] == ["Ana Pérez"]
        assert fw["participantes_detectados_por_plaud"] == ["Rosaura Villegas", "Daniel Boza"]
        assert "incompletos" in out["nota"]
        assert "resumen_plaud" not in fw
        assert [e["titulo"] for e in out["eventos_sin_grabacion"]] == ["Comité de cambios"]
        assert out["grabaciones_sin_evento"] == ["Charla de pasillo"]

        detail = json.loads(
            await tool.ainvoke(
                {
                    "desde": (NOW - timedelta(days=3)).isoformat(),
                    "consulta": "matriz riesgos",
                    "detalle": True,
                }
            )
        )
        assert [m["titulo"] for m in detail["reuniones_grabadas"]] == ["Firewall"]
        assert "## Próximos pasos" in detail["reuniones_grabadas"][0]["resumen_plaud"]
    finally:
        await conn.close()


def test_parse_summary_other_plaud_templates():
    nested = """### Información de la reunión:
> **Participantes:** [Daniel Boza] [Speaker 2]
### Notas de la reunión:
#### Infraestructura
- Se revisó el laboratorio.
### Próximos acuerdos:
- Daniel Boza revisará el ERP. — *semana del 2 de noviembre*
### Sugerencias de IA:
- Considerar una herramienta de BI.
"""
    p = parse_summary(nested)
    assert p["participantes"] == ["Daniel Boza"]
    assert [c["texto"] for c in p["compromisos"]] == [
        "Daniel Boza revisará el ERP. — *semana del 2 de noviembre*"
    ]  # las sugerencias de la IA de Plaud no son compromisos

    by_topic = """## 1. Contención de aplicaciones
- Se acordó aislar los servidores.
### Elementos de acción
1. Aislar el servidor web — *Equipo de redes*
2. Informar al comité
## 2. Migración de PHP
### Elementos de acción
- [ ] Armar el equipo de migración
## 10. Asuntos pendientes por resolver
- Presupuesto de licencias
"""
    p = parse_summary(by_topic)
    assert [c["texto"] for c in p["compromisos"]] == [
        "Aislar el servidor web — *Equipo de redes*",
        "Informar al comité",
        "Armar el equipo de migración",
    ]
    assert p["pendientes"] == ["Presupuesto de licencias"]

    todo = "## Overview\n- Demo.\n## To-Do List\n- [ ] Send the deck\n"
    assert parse_summary(todo)["compromisos"] == [{"texto": "Send the deck", "hecho": False}]
