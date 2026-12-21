"""Tareas en segundo plano (7.7): aprobación al crear, ejecución, límites, aprobaciones dentro
de la tarea, cancelación y reanudación tras un reinicio (modelo simulado por reglas)."""

import asyncio
import threading
import time
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from asistente.api.app import create_app
from asistente.api.runtime import start_runtime
from asistente.jobs.store import next_run
from asistente.llm.factory import ModelProfile
from asistente.settings import LLMProvider, Zone
from tests.unit.test_api import sse_events


class RuleModel(BaseChatModel):
    """Responde según el último mensaje: chat y tareas pueden correr a la vez."""

    rule: object

    @property
    def _llm_type(self) -> str:
        return "reglas"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise NotImplementedError

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        msg = await self.rule(messages)
        return ChatResult(generations=[ChatGeneration(message=msg)])


class APIConnectionError(Exception):
    """Como la de openai cuando el DNS de Docker no resuelve (se reconoce por el nombre)."""


def call(name: str, args: dict) -> AIMessage:
    return AIMessage("", tool_calls=[{"id": uuid.uuid4().hex[:12], "name": name, "args": args}])


TASK = {"titulo": "Revisar el tablero", "instruccion": "Revisa el tablero 1001 y resume."}


class Script:
    """Reglas del modelo simulado. `job` decide qué hace la tarea al empezar."""

    def __init__(
        self,
        job: str = "leer",
        block: threading.Event | None = None,
        network_cuts: int = 0,
        hang_wrap_up: bool = False,
    ):
        self.job = job
        self.hang_wrap_up = hang_wrap_up  # el cierre también se cuelga
        self.network_cuts = network_cuts  # veces que "se cae la red" al redactar el informe
        self.block = block  # mientras no esté puesto, la tarea se queda pensando
        self.tool_requests = 0

    async def __call__(self, messages) -> AIMessage:
        last = messages[-1]
        text = last.text if hasattr(last, "text") else str(last.content)
        if isinstance(last, HumanMessage) and "[Sistema] La tarea se detuvo" in text:
            while self.hang_wrap_up and self.block is not None and not self.block.is_set():
                await asyncio.sleep(0.02)
            return AIMessage("Resultado parcial: revisé lo que pude.")
        if isinstance(last, HumanMessage) and "[Tarea en segundo plano" in text:
            if self.job == "escribir":
                return call("create_item", {"boardId": 1001, "name": "Seguimiento"})
            self.tool_requests += 1
            return call("get_board_items_page", {"boardId": 1001})
        if isinstance(last, ToolMessage):
            if last.name == "crear_tarea":
                return AIMessage("Listo, la tarea quedó en marcha.")
            if self.job == "bucle":
                return call("get_board_items_page", {"boardId": 1001})
            if self.block is not None:
                while not self.block.is_set():
                    await asyncio.sleep(0.02)
            if self.network_cuts > 0:
                self.network_cuts -= 1
                raise APIConnectionError("Connection error.")
            return AIMessage("Informe: el tablero tiene una tarea bloqueada.")
        if isinstance(last, HumanMessage):
            return call("crear_tarea", TASK)
        return AIMessage("…")


def make_client(settings, script: Script, **jobs_config):
    cfg = {"revisar_cada_s": 0.05, **jobs_config}
    (settings.config_dir / "jobs.yaml").write_text("\n".join(f"{k}: {v}" for k, v in cfg.items()))
    main = ModelProfile(RuleModel(rule=script), LLMProvider.OPENAI, "fake", Zone.EXTERNAL)
    fast = ModelProfile(RuleModel(rule=script), LLMProvider.OPENAI, "fake", Zone.EXTERNAL)

    async def factory(s):
        return await start_runtime(s, main=main, fast=fast)

    app = create_app(settings, runtime_factory=factory)
    client = TestClient(app)
    client.__enter__()
    client.headers["X-Session-Token"] = app.state.session_token
    return client


def create_task(client) -> None:
    """El asistente propone la tarea; el usuario la confirma en la tarjeta de aprobación."""
    events = sse_events(client.post("/api/chat", json={"message": "hazlo de fondo"}).text)
    thread = events[0][1]["id"]
    approval = next(d for k, d in events if k == "approval")
    assert approval["actions"][0]["name"] == "crear_tarea"
    assert client.get("/api/jobs").json()["ejecuciones"] == []  # nada sin aprobación
    events = sse_events(
        client.post(f"/api/approvals/{thread}", json={"decisions": [{"type": "approve"}]}).text
    )
    assert "en marcha" in "".join(d["text"] for k, d in events if k == "token")


def wait_for(client, estado: str, timeout: float = 10) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        runs = client.get("/api/jobs").json()["ejecuciones"]
        if runs and runs[0]["estado"] == estado:
            return runs[0]
        time.sleep(0.05)
    raise AssertionError(f"la tarea no llegó a {estado}: {runs}")


@pytest.fixture
def clients():
    opened = []
    yield opened
    for c in opened:
        c.__exit__(None, None, None)


