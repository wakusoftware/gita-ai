"""Investigación profunda (7.11, CU-14): plan aprobado → tarea con sus propios límites de
búsquedas y páginas, en su propia conversación, con informe al final."""

import time

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from asistente.api.app import create_app
from asistente.api.runtime import start_runtime
from asistente.llm.factory import ModelProfile
from asistente.settings import LLMProvider, Zone
from tests.unit.test_api import sse_events
from tests.unit.test_jobs import RuleModel, call, clients  # noqa: F401 - fixture
from tests.unit.test_web import searxng_transport

PLAN = {
    "titulo": "Pagos instantáneos en la región",
    "pregunta": "¿Cómo adoptaron los bancos centrales de la región los pagos instantáneos?",
    "subpreguntas": ["¿Qué países tienen sistema?", "¿Qué resultados reportan?"],
    "fuentes_internas": False,
    "documento": "ninguno",
}


class Script:
    def __init__(self):
        self.tools: list[dict] = []
        self.searches = 0
        self.limit_notice = ""

    async def __call__(self, messages) -> AIMessage:
        last = messages[-1]
        text = last.text if hasattr(last, "text") else str(last.content)
        if isinstance(last, HumanMessage) and text.startswith("[Investigación profunda"):
            # Como el modelo real: si `investigar` estuviera disponible, la volvería a lanzar.
            if any(t.get("name") == "investigar" for t in self.tools):
                return call("investigar", PLAN)
            return call("buscar_web", {"consulta": "pagos instantáneos bancos centrales"})
        if isinstance(last, ToolMessage) and last.name == "investigar":
            return AIMessage("Listo, la investigación quedó en marcha.")
        if isinstance(last, ToolMessage) and last.name == "buscar_web":
            if "Límite de búsquedas" in last.text:
                self.limit_notice = last.text
                return AIMessage(
                    "**Resumen ejecutivo**: informe con lo reunido [uno](https://uno.com/a)."
                )
            self.searches += 1
            return call("buscar_web", {"consulta": f"pagos instantáneos {self.searches}"})
        if isinstance(last, HumanMessage):
            return call("investigar", PLAN)
        return AIMessage("…")


class ToolAwareModel(RuleModel):
    """Registra qué herramientas se le ofrecen en cada llamada."""

    def bind_tools(self, tools, **kwargs):
        self.rule.tools = [{"name": getattr(t, "name", None)} for t in tools]
        return self


def make_client(settings, script):
    (settings.config_dir / "web.yaml").write_text("proveedor: searxng\n")
    (settings.config_dir / "research.yaml").write_text("busquedas: 3\npaginas: 2\n")
    (settings.config_dir / "jobs.yaml").write_text("revisar_cada_s: 0.05\n")
    settings.searxng_url = "http://searxng:8080"
    model = ModelProfile(ToolAwareModel(rule=script), LLMProvider.OPENAI, "fake", Zone.EXTERNAL)
    calls: list = []

    async def factory(s):
        return await start_runtime(
            s, main=model, fast=model, web_transport=searxng_transport(calls)
        )

    app = create_app(settings, runtime_factory=factory)
    client = TestClient(app)
    client.__enter__()
    client.headers["X-Session-Token"] = app.state.session_token
    return client, calls


def test_plan_approval_launches_research_with_its_own_limits(settings, clients):  # noqa: F811
    script = Script()
    client, calls = make_client(settings, script)
    clients.append(client)
    events = sse_events(
        client.post("/api/chat", json={"message": "Investigación profunda: pagos"}).text
    )
    approval = next(d for k, d in events if k == "approval")
    assert approval["actions"][0]["name"] == "investigar"
    assert approval["actions"][0]["args"]["subpreguntas"] == PLAN["subpreguntas"]
    assert client.get("/api/jobs").json()["ejecuciones"] == []  # nada sin aprobar
    thread = events[0][1]["id"]
    client.post(f"/api/approvals/{thread}", json={"decisions": [{"type": "approve"}]})

    end = time.monotonic() + 10
    while time.monotonic() < end:
        runs = client.get("/api/jobs").json()["ejecuciones"]
        if runs and runs[0]["estado"] == "terminada":
            break
        time.sleep(0.05)
    run = runs[0]
    assert run["estado"] == "terminada", run
    assert run["tipo"] == "investigacion"
    assert len(calls) == 3  # el tope de config/research.yaml, no más
    assert "Límite de búsquedas" in script.limit_notice
    assert "Resumen ejecutivo" in run["resultado"]
    # En la misma conversación donde se pidió: ninguna conversación nueva.
    assert run["hilo"] == thread
    assert len(client.get("/api/threads").json()) == 1
    detail = client.get(f"/api/threads/{thread}").json()
    texts = [m["text"] for m in detail["messages"] if m["role"] == "user"]
    assert texts[0] == "Investigación profunda: pagos"
    brief = texts[1]
    assert brief.startswith(f"[Investigación profunda: «{PLAN['titulo']}»]")
    assert "¿Qué países tienen sistema?" in brief and "3 búsquedas" in brief
    # Terminada la investigación, el chat sigue normal en esa conversación (sin topes).
    events = sse_events(
        client.post("/api/chat", json={"message": "gracias", "thread_id": thread}).text
    )
    assert not [d for k, d in events if k == "error"]


def test_chat_searches_are_not_limited_by_research_quota(settings, clients):  # noqa: F811
    from asistente.research.tools import WebQuota

    class Jobs:
        async def active_run_by_thread(self, thread):
            return None

    quota = WebQuota(Jobs())
    import asyncio

    assert all(asyncio.run(quota.take("chat", "busquedas")) is None for _ in range(100))


def test_research_deadline_is_capped_at_two_hours(tmp_path):
    from asistente.research.tools import ResearchConfig

    (tmp_path / "research.yaml").write_text("plazo_minutos: 600\n")
    assert ResearchConfig.load(tmp_path).plazo_minutos == 120
    assert ResearchConfig.load(tmp_path / "nada").plazo_minutos == 120
