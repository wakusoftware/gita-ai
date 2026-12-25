"""API de punta a punta con un modelo simulado y el servidor Monday falso."""

import json

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from asistente.api.app import TOKEN_PLACEHOLDER, create_app
from asistente.api.runtime import start_runtime
from asistente.llm.factory import ModelProfile
from asistente.settings import LLMProvider, Zone


class ToolCapableFake(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def profile(responses: list[AIMessage]) -> ModelProfile:
    model = ToolCapableFake(messages=iter(responses), disable_streaming=True)
    return ModelProfile(model, LLMProvider.OPENAI, "fake", Zone.EXTERNAL)


def scripted_turn() -> list[AIMessage]:
    return [
        AIMessage(
            "",
            tool_calls=[{"id": "c1", "name": "get_board_items_page", "args": {"boardId": 1001}}],
        ),
        AIMessage("El proyecto tiene una tarea bloqueada: Pruebas de carga."),
    ]


@pytest.fixture
def client(settings):
    main, fast = profile(scripted_turn()), profile([AIMessage("resumen")])

    async def factory(s):
        return await start_runtime(s, main=main, fast=fast)

    settings.web_dist.mkdir(parents=True)
    (settings.web_dist / "index.html").write_text(
        f'<meta name="session-token" content="{TOKEN_PLACEHOLDER}">'
    )
    app = create_app(settings, runtime_factory=factory)
    with TestClient(app) as c:
        c.headers["X-Session-Token"] = app.state.session_token
        yield c


def sse_events(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in fields:
            events.append((fields["event"], json.loads(fields.get("data", "{}"))))
    return events


def test_requires_session_token(client):
    r = client.get("/api/status", headers={"X-Session-Token": "otro"})
    assert r.status_code == 401


def test_index_injects_session_token(client):
    html = client.get("/").text
    assert TOKEN_PLACEHOLDER not in html
    assert client.headers["X-Session-Token"] in html


def test_dns_rebinding_host_is_rejected(client):
    """Un dominio ajeno que resuelve a 127.0.0.1 no recibe la página con el token."""
    token = client.headers["X-Session-Token"]
    for host in ("evil.example", "evil.example:8787", "192.168.1.20:8787"):
        r = client.get("/", headers={"Host": host})
        assert r.status_code == 403, host
        assert token not in r.text
        assert client.get("/api/status", headers={"Host": host}).status_code == 403
    for host in ("127.0.0.1:8787", "localhost:8787", "[::1]:8787", "localhost"):
        assert client.get("/", headers={"Host": host}).status_code == 200, host


def test_foreign_origin_cannot_change_anything(client):
    body = {"message": "hola"}
    r = client.post("/api/chat", json=body, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/chat", json=body, headers={"Origin": "null"})
    assert r.status_code == 403


def test_hostname_parsing():
    from asistente.api.local_only import hostname

    assert hostname("LOCALHOST:8787") == "localhost"
    assert hostname("[::1]:8787") == "::1"
    assert hostname("::1") == "::1"
    assert hostname("127.0.0.1") == "127.0.0.1"


def test_status_reports_connectors_and_model(client):
    body = client.get("/api/status").json()
    assert body["model"] == {"provider": "openai", "name": "fake"}
    monday = next(c for c in body["connectors"] if c["name"] == "monday")
    assert monday["state"] == "ok"
    assert monday["unclassified"] == ["brand_new_tool"]


def test_chat_streams_tool_trace_and_answer(client):
    r = client.post("/api/chat", json={"message": "¿Cómo va el proyecto Core?"})
    assert r.status_code == 200
    events = sse_events(r.text)
    kinds = [k for k, _ in events]
    assert kinds[0] == "thread" and kinds[-1] == "done"
    assert "error" not in kinds

    start = next(d for k, d in events if k == "tool_start")
    assert start["name"] == "get_board_items_page" and start["connector"] == "monday"
    end = next(d for k, d in events if k == "tool_end")
    assert end["ok"] and end["chars"] > 0
    answer = "".join(d["text"] for k, d in events if k == "token")
    assert "Pruebas de carga" in answer

    thread_id = events[0][1]["id"]
    assert [t["id"] for t in client.get("/api/threads").json()] == [thread_id]
    messages = client.get(f"/api/threads/{thread_id}").json()["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "tool", "assistant"]
    assert messages[1]["tools"][0]["connector"] == "monday"


def test_unknown_thread_is_404(client):
    assert client.get("/api/threads/nope").status_code == 404


def test_generated_files_need_session_and_download_safely(client):
    rt = client.app.state.runtime
    png = rt.files.save("grafico-1.png", b"\x89PNG", "sandbox", None)
    xlsx = rt.files.save("tabla.xlsx", b"PK", "sandbox", None)
    r = client.get(f"/api/files/{png.id}")
    assert r.status_code == 200 and r.content == b"\x89PNG"
    assert r.headers["content-type"] == "image/png"
    assert r.headers["content-disposition"].startswith("inline")
    assert r.headers["x-content-type-options"] == "nosniff"
    r = client.get(f"/api/files/{xlsx.id}")
    assert r.headers["content-disposition"].startswith("attachment")
    assert client.get("/api/files/no-existe").status_code == 404
    anon = client.get(f"/api/files/{png.id}", headers={"X-Session-Token": "x"})
    assert anon.status_code == 401
    status = client.get("/api/status").json()
    assert status["sandbox"] == {"enabled": False}


def test_finished_turn_can_be_followed_and_threads_report_running(client):
    r = client.post("/api/chat", json={"message": "¿Cómo va Portal Clientes?"})
    tid = next(d["id"] for k, d in sse_events(r.text) if k == "thread")
    # Quien recarga la página puede retomar el turno (aquí ya terminado) sin repetirlo.
    again = sse_events(client.get(f"/api/threads/{tid}/stream").text)
    assert [k for k, _ in again][-1] == "done" and any(k == "token" for k, _ in again)
    thread = client.get(f"/api/threads/{tid}").json()
    assert thread["running"] is False and thread["messages"][0]["role"] == "user"
    assert all(t["running"] is False for t in client.get("/api/threads").json())
    assert client.post(f"/api/threads/{tid}/stop").json() == {"stopped": False}
    assert client.get("/api/threads/otro/stream").status_code == 404


def test_startup_screen_while_services_connect(settings, monkeypatch):
    """El servidor responde enseguida: /api/health informa el paso y el resto espera (503)."""
    import threading
    import time

    from asistente.api import app as app_module

    async def no_dns(_settings):
        return None

    monkeypatch.setattr(app_module, "wait_for_dns", no_dns)
    gate = threading.Event()
    main, fast = profile(scripted_turn()), profile([AIMessage("resumen")])

    async def slow_factory(s, progress):
        import asyncio

        progress("Conectando con Monday")
        while not gate.is_set():
            await asyncio.sleep(0.01)
        return await start_runtime(s, main=main, fast=fast, progress=progress)

    app = create_app(settings, runtime_factory=slow_factory, background_start=True)
    with TestClient(app) as c:
        c.headers["X-Session-Token"] = app.state.session_token
        for _ in range(100):
            if c.get("/api/health").json()["paso"] == "Conectando con Monday":
                break
            time.sleep(0.01)
        health = c.get("/api/health").json()
        assert health["listo"] is False and health["paso"] == "Conectando con Monday"
        assert health["error"] is None and health["asistente"]
        assert c.get("/api/status").status_code == 503
        gate.set()
        for _ in range(500):
            if c.get("/api/health").json()["listo"]:
                break
            time.sleep(0.01)
        assert c.get("/api/health").json()["listo"] is True
        assert c.get("/api/status").status_code == 200


def test_correction_in_the_same_turn_keeps_one_version(settings):
    """La marca de turno llega a las herramientas a través del agente (LangGraph)."""
    doc = {
        "formato": "md",
        "titulo": "Informe",
        "bloques": [{"tipo": "parrafo", "texto": "Hola"}],
    }
    main = profile(
        [
            AIMessage("", tool_calls=[{"id": "d1", "name": "generar_documento", "args": doc}]),
            AIMessage("", tool_calls=[{"id": "d2", "name": "generar_documento", "args": doc}]),
            AIMessage("Listo."),
        ]
    )

    async def factory(s):
        return await start_runtime(s, main=main, fast=profile([AIMessage("x")]))

    app = create_app(settings, runtime_factory=factory)
    with TestClient(app) as c:
        c.headers["X-Session-Token"] = app.state.session_token
        events = sse_events(c.post("/api/chat", json={"message": "informe"}).text)
    files = [f for k, d in events if k == "tool_end" for f in d.get("files", [])]
    # Dos entregas de la misma versión: la interfaz muestra solo la última.
    assert [(f["nombre"], f["version"]) for f in files] == [("Informe.md", 1)] * 2


def test_compromisos_endpoints_dismiss_and_restore(client):
    """«No aplica» desde la vista Briefing: id validado y auditado."""
    seen: list = []

    class Reviews:
        async def dismiss(self, cid, texto=""):
            seen.append(("no_aplica", cid))

        async def restore(self, cid):
            seen.append(("restaurar", cid))

    class Follow:
        reviews = Reviews()

        async def review(self, dias=None, today=None):
            return {"ok": True, "compromisos": [], "dias": dias}

    rt = client.app.state.runtime
    rt.followup = Follow()
    assert client.get("/api/compromisos?dias=500").json()["dias"] == 120
    assert client.post("/api/compromisos/0123456789abcdef/no-aplica").json() == {"ok": True}
    assert client.delete("/api/compromisos/0123456789abcdef/no-aplica").status_code == 200
    assert client.post("/api/compromisos/..%2Fx/no-aplica").status_code in (400, 404)
    assert client.post("/api/compromisos/ZZZ/no-aplica").status_code == 400
    assert seen == [("no_aplica", "0123456789abcdef"), ("restaurar", "0123456789abcdef")]


def test_briefing_speak_sends_only_the_counts_text(client):
    """«Escúchalo»: a la síntesis va el texto de conteos, no el briefing con nombres."""
    from urllib.parse import unquote

    seen: list[str] = []

    class Speech:
        async def stream(self, text_future):
            seen.append(await text_future)
            yield b"\x00\x00" * 10

    class Store:
        async def dates(self):
            return []

    class Brief:
        import zoneinfo

        tz = zoneinfo.ZoneInfo("America/Caracas")
        store = Store()

        async def stop(self):  # el cierre de la app detiene el programador
            return None

        async def latest(self):
            return {
                "destacado": "Prepara el comité con Rosaura Villegas.",
                "dia": {"agenda": {"ok": True, "eventos": [
                    {"titulo": "Comité con Rosaura Villegas", "solapa": False}]}},
            }  # fmt: skip

    rt = client.app.state.runtime
    rt.speech, rt.briefing = Speech(), Brief()
    r = client.post("/api/briefing/speak")
    assert r.status_code == 200 and r.content == b"\x00\x00" * 10
    assert "Hoy tienes una reunión." in seen[0]
    assert "Rosaura" not in seen[0] and "Rosaura" not in unquote(r.headers["X-Voz-Texto"])


def test_empty_model_answer_is_reported(settings):
    """Spec 14, «Fallos»: si el modelo no escribe nada, el usuario lo sabe."""
    from asistente.api.app import EMPTY_ANSWER

    main, fast = profile([AIMessage("")]), profile([AIMessage("resumen")])

    async def factory(s):
        return await start_runtime(s, main=main, fast=fast)

    settings.web_dist.mkdir(parents=True)
    (settings.web_dist / "index.html").write_text(TOKEN_PLACEHOLDER)
    app = create_app(settings, runtime_factory=factory)
    with TestClient(app) as c:
        c.headers["X-Session-Token"] = app.state.session_token
        events = sse_events(c.post("/api/chat", json={"message": "hola"}).text)
    text = "".join(d["text"] for k, d in events if k == "token")
    assert text == EMPTY_ANSWER


def test_strategy_endpoints(client):
    """H10: vista sin modelo, descartar con id validado y auditado, y alineación fijada."""
    seen: list = []

    class Strategy:
        async def view(self, fresh=False):
            return {"ok": True, "agenda": [], "fresh": fresh}

        async def dismiss(self, sid):
            seen.append(("descartar", sid))

        async def restore(self, sid):
            seen.append(("restaurar", sid))

        async def fix_alignment(self, project, initiative):
            seen.append(("alinear", project, initiative))

    client.app.state.runtime.strategy = Strategy()
    assert client.get("/api/estrategia?fresh=true").json()["fresh"] is True
    assert client.post("/api/estrategia/0123456789abcdef/descartar").json() == {"ok": True}
    assert client.delete("/api/estrategia/0123456789abcdef/descartar").status_code == 200
    assert client.post("/api/estrategia/ZZZ/descartar").status_code == 400
    ok = client.post("/api/estrategia/alineacion", json={"proyecto": "123", "iniciativa": "17"})
    assert ok.status_code == 200
    bad = client.post("/api/estrategia/alineacion", json={"proyecto": "x;", "iniciativa": "17"})
    assert bad.status_code == 422
    assert seen == [
        ("descartar", "0123456789abcdef"),
        ("restaurar", "0123456789abcdef"),
        ("alinear", "123", "17"),
    ]
    actions = [r["tool"] for r in client.get("/api/audit").json()]
    assert "sugerencia_descartada" in actions and "alineacion_fijada" in actions


def test_weekly_review_endpoints(client):
    """GET /api/semana y exportación a Word (sin modelo, auditada)."""

    class Strategy:
        async def weekly(self, fresh=False):
            return {
                "ok": True, "desde": "2026-12-21", "hasta": "2026-12-25", "base": None,
                "detalle": "", "radar_alto": 0, "prioridades": [], "proxima_semana": [],
                "proyectos": {"avanzaron": [], "se_atrasaron": [], "mejoraron": [],
                              "avanzaron_total": 0, "se_atrasaron_total": 0, "mejoraron_total": 0},
                "reuniones": {"eventos": 0, "horas": 0, "grabadas": 0, "compromisos_nuevos": 0,
                              "sin_tarea": 0},
                "asignaciones": {"pendientes": 0, "vencidas": 0},
            }  # fmt: skip

    client.app.state.runtime.strategy = Strategy()
    assert client.get("/api/semana").json()["hasta"] == "2026-12-25"
    entry = client.post("/api/semana/documento").json()
    assert entry["nombre"] == "revision-semanal-2026-12-25.docx"
    got = client.get(f"/api/files/{entry['id']}")
    assert got.status_code == 200 and got.content[:2] == b"PK"
    assert "revision_semanal_exportada" in [r["tool"] for r in client.get("/api/audit").json()]