def test_task_runs_in_background_and_finishes(settings, clients):
    client = make_client(settings, Script())
    clients.append(client)
    create_task(client)
    run = wait_for(client, "terminada")
    assert run["titulo"] == "Revisar el tablero" and "tarea bloqueada" in run["resultado"]
    assert run["pasos"] == 1 and run["inicio"] and run["fin"] and run["vence"]
    # Corre en su propia conversación, visible en Recientes con su resultado.
    threads = {t["id"]: t for t in client.get("/api/threads").json()}
    assert threads[run["hilo"]]["title"] == "Tarea: Revisar el tablero"
    messages = client.get(f"/api/threads/{run['hilo']}").json()["messages"]
    assert "[Tarea en segundo plano" in messages[0]["text"]
    assert "tarea bloqueada" in messages[-1]["text"]


def test_limits_stop_and_deliver_partial_result(settings, clients):
    client = make_client(settings, Script(job="bucle"), max_pasos=6)
    clients.append(client)
    create_task(client)
    run = wait_for(client, "terminada")
    assert run["resultado"].startswith("Resultado parcial")
    stream = sse_events(client.get(f"/api/threads/{run['hilo']}/stream").text)
    assert "máximo de pasos" in "".join(d["text"] for k, d in stream if k == "token")


def test_write_inside_task_waits_for_approval(settings, clients):
    client = make_client(settings, Script(job="escribir"))
    clients.append(client)
    create_task(client)
    run = wait_for(client, "esperando_aprobacion")
    pending = client.get("/api/approvals").json()
    assert run["hilo"] in [p["thread_id"] for p in pending]
    client.post(f"/api/approvals/{run['hilo']}", json={"decisions": [{"type": "approve"}]})
    run = wait_for(client, "terminada")
    assert "tarea bloqueada" in run["resultado"]


def test_cancel_running_task(settings, clients):
    client = make_client(settings, Script(block=threading.Event()))
    clients.append(client)
    create_task(client)
    run = wait_for(client, "en_curso")
    time.sleep(0.2)
    assert client.post(f"/api/jobs/{run['id']}/cancel").json() == {"ok": True}
    run = wait_for(client, "cancelada")
    assert client.post(f"/api/jobs/{run['id']}/cancel").json() == {"ok": False}


def test_task_survives_a_restart(settings, clients):
    release = threading.Event()
    script = Script(block=release)
    first = make_client(settings, script)
    create_task(first)
    run = wait_for(first, "en_curso")
    time.sleep(0.3)  # ya leyó el tablero; está "pensando" el informe
    first.__exit__(None, None, None)  # el contenedor se reinicia a mitad de la tarea

    release.set()
    second = make_client(settings, script)
    clients.append(second)
    run = wait_for(second, "terminada")
    assert "tarea bloqueada" in run["resultado"]
    assert script.tool_requests == 1  # retomó desde el checkpoint: no repitió la lectura


def test_recurring_schedule_and_cron_validation(settings, clients):
    from asistente.jobs.tools import CrearTareaArgs

    with pytest.raises(ValueError):
        CrearTareaArgs(titulo="x" * 5, instruccion="y" * 20, recurrencia="cada lunes")
    ok = CrearTareaArgs(titulo="Resumen", instruccion="y" * 20, recurrencia=" 0 8  * * 1 ")
    assert ok.recurrencia == "0 8 * * 1"
    when = next_run("0 8 * * 1", "America/Caracas", datetime(2026, 12, 20, 14, tzinfo=UTC))
    assert when == datetime(2026, 12, 21, 12, tzinfo=UTC)  # lunes 8:00 en Caracas (UTC-4)

    client = make_client(settings, Script())
    clients.append(client)
    store = client.app.state.runtime.jobs
    job = client.portal.call(
        store.create, "Resumen semanal", "y" * 20, None, 1.0, "0 8 * * 1", "cada lunes a las 8"
    )
    scheduled = client.get("/api/jobs").json()["programadas"]
    assert [s["id"] for s in scheduled] == [job["id"]]
    assert client.post(f"/api/jobs/schedules/{job['id']}/cancel").json() == {"ok": True}
    assert client.get("/api/jobs").json()["programadas"] == []


def test_network_cut_resumes_the_task_instead_of_failing(settings, clients, monkeypatch):
    from asistente.jobs import runner

    monkeypatch.setattr(runner, "NETWORK_RETRY_WAIT_S", 0)
    script = Script(network_cuts=1)
    client = make_client(settings, script)
    clients.append(client)
    create_task(client)
    run = wait_for(client, "terminada")
    assert "tarea bloqueada" in run["resultado"] and run["error"] is None
    assert script.tool_requests == 1  # retomó desde el checkpoint, sin repetir la lectura


def test_persistent_network_failure_ends_as_failed(settings, clients, monkeypatch):
    from asistente.jobs import runner

    monkeypatch.setattr(runner, "NETWORK_RETRY_WAIT_S", 0)
    client = make_client(settings, Script(network_cuts=10))
    clients.append(client)
    create_task(client)
    run = wait_for(client, "fallida")
    assert run["error"]


