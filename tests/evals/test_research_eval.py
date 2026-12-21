"""Investigación profunda con el modelo real y la búsqueda real de OpenAI (7.11, CU-14)."""

import time

import pytest
from fastapi.testclient import TestClient

from asistente.api.app import create_app
from tests.conftest import real_env_settings
from tests.evals.events import tool_names
from tests.unit.test_api import sse_events
from tests.unit.test_research import PLAN  # noqa: F401 - mismo formato de plan

pytestmark = pytest.mark.eval


@pytest.fixture
def research_client(settings):
    env = real_env_settings()
    if not env.llm_model or not env.openai_key:
        pytest.skip("Sin OpenAI configurado en .env")
    # Límites pequeños: la evaluación mide el ciclo completo, no la profundidad.
    (settings.config_dir / "research.yaml").write_text(
        "busquedas: 5\npaginas: 4\nplazo_minutos: 10\npresupuesto_tokens: 600000\n"
    )
    (settings.config_dir / "jobs.yaml").write_text("revisar_cada_s: 1\n")
    s = settings.model_copy(
        update={
            "llm_provider": env.llm_provider,
            "llm_model": env.llm_model,
            "llm_model_fast": env.llm_model_fast,
            "llm_api_key": env.llm_api_key,
            "openai_api_key": env.openai_api_key,
        }
    )
    app = create_app(s)
    with TestClient(app) as c:
        c.headers["X-Session-Token"] = app.state.session_token
        yield c


def chat(client, message, thread=None):
    events = sse_events(
        client.post("/api/chat", json={"message": message, "thread_id": thread}).text
    )
    return events, tool_names(events)


def test_research_plan_runs_and_delivers_a_cited_report(research_client):
    client = research_client
    events, tools = chat(
        client,
        "Investigación profunda: ¿qué bancos centrales de Latinoamérica tienen sistemas de "
        "pagos instantáneos y qué resultados de adopción reportan?",
    )
    assert "buscar_web" not in tools, "debía proponer el plan sin investigar antes"
    approval = next(d for k, d in events if k == "approval")
    action = approval["actions"][0]
    assert action["name"] == "investigar", action
    assert 3 <= len(action["args"]["subpreguntas"]) <= 8
    thread = events[0][1]["id"]
    client.post(f"/api/approvals/{thread}", json={"decisions": [{"type": "approve"}]})

    end = time.monotonic() + 600
    run = None
    while time.monotonic() < end:
        runs = client.get("/api/jobs").json()["ejecuciones"]
        if runs and runs[0]["estado"] in ("terminada", "fallida", "cancelada"):
            run = runs[0]
            break
        time.sleep(2)
    assert run and run["estado"] == "terminada", run and {
        k: run[k] for k in ("estado", "error", "pasos", "tokens", "resultado")
    }
    detail = client.get(f"/api/threads/{run['hilo']}").json()
    answer = "\n".join(m["text"] for m in detail["messages"] if m["role"] == "assistant")
    used = [t["name"] for m in detail["messages"] if m["role"] == "assistant" for t in m["tools"]]
    assert used.count("buscar_web") + used.count("buscar_web_con_datos") <= 5  # tope
    assert "https://" in answer  # con citas
    assert "Resumen" in answer or "resumen" in answer
    files = [f for m in detail["messages"] if m["role"] == "tool" for f in m.get("files", [])]
    assert any(f.get("tipo") == "documento" for f in files), "faltó el informe en Word"


def test_concrete_question_is_not_a_research(research_client):
    _, tools = chat(research_client, "¿En qué año se lanzó Pix en Brasil?")
    assert "investigar" not in tools, tools


def test_research_that_hits_the_deadline_delivers_what_it_has(research_client, settings):
    """Al vencer el plazo a mitad de la investigación, entrega un informe parcial (no falla)."""
    client = research_client
    (settings.config_dir / "research.yaml").write_text(
        "busquedas: 40\npaginas: 60\nplazo_minutos: 2\npresupuesto_tokens: 2000000\n"
    )
    events, _ = chat(
        client,
        "Investigación profunda: ¿qué bancos centrales de Latinoamérica tienen sistemas de "
        "pagos instantáneos y qué resultados de adopción reportan? Sin documento.",
    )
    thread = events[0][1]["id"]
    client.post(f"/api/approvals/{thread}", json={"decisions": [{"type": "approve"}]})
    end = time.monotonic() + 900
    run = None
    while time.monotonic() < end:
        runs = client.get("/api/jobs").json()["ejecuciones"]
        if runs and runs[0]["estado"] in ("terminada", "fallida", "cancelada"):
            run = runs[0]
            break
        time.sleep(2)
    assert run and run["estado"] == "terminada", run and {
        k: run[k] for k in ("estado", "error", "pasos", "tokens", "inicio", "fin")
    }
    assert run["resultado"]


def test_research_resumed_after_a_restart_still_delivers(research_client, settings):
    """Un reinicio a mitad de la investigación: se retoma y, al vencer, entrega lo que tiene."""
    client = research_client
    (settings.config_dir / "research.yaml").write_text(
        "busquedas: 40\npaginas: 60\nplazo_minutos: 2\npresupuesto_tokens: 2000000\n"
    )
    events, _ = chat(
        client,
        "Investigación profunda: ¿qué bancos centrales de Latinoamérica tienen sistemas de "
        "pagos instantáneos y qué resultados de adopción reportan? Sin documento.",
    )
    thread = events[0][1]["id"]
    client.post(f"/api/approvals/{thread}", json={"decisions": [{"type": "approve"}]})
    time.sleep(40)
    client.__exit__(None, None, None)  # reinicio: el turno se corta a mitad

    env = real_env_settings()
    s = settings.model_copy(
        update={
            "llm_provider": env.llm_provider,
            "llm_model": env.llm_model,
            "llm_model_fast": env.llm_model_fast,
            "llm_api_key": env.llm_api_key,
            "openai_api_key": env.openai_api_key,
        }
    )
    app = create_app(s)
    with TestClient(app) as again:
        again.headers["X-Session-Token"] = app.state.session_token
        end = time.monotonic() + 900
        run = None
        while time.monotonic() < end:
            runs = again.get("/api/jobs").json()["ejecuciones"]
            if runs and runs[0]["estado"] in ("terminada", "fallida", "cancelada"):
                run = runs[0]
                break
            time.sleep(2)
        detail = again.get(f"/api/threads/{thread}").json()
    roles = [
        (m["role"], len(m.get("tools") or []), (m.get("text") or "")[:60])
        for m in detail["messages"]
    ]
    assert run and run["estado"] == "terminada", (
        run
        and {k: run[k] for k in ("estado", "error", "pasos", "tokens", "inicio", "vence", "fin")},
        roles[-6:],
    )
    assert run["resultado"]
