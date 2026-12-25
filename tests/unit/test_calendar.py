"""Calendario con dos cuentas (servidores simulados) y OAuth de Google sin red."""

import base64
import json
import stat
import sys
from pathlib import Path

import pytest

from asistente.connectors.agenda import build_agenda_tool, merge_events
from asistente.connectors.google_oauth import GoogleAccountAuth, GoogleAuthError, full_scopes
from asistente.connectors.loader import ConnectorManager
from asistente.connectors.policy import Level
from asistente.connectors.registry import load_registry
from asistente.settings import Zone
from tests.conftest import ROOT, write_registry

FAKE_CALENDAR = ROOT / "tests" / "fakes" / "fake_calendar.py"


def calendar_spec(accounts: list[dict]) -> dict:
    return {
        "enabled": True,
        "zone": "external",
        "transport": "stdio",
        "command": sys.executable,
        "args": [str(FAKE_CALENDAR), "{account}"],
        "auth": {"type": "none"},
        "policy": "policies/calendar.yaml",
        "accounts": accounts,
    }


TWO_ACCOUNTS = [
    {"id": "personal", "label": "Personal"},
    {"id": "asistente", "label": "Agenda de la asistente"},
]


@pytest.fixture
def calendar_settings(settings):
    cfg = settings.config_dir
    write_registry(cfg, {"calendar": calendar_spec(TWO_ACCOUNTS)})
    (cfg / "policies" / "calendar.yaml").write_text(
        (ROOT / "config" / "policies" / "calendar.yaml").read_text()
    )
    return settings


async def start(settings):
    manager = ConnectorManager(settings, Zone.EXTERNAL, frozenset({Level.READ}))
    await manager.start(load_registry(settings.config_dir))
    return manager


async def test_one_connection_per_account_with_prefixed_tools(calendar_settings):
    manager = await start(calendar_settings)
    try:
        names = {t.name for t in manager.tools}
        assert names == {
            "calendar_personal__list_events",
            "calendar_personal__get_event",
            "calendar_asistente__list_events",
            "calendar_asistente__get_event",
        }
        assert manager.status["calendar_personal"].state == "ok"
        assert "Personal" in manager.status["calendar_personal"].detail
        assert manager.connector_of("calendar_asistente__get_event") == "calendar_asistente"
    finally:
        await manager.aclose()


async def test_agenda_merges_accounts_and_dedups(calendar_settings):
    manager = await start(calendar_settings)
    try:
        tool = build_agenda_tool(manager)
        out = json.loads(
            await tool.ainvoke(
                {"start_time": "2026-12-18T00:00:00-04:00", "end_time": "2026-12-19T00:00:00-04:00"}
            )
        )
        titles = [e["summary"] for e in out["eventos"]]
        assert titles == [
            "Comité de tecnología",
            "Revisión de presupuesto",
            "Almuerzo con proveedor",
        ]
        shared = out["eventos"][0]
        assert shared["cuentas"] == ["Personal", "Agenda de la asistente"]
        assert out["cuentas_con_problemas"] == {}
    finally:
        await manager.aclose()


async def test_broken_account_does_not_stop_the_other(calendar_settings):
    write_registry(
        calendar_settings.config_dir,
        {"calendar": calendar_spec([TWO_ACCOUNTS[0], {"id": "rota", "label": "Rota"}])},
    )
    manager = await start(calendar_settings)
    try:
        assert manager.status["calendar_personal"].state == "ok"
        assert manager.status["calendar_rota"].state == "error"
        out = json.loads(
            await build_agenda_tool(manager).ainvoke({"start_time": "a", "end_time": "b"})
        )
        assert out["cuentas_consultadas"] == ["Personal"]
        assert len(out["eventos"]) == 2
    finally:
        await manager.aclose()


def test_merge_falls_back_to_title_and_times():
    a = {"summary": "X", "start": {"dateTime": "t1"}, "end": {"dateTime": "t2"}}
    merged = merge_events({"A": [a], "B": [dict(a)]})
    assert len(merged) == 1 and merged[0]["cuentas"] == ["A", "B"]


def test_google_session_missing_is_reported(tmp_path: Path):
    auth = GoogleAccountAuth(tmp_path, "personal", ["calendar.events.readonly"])
    with pytest.raises(GoogleAuthError, match="asistente login calendar --account personal"):
        auth.ensure_ready()
    assert auth.scopes == ["https://www.googleapis.com/auth/calendar.events.readonly"]


def test_token_file_is_private_and_keeps_email(tmp_path: Path):
    from google.oauth2.credentials import Credentials

    auth = GoogleAccountAuth(tmp_path, "personal", ["calendar.events.readonly"])
    creds = Credentials(
        token="t",
        refresh_token="r",
        client_id="c",
        client_secret="s",
        token_uri="https://oauth2.googleapis.com/token",
        scopes=full_scopes(["calendar.events.readonly"]),
    )
    auth._save(creds, "vp@gmail.com")
    assert stat.S_IMODE(auth.token_file.stat().st_mode) == 0o600
    assert auth.email() == "vp@gmail.com"


def test_email_from_id_token():
    from asistente.connectors.google_oauth import _email_from_id_token

    payload = base64.urlsafe_b64encode(json.dumps({"email": "a@gmail.com"}).encode()).rstrip(b"=")
    assert _email_from_id_token(f"h.{payload.decode()}.s") == "a@gmail.com"