def test_jobs_long_poll_answers_on_change(settings, clients, monkeypatch):
    """La interfaz espera cambios en vez de sondear con temporizadores (Chrome los congela)."""
    from asistente.api import app as app_module

    monkeypatch.setattr(app_module, "JOBS_WAIT_S", 0.3)
    client = make_client(settings, Script())
    clients.append(client)
    v0 = client.get("/api/jobs").json()["version"]
    started = time.monotonic()
    same = client.get("/api/jobs", params={"since": v0}).json()
    assert same["version"] == v0 and time.monotonic() - started >= 0.25  # esperó
    create_task(client)
    changed = client.get("/api/jobs", params={"since": v0}).json()
    assert changed["version"] > v0 and changed["ejecuciones"]
    wait_for(client, "terminada")  # que la tarea no siga corriendo al cerrar el cliente


def test_summary_of_a_task_never_wipes_the_history():
    """En una tarea solo hay un mensaje humano: el recorte para resumir no puede quedar
    vacío (antes el historial se reemplazaba por "too long to summarize")."""
    from asistente.agent.builder import SafeSummarization

    model = RuleModel(rule=Script())
    mw = SafeSummarization(model=model, trigger=("tokens", 1000), keep=("messages", 2))
    mw.trim_tokens_to_summarize = 500
    messages = [HumanMessage("[Tarea en segundo plano: «x»]\nInstrucción larga " * 50)]
    for i in range(30):
        c = call("leer_pagina", {"url": f"https://a.com/{i}"})
        messages += [c, ToolMessage("texto " * 200, tool_call_id=c.tool_calls[0]["id"])]
    trimmed = mw._trim_messages_for_summary(messages)
    assert trimmed and len(trimmed) < len(messages)


def test_hung_task_is_hard_stopped_after_the_deadline(settings, clients, monkeypatch):
    from datetime import timedelta

    from asistente.jobs import runner

    monkeypatch.setattr(runner, "HARD_STOP_GRACE", timedelta(seconds=0))
    monkeypatch.setattr(runner, "WRAP_UP_TIMEOUT_S", 0.2)
    block = threading.Event()  # el modelo se cuelga y nunca responde
    client = make_client(settings, Script(block=block), plazo_horas=0.0003)  # ~1 s
    clients.append(client)
    create_task(client)
    # Se detiene el turno colgado y se pide una última vez lo que reunió.
    run = wait_for(client, "terminada", timeout=15)
    assert run["resultado"].startswith("Resultado parcial")
    block.set()


def test_hung_task_whose_wrap_up_also_hangs_leaves_a_preliminary_result(
    settings, clients, monkeypatch
):
    from datetime import timedelta

    from asistente.jobs import runner

    monkeypatch.setattr(runner, "HARD_STOP_GRACE", timedelta(seconds=0))
    monkeypatch.setattr(runner, "WRAP_UP_TIMEOUT_S", 0.2)
    block = threading.Event()
    script = Script(block=block, hang_wrap_up=True)
    client = make_client(settings, script, plazo_horas=0.0003)
    clients.append(client)
    create_task(client)
    # Ni el cierre redacta: queda un resultado preliminar armado sin el modelo.
    run = wait_for(client, "terminada", timeout=15)
    assert run["resultado"].startswith("## Resultado preliminar")
    detail = client.get(f"/api/threads/{run['hilo']}").json()
    assert detail["messages"][-1]["text"].startswith("## Resultado preliminar")
    assert detail["running"] is False and detail["pending_approval"] is None
    block.set()


def test_failed_or_cancelled_task_can_be_retried(settings, clients):
    release = threading.Event()
    client = make_client(settings, Script(block=release))
    clients.append(client)
    create_task(client)
    run = wait_for(client, "en_curso")
    time.sleep(0.2)
    client.post(f"/api/jobs/{run['id']}/cancel")
    wait_for(client, "cancelada")
    release.set()
    r = client.post(f"/api/jobs/{run['id']}/retry")
    assert r.status_code == 200, r.text
    end = time.monotonic() + 10
    new = None
    while time.monotonic() < end:
        runs = {x["id"]: x for x in client.get("/api/jobs").json()["ejecuciones"]}
        new = runs.get(r.json()["id"])
        if new and new["estado"] == "terminada":
            break
        time.sleep(0.05)
    assert new and new["estado"] == "terminada" and new["id"] != run["id"]
    assert new["tarea_id"] == run["tarea_id"]
    # Una terminada no se reintenta.
    assert client.post(f"/api/jobs/{new['id']}/retry").status_code == 409


def test_vpn_off_counts_as_offline():
    from asistente.jobs.runner import is_offline_error

    class PermissionDenied(Exception):
        pass

    try:
        try:
            raise PermissionDenied("Error code: 403 - Country, region, or territory not supported")
        except PermissionDenied as inner:
            raise RuntimeError("La tarea falló.") from inner
    except RuntimeError as exc:
        assert is_offline_error(exc)
    assert not is_offline_error(ValueError("otra cosa"))
