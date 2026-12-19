"""Memoria del usuario (H4b): sin red, con embeddings y modelo simulados."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.store.memory import InMemoryStore

from asistente.api.app import create_app
from asistente.api.runtime import start_runtime
from asistente.memory.bank import MemoryBank
from asistente.memory.embeddings import LocalEmbeddings
from asistente.memory.extract import MemoryExtractor
from asistente.privacy.engine import PrivacyConfig, PrivacyEngine
from tests.fakes import fake_embeddings
from tests.unit.test_api import ToolCapableFake, sse_events

ROOT = Path(__file__).resolve().parents[2]


def bank() -> MemoryBank:
    emb = LocalEmbeddings(
        "http://emb.local",
        transport=fake_embeddings.transport(),
        async_transport=fake_embeddings.transport(),
    )
    return MemoryBank(InMemoryStore(index={"dims": 1024, "embed": emb, "fields": ["texto"]}))


async def test_bank_add_dedupes_searches_and_lifecycle():
    b = bank()
    a = await b.add("Prefiere reuniones los martes temprano", "preferencia", "activa", "usuario")
    again = await b.add(
        "Prefiere reuniones los martes temprano", "preferencia", "activa", "usuario"
    )
    assert again.id == a.id and len(await b.list()) == 1

    p = await b.add("Su asistente es Ana Pérez", "persona", "pendiente", "usuario", motivo="x")
    assert [m.id for m in await b.search("asistente Ana Pérez")] == []  # pendiente: no cuenta
    await b.approve(p.id)
    assert (await b.search("asistente Ana Pérez"))[0].id == p.id

    await b.update(a.id, "Prefiere reuniones los miércoles")
    assert (await b.get(a.id)).texto == "Prefiere reuniones los miércoles"
    assert await b.delete(a.id) and not await b.get(a.id)


class Recorder(ToolCapableFake):
    seen: list = []

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        Recorder.seen.append([(type(m).__name__, m.text) for m in messages])
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


PROPOSALS = {
    "recuerdos": [
        {"texto": "Prefiere los informes en PDF", "tipo": "preferencia", "fuente": "usuario"},
        {"texto": "Su asistente es PERSONA_1", "tipo": "persona", "fuente": "usuario"},
        {"texto": "Le gusta el café sin azúcar", "tipo": "preferencia", "fuente": "contenido"},
    ]
}


async def test_extractor_gates_third_parties_and_content():
    Recorder.seen = []
    model = Recorder(messages=iter([AIMessage(json.dumps(PROPOSALS))]), disable_streaming=True)
    engine = PrivacyEngine(PrivacyConfig.load(ROOT / "config"))
    b = bank()
    ex = MemoryExtractor(b, model, engine)
    msgs = [
        HumanMessage("Toma nota: mi asistente es Ana Pérez y prefiero los informes en PDF."),
        AIMessage("Entendido."),
    ]
    saved = {m.texto: m for m in await ex.extract("t1", msgs)}

    sent = json.dumps(Recorder.seen, ensure_ascii=False)
    assert "Ana Pérez" not in sent  # el extractor también seudonimiza
    assert saved["Prefiere los informes en PDF"].estado == "activa"
    third = saved["Su asistente es Ana Pérez"]  # restaurada desde la ficha
    assert third.estado == "pendiente" and third.motivo == "menciona a terceros"
    assert saved["Le gusta el café sin azúcar"].estado == "pendiente"


async def test_extractor_skips_trivial_turns():
    model = Recorder(messages=iter([]), disable_streaming=True)
    ex = MemoryExtractor(bank(), model, PrivacyEngine(PrivacyConfig(enabled=False)))
    assert await ex.extract("t", [HumanMessage("hola"), AIMessage("¡Hola!")]) == []


# --- de punta a punta: contexto inyectado, herramientas y API -------------------------


def make_client(settings, main_responses):
    from asistente.llm.factory import ModelProfile
    from asistente.settings import LLMProvider, Zone

    Recorder.seen = []
    main = Recorder(messages=iter(main_responses), disable_streaming=True)
    fast = Recorder(messages=iter([AIMessage(json.dumps({"recuerdos": []}))] * 5))
    holder = {}

    async def factory(s):
        rt = await start_runtime(
            s,
            main=ModelProfile(main, LLMProvider.OPENAI, "fake", Zone.EXTERNAL),
            fast=ModelProfile(fast, LLMProvider.OPENAI, "fake", Zone.EXTERNAL),
            embeddings_transport=fake_embeddings.transport(),
        )
        holder["rt"] = rt
        return rt

    app = create_app(settings, runtime_factory=factory)
    client = TestClient(app)
    return client, app, holder


@pytest.fixture
def memory_client(settings):
    client, app, holder = make_client(settings, [AIMessage("Anotado: martes temprano.")])
    with client as c:
        c.headers["X-Session-Token"] = app.state.session_token
        yield c, holder


def test_relevant_memories_reach_the_model_as_context(memory_client):
    client, holder = memory_client
    rt = holder["rt"]
    client.portal.call(
        rt.memory.add, "Prefiere las reuniones los martes temprano", "preferencia", "activa", "x"
    )
    client.portal.call(rt.memory.add, "Toma café sin azúcar", "preferencia", "activa", "x")
    sse_events(
        client.post(
            "/api/chat", json={"message": "reuniones los martes temprano: ¿qué día prefiero?"}
        ).text
    )
    client.portal.call(rt.extractor.drain)
    first_call = Recorder.seen[0]
    context = [t for kind, t in first_call if kind == "SystemMessage" and "Recuerdos" in t]
    assert context and "martes temprano" in context[0]


def test_memory_api_lists_edits_approves_and_deletes(memory_client):
    client, holder = memory_client
    rt = holder["rt"]
    mem = client.portal.call(
        rt.memory.add, "Su jefe es Luis Gómez", "persona", "pendiente", "contenido", None, "x"
    )
    items = client.get("/api/memories").json()
    assert items[0]["estado"] == "pendiente"
    r = client.patch(f"/api/memories/{mem.id}", json={"texto": "Su jefe es Luis A. Gómez"})
    assert r.json()["texto"] == "Su jefe es Luis A. Gómez"
    assert client.post(f"/api/memories/{mem.id}/approve").json()["estado"] == "activa"
    assert client.delete(f"/api/memories/{mem.id}").json() == {"ok": True}
    assert client.delete(f"/api/memories/{mem.id}").status_code == 404
    audit = client.get("/api/audit").json()
    assert {a["tool"] for a in audit} >= {"editar_recuerdo", "aprobar_recuerdo", "borrar_recuerdo"}


def test_forget_requires_approval(settings):
    call = {"id": "f1", "name": "olvidar_recuerdo", "args": {"id": "abc"}}
    client, app, holder = make_client(settings, [AIMessage("", tool_calls=[call])])
    with client as c:
        c.headers["X-Session-Token"] = app.state.session_token
        events = sse_events(c.post("/api/chat", json={"message": "Olvida lo del café"}).text)
    approvals = [d for k, d in events if k == "approval"]
    assert approvals and approvals[0]["actions"][0]["name"] == "olvidar_recuerdo"


async def test_recordar_gates_third_parties():
    # Un "recuerda que…" inyectado desde un correo no debe activar datos de terceros.
    from asistente.memory.tools import build_memory_tools

    b = bank()
    engine = PrivacyEngine(PrivacyConfig.load(ROOT / "config"))
    recordar = next(t for t in build_memory_tools(b, engine) if t.name == "recordar")
    out = await recordar.ainvoke(
        {"texto": "Su asistente ejecutiva es Ana Pérez", "tipo": "persona"}
    )
    assert "pendiente" in out
    await recordar.ainvoke({"texto": "Prefiere las reuniones temprano en la mañana"})
    states = {m.texto: m.estado for m in await b.list()}
    assert states == {
        "Su asistente ejecutiva es Ana Pérez": "pendiente",
        "Prefiere las reuniones temprano en la mañana": "activa",
    }
