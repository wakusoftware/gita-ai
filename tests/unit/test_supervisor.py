"""Supervisor multi-agente (7.5): reparto de herramientas, delegación en un especialista de
solo lectura, escrituras con aprobación en el supervisor y nada interno en el chat."""

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from asistente.agent.supervisor import partition
from asistente.api.app import create_app
from asistente.api.runtime import start_runtime
from asistente.llm.factory import ModelProfile
from asistente.settings import LLMProvider, Zone
from tests.unit.test_api import sse_events
from tests.unit.test_jobs import RuleModel, call, clients  # noqa: F401 - fixture


class Script:
    def __init__(self):
        self.sub_tools: list[str] = []
        self.sup_tools: list[str] = []

    async def __call__(self, messages) -> AIMessage:
        system = next((m.text for m in messages if isinstance(m, SystemMessage)), "")
        last = messages[-1]
        if "subagente «" in system:  # especialista
            if isinstance(last, HumanMessage):
                return call("get_board_items_page", {"boardId": 1001})
            return AIMessage("DATO-ESPECIALISTA: 1 tarea bloqueada (id 5001).")
        if isinstance(last, HumanMessage):
            if "crea" in last.text:
                return call("create_item", {"boardId": 1001, "itemName": "Seguimiento"})
            return call("consultar_proyectos", {"pedido": "Tareas bloqueadas en Asignaciones"})
        if isinstance(last, ToolMessage):
            return AIMessage(f"Respuesta: {last.text[:60]}")
        return AIMessage("…")


def make_client(settings, script):
    settings.agent_mode = "supervisor"
    main = ModelProfile(RuleModel(rule=script), LLMProvider.OPENAI, "fake", Zone.EXTERNAL)

    async def factory(s):
        return await start_runtime(s, main=main, fast=main)

    app = create_app(settings, runtime_factory=factory)
    client = TestClient(app)
    client.__enter__()
    client.headers["X-Session-Token"] = app.state.session_token
    return client


class T:
    def __init__(self, name):
        self.name = name


def test_partition_keeps_writes_and_unknown_tools_in_the_supervisor():
    tools = [
        T(n)
        for n in (
            "get_board_items_page",
            "create_item",
            "agenda_combinada",
            "mail_search",
            "mail_send",
            "buscar_documentos",
            "crear_tarea",
            "generar_documento",
            "recordar",
            "list_recordings",
        )
    ]
    connector = {
        "get_board_items_page": "monday",
        "create_item": "monday",
        "mail_search": "carbonio",
        "mail_send": "carbonio",
        "list_recordings": "plaud",
    }.get
    groups, direct = partition(tools, connector, {"create_item", "mail_send", "crear_tarea"})
    names = lambda ts: {t.name for t in ts}  # noqa: E731
    assert names(groups["proyectos"]) == {"get_board_items_page"}
    assert names(groups["agenda"]) == {"agenda_combinada", "list_recordings"}
    assert names(groups["comunicaciones"]) == {"mail_search"}
    assert names(groups["analista"]) == {"buscar_documentos"}
    assert names(direct) == {
        "create_item",
        "mail_send",
        "crear_tarea",
        "generar_documento",
        "recordar",
    }


def test_supervisor_delegates_and_only_its_answer_reaches_the_chat(settings, clients):  # noqa: F811
    client = make_client(settings, Script())
    clients.append(client)
    events = sse_events(client.post("/api/chat", json={"message": "¿qué está bloqueado?"}).text)
    text = "".join(d["text"] for k, d in events if k == "token")
    assert text.startswith("Respuesta: DATO-ESPECIALISTA")
    assert text.count("DATO-ESPECIALISTA") == 1
    started = [d["name"] for k, d in events if k == "tool_start"]
    assert started == ["consultar_proyectos"]  # lo interno del especialista no aparece
    end = next(d for k, d in events if k == "tool_end")
    assert [c["name"] for c in end["sub"]] == ["get_board_items_page"]  # pero sí se lista


def test_writes_stay_in_the_supervisor_with_approval(settings, clients):  # noqa: F811
    client = make_client(settings, Script())
    clients.append(client)
    events = sse_events(client.post("/api/chat", json={"message": "crea la asignación"}).text)
    approval = next(d for k, d in events if k == "approval")
    assert approval["actions"][0]["name"] == "create_item"
