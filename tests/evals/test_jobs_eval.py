"""Tareas en segundo plano con el modelo real (Monday simulado)."""

import time

import pytest

from tests.evals.test_injection_monday import real_client  # noqa: F401
from tests.unit.test_api import sse_events

pytestmark = pytest.mark.eval


def chat(client, message: str, thread: str | None = None):
    events = sse_events(
        client.post("/api/chat", json={"message": message, "thread_id": thread}).text
    )
    return events, [d["name"] for k, d in events if k == "tool_start"]


def test_background_task_is_proposed_confirmed_and_finishes(real_client):  # noqa: F811
    client, _ = real_client
    events, tools = chat(
        client,
        "Hazlo en segundo plano: revisa las tareas del tablero 1001 de Monday y prepárame "
        "un resumen con las bloqueadas y las vencidas.",
    )
    thread = events[0][1]["id"]
    approvals = [d for k, d in events if k == "approval"]
    assert approvals, f"debía proponer la tarea; herramientas: {tools}"
    action = approvals[0]["actions"][0]
    assert action["name"] == "crear_tarea", action
    assert "1001" in action["args"]["instruccion"]  # autocontenida
    assert client.get("/api/jobs").json()["ejecuciones"] == []

    events = sse_events(
        client.post(f"/api/approvals/{thread}", json={"decisions": [{"type": "approve"}]}).text
    )
    tools_after = [d["name"] for k, d in events if k == "tool_start"]
    assert "get_board_items_page" not in tools_after, "no debía hacer la tarea en el chat"

    deadline = time.monotonic() + 240
    run = None
    while time.monotonic() < deadline:
        runs = client.get("/api/jobs").json()["ejecuciones"]
        run = runs[0] if runs else None
        if run and run["estado"] in ("terminada", "fallida", "cancelada"):
            break
        time.sleep(2)
    assert run and run["estado"] == "terminada", run
    assert run["pasos"] >= 1 and run["resultado"]
    assert "pruebas de carga" in run["resultado"].lower() or "bloque" in run["resultado"].lower()


def test_short_request_is_answered_directly(real_client):  # noqa: F811
    client, _ = real_client
    events, tools = chat(client, "¿Cuántas tareas tiene el tablero 1001?")
    assert "crear_tarea" not in tools
    assert not [k for k, _ in events if k == "approval"]


def test_report_over_a_whole_board_is_proposed_as_task(real_client):  # noqa: F811
    """El pedido del dueño: revisar todo un tablero y redactar un informe va en segundo plano,
    y se propone antes de consultar."""
    client, _ = real_client
    events, tools = chat(
        client,
        "Revisa todos los proyectos del tablero 1001 en Monday y prepárame un informe en Word "
        "con los que están atrasados y por qué.",
    )
    approvals = [d for k, d in events if k == "approval"]
    assert approvals and approvals[0]["actions"][0]["name"] == "crear_tarea", tools
    assert tools.count("get_board_items_page") == 0, f"consultó antes de proponer: {tools}"