async def test_single_calendar_with_google_and_carbonio(calendar_settings):
    from asistente.carbonio.calendar import CarbonioCalendar
    from asistente.carbonio.client import CarbonioClient
    from tests.fakes.fake_carbonio import FakeCarbonio

    client = CarbonioClient(
        "https://carbonio.test",
        "dboza@bcv.org.ve",
        "clave",
        0,
        transport=FakeCarbonio().transport(),
    )
    carbonio = CarbonioCalendar(client, "America/Caracas")
    manager = await start(calendar_settings)
    try:
        tool = build_agenda_tool(manager, extra_sources=[("Carbonio", carbonio.events)])
        out = json.loads(
            await tool.ainvoke(
                {"start_time": "2026-12-18T00:00:00-04:00", "end_time": "2026-12-19T00:00:00-04:00"}
            )
        )
        titles = [e["summary"] for e in out["eventos"]]
        assert titles.count("Comité de tecnología") == 1  # mismo evento en 3 fuentes, una vez
        comite = next(e for e in out["eventos"] if e["summary"] == "Comité de tecnología")
        assert comite["cuentas"] == ["Personal", "Agenda de la asistente", "Carbonio"]
        assert "Despacho con la Presidencia" in titles
        assert out["cuentas_consultadas"] == ["Personal", "Agenda de la asistente", "Carbonio"]
        starts = [e["start"].get("dateTime") for e in out["eventos"]]
        assert starts == sorted(starts, key=lambda s: s[:16])  # orden cronológico
    finally:
        await manager.aclose()
        await client.aclose()


# --- CU-11: crear eventos solo en la cuenta asistente --------------------------------------


def _write_policy(cfg):
    (cfg / "policies" / "calendar.yaml").write_text(
        (ROOT / "config" / "policies" / "calendar.yaml").read_text()
    )


async def test_create_event_only_exposed_for_the_write_account(calendar_settings):
    cfg = calendar_settings.config_dir
    accounts = [TWO_ACCOUNTS[0], {**TWO_ACCOUNTS[1], "write": True}]
    write_registry(cfg, {"calendar": calendar_spec(accounts)})
    _write_policy(cfg)
    s = calendar_settings.model_copy(update={"calendar_write_enabled": True})
    manager = ConnectorManager(s, Zone.EXTERNAL, frozenset({Level.READ, Level.WRITE}))
    await manager.start(load_registry(cfg))
    try:
        names = {t.name for t in manager.tools}
        assert "calendar_asistente__create_event" in names
        assert "calendar_personal__create_event" not in names
        assert not any(n.endswith(("__delete_event", "__update_event")) for n in names)
        assert manager.write_tools() == ["calendar_asistente__create_event"]
    finally:
        await manager.aclose()


async def test_create_event_hidden_without_calendar_write_enabled(calendar_settings):
    cfg = calendar_settings.config_dir
    write_registry(
        cfg, {"calendar": calendar_spec([TWO_ACCOUNTS[0], {**TWO_ACCOUNTS[1], "write": True}])}
    )
    _write_policy(cfg)
    manager = ConnectorManager(
        calendar_settings, Zone.EXTERNAL, frozenset({Level.READ, Level.WRITE})
    )
    await manager.start(load_registry(cfg))
    try:
        assert not any(t.name.endswith("__create_event") for t in manager.tools)
    finally:
        await manager.aclose()


async def test_calendar_guard_limits_create_event():
    from asistente.connectors.calendar_guard import CalendarGuard

    guard = CalendarGuard(
        {"calendar_asistente__create_event"},
        {"calendar_asistente__create_event": "Agenda de la asistente"},
    )
    ok = {
        "summary": "Seguimiento",
        "startTime": "2026-12-28T09:00:00",
        "endTime": "2026-12-28T09:30:00",
        "attendees": [{"email": "carlos@ejemplo.org"}],
    }
    assert await guard.check("calendar_asistente__create_event", ok) is None
    assert "asistente" in await guard.check("calendar_personal__create_event", ok)
    for extra in (
        {"calendarId": "otra@group.calendar.google.com"},
        {"recurrenceData": ["RRULE:FREQ=WEEKLY"]},
        {"guestPermissions": {"guestsCanModify": True}},
        {"attendees": [{"email": "no es un correo"}]},
        {"summary": ""},
    ):
        assert await guard.check("calendar_asistente__create_event", {**ok, **extra}), extra
    assert await guard.check("calendar_asistente__list_events", {}) is None
    warn = guard.warnings("calendar_asistente__create_event", ok)
    assert "Agenda de la asistente" in warn[0] and "carlos@ejemplo.org" in warn[1]


def test_write_scopes_only_for_the_write_account(tmp_path):
    from asistente.connectors.loader import google_auth_for
    from asistente.connectors.registry import Account, ConnectorSpec

    spec = ConnectorSpec.model_validate(
        {
            "name": "calendar",
            "zone": "external",
            "transport": "http",
            "url": "https://x",
            "auth": {"type": "google_oauth", "scopes": ["calendar.events.readonly"]},
            "policy": "p.yaml",
        }
    )
    s = type("S", (), {"google_token_key": None, "secrets_dir": tmp_path})()
    reader = google_auth_for(spec, Account(id="personal", label="P"), s)
    writer = google_auth_for(
        spec, Account(id="asistente", label="A", write=True, write_scopes=["calendar.events"]), s
    )
    assert not any(sc.endswith("/calendar.events") for sc in reader.scopes)
    assert any(sc.endswith("/calendar.events") for sc in writer.scopes)
    assert writer.granted() == set()  # sin sesión: no hay permisos → no se expone
