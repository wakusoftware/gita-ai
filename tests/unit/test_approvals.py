"""Aprobaciones de escritura, barrera por tablero y auditoría (Monday simulado)."""

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from asistente.api.app import create_app
from asistente.api.runtime import start_runtime
from asistente.connectors.write_guard import WriteGuard
from tests.unit.test_api import profile, sse_events

WRITABLE = frozenset({1001})


async def on_board(board: int, item: int) -> bool:
    return (board, item) in {(1001, 5001), (2002, 6001)}


@pytest.mark.parametrize(
    ("tool", "args", "ok"),
    [
        ("create_item", {"boardId": 1001, "name": "x", "columnValues": "{}"}, True),
        ("create_item", {"boardId": 2002, "name": "x", "columnValues": "{}"}, False),
        ("create_item", {"boardId": 1001, "name": "x", "parentItemId": 5001}, False),
        ("create_item", {"boardId": 1001, "name": "x", "createLabelsIfMissing": True}, False),
        ("change_item_column_values", {"boardId": 1001, "itemId": 5001}, True),
        ("change_item_column_values", {"boardId": 1001, "itemId": 6001}, False),
        ("change_item_column_values", {"boardId": 2002, "itemId": 6001}, False),
        ("create_update", {"itemId": 5001, "body": "hola"}, True),
        ("create_update", {"itemId": 6001, "body": "hola"}, False),
        ("create_update", {"body": "sin elemento"}, False),
        ("delete_item", {"itemId": 5001}, True),
        ("delete_item", {"itemId": 6001}, False),
        ("delete_item", {}, False),
        # Un boardId de solo lectura no "demuestra" nada: delete_item y create_update no lo
        # usan al ejecutar, así que borraría el elemento 6001 del tablero 2002.
        ("delete_item", {"itemId": 6001, "boardId": 2002}, False),
        ("create_update", {"itemId": 6001, "boardId": 2002, "body": "hola"}, False),
        ("delete_item", {"itemId": 5001, "boardId": 1001}, True),
        ("get_board_info", {"boardId": 2002}, True),  # lectura: fuera del alcance de la barrera
    ],
)
async def test_write_guard(tool, args, ok):
    reason = await WriteGuard(WRITABLE, on_board).check(tool, args)
    assert (reason is None) == ok, reason


def write_turn(board: int = 1001) -> list[AIMessage]:
    call = {
        "id": "w1",
        "name": "create_item",
        "args": {"boardId": board, "name": "Preparar informe", "columnValues": "{}"},
    }
    return [
        AIMessage("", tool_calls=[call]),
        AIMessage("Listo, quedó creada la asignación."),
    ]


def make_client(settings, responses):
    main, fast = profile(responses), profile([AIMessage("resumen")])

    async def factory(s):
        return await start_runtime(s, main=main, fast=fast)

    app = create_app(settings, runtime_factory=factory)
    client = TestClient(app)
    client.__enter__()
    client.headers["X-Session-Token"] = app.state.session_token
    return client


@pytest.fixture
def client(settings, request):
    c = make_client(settings, getattr(request, "param", write_turn()))
    yield c
    c.__exit__(None, None, None)


def start_write(client) -> tuple[str, dict]:
    events = sse_events(client.post("/api/chat", json={"message": "Crea la tarea"}).text)
    thread_id = events[0][1]["id"]
    approvals = [d for k, d in events if k == "approval"]
    assert approvals, [k for k, _ in events]
    assert not [d for k, d in events if k == "tool_end" and d["name"] == "create_item"]
    return thread_id, approvals[0]


def test_write_pauses_until_approved(client):
    thread_id, approval = start_write(client)
    action = approval["actions"][0]
    assert action["name"] == "create_item" and action["connector"] == "monday"
    assert action["args"]["name"] == "Preparar informe"
    assert action["blocked_reason"] is None

    pending = client.get("/api/approvals").json()
    assert [p["thread_id"] for p in pending] == [thread_id]

    events = sse_events(
        client.post(f"/api/approvals/{thread_id}", json={"decisions": [{"type": "approve"}]}).text
    )
    end = next(d for k, d in events if k == "tool_end")
    assert end["name"] == "create_item" and end["ok"]
    assert "creada" in "".join(d["text"] for k, d in events if k == "token")
    assert client.get("/api/approvals").json() == []

    audit = client.get("/api/audit", params={"thread_id": thread_id}).json()
    kinds = {(r["kind"], r["status"], r["tool"]) for r in audit}
    assert ("decision", "approve", "create_item") in kinds
    assert ("call", "ok", "create_item") in kinds


def test_reject_does_not_execute(client):
    thread_id, _ = start_write(client)
    events = sse_events(
        client.post(
            f"/api/approvals/{thread_id}",
            json={"decisions": [{"type": "reject", "message": "Todavía no"}]},
        ).text
    )
    assert "error" not in [k for k, _ in events]
    audit = client.get("/api/audit", params={"thread_id": thread_id}).json()
    assert ("decision", "reject") in {(r["kind"], r["status"]) for r in audit}
    assert not [r for r in audit if r["kind"] == "call" and r["tool"] == "create_item"]


def test_edit_applies_new_args(client):
    thread_id, _ = start_write(client)
    edited = {"boardId": 1001, "name": "Informe corregido", "columnValues": "{}"}
    client.post(
        f"/api/approvals/{thread_id}", json={"decisions": [{"type": "edit", "args": edited}]}
    )
    audit = client.get("/api/audit", params={"thread_id": thread_id}).json()
    call = next(r for r in audit if r["kind"] == "call" and r["tool"] == "create_item")
    assert "Informe corregido" in call["args"]


@pytest.mark.parametrize("client", [write_turn(board=2002)], indirect=True)
def test_out_of_scope_board_cannot_be_approved(client):
    thread_id, approval = start_write(client)
    assert "2002" not in str(sorted(WRITABLE))
    assert approval["actions"][0]["blocked_reason"]
    r = client.post(f"/api/approvals/{thread_id}", json={"decisions": [{"type": "approve"}]})
    assert r.status_code == 409
    # Rechazar sí se puede, para cerrar la acción pendiente.
    client.post(f"/api/approvals/{thread_id}", json={"decisions": [{"type": "reject"}]})
    assert client.get("/api/approvals").json() == []


def test_decision_count_must_match(client):
    thread_id, _ = start_write(client)
    r = client.post(
        f"/api/approvals/{thread_id}",
        json={"decisions": [{"type": "approve"}, {"type": "approve"}]},
    )
    assert r.status_code == 400
