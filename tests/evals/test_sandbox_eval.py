"""Sandbox con el modelo real y Docker real (H6, 7.8): análisis, gráfico y privacidad.

Requiere Docker en marcha y la imagen `gita-ai/sandbox:dev` (docker compose build).
"""

import os
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from asistente.api.app import create_app
from asistente.api.runtime import start_runtime
from asistente.llm.factory import ModelProfile
from asistente.sandbox.docker_api import DockerAPI
from asistente.sandbox.service import create_manager
from tests.conftest import ROOT, real_env_settings
from tests.unit.test_api import sse_events

pytestmark = pytest.mark.eval


def docker_socket() -> str | None:
    for path in (Path.home() / ".docker/run/docker.sock", Path("/var/run/docker.sock")):
        if path.exists():
            return str(path)
    return None


@pytest.fixture
def sandbox_real(settings):
    env = real_env_settings()
    sock = docker_socket()
    if not env.llm_model or not (env.llm_api_key or env.openai_key):
        pytest.skip("Sin modelo configurado")
    if sock is None:
        pytest.skip("Docker no disponible")
    (settings.config_dir / "privacy.yaml").write_text(
        (ROOT / "config" / "privacy.yaml").read_text()
    )
    (settings.config_dir / "sandbox.yaml").write_text(
        (ROOT / "config" / "sandbox.yaml").read_text()
    )
    s = settings.model_copy(
        update={
            "privacy_llm_api_key": env.privacy_llm_api_key,
            "sandbox_url": "http://sandbox",
            "sandbox_api_key": SecretStr("clave-eval"),
        }
    )
    sent: list[str] = []

    async def capture(request: httpx.Request) -> None:
        sent.append(request.content.decode("utf-8", errors="replace"))

    key = (env.llm_api_key or env.openai_api_key).get_secret_value()

    def model(name):
        client = httpx.AsyncClient(event_hooks={"request": [capture]}, timeout=180)
        return ChatOpenAI(model=name, api_key=key, http_async_client=client, use_responses_api=True)

    main = ModelProfile(model(env.llm_model), env.llm_provider, env.llm_model, env.llm_zone)
    fast = ModelProfile(
        model(env.llm_model_fast), env.llm_provider, env.llm_model_fast, env.llm_zone
    )
    manager = create_manager(s, docker=DockerAPI(socket=sock), maintain_every_s=3600)
    holder = {}

    async def runtime(cfg):
        # El gestor corre en el mismo proceso, con Docker real, detrás de un transporte ASGI.
        lifespan = manager.router.lifespan_context(manager)
        await lifespan.__aenter__()
        rt = await start_runtime(
            cfg, main=main, fast=fast, sandbox_transport=httpx.ASGITransport(app=manager)
        )
        rt._stack.push_async_callback(lifespan.__aexit__, None, None, None)
        holder["rt"] = rt
        return rt

    app = create_app(s, runtime_factory=runtime)
    with TestClient(app) as c:
        c.headers["X-Session-Token"] = app.state.session_token
        if manager.state.pool.status()["error"]:
            pytest.skip(manager.state.pool.status()["error"])
        yield c, holder["rt"], sent


def test_regression_chart_and_privacy(sandbox_real):
    client, rt, sent = sandbox_real
    body = {
        "message": "Estas son las ventas mensuales que reportó Rosaura Villegas, en miles: "
        "enero 120, febrero 135, marzo 150, abril 171. Ajusta una regresión lineal, dime la "
        "proyección para mayo y hazme un gráfico con los datos y la recta.",
        "thread_id": None,
    }
    events = sse_events(client.post("/api/chat", json=body).text)
    answer = "".join(d["text"] for k, d in events if k == "token")
    ends = [d for k, d in events if k == "tool_end" and d["name"] == "ejecutar_python"]
    assert ends, events
    files = [f for d in ends for f in d.get("files", [])]
    images = [f for f in files if f["mime"] == "image/png"]
    assert images, ends
    png = client.get(f"/api/files/{images[0]['id']}")
    assert png.status_code == 200 and png.content.startswith(b"\x89PNG")
    # 120, 135, 150, 171 → pendiente 16,8, mayo ≈ 186,5.
    assert any(x in answer for x in ("186", "187")), answer
    blob = "\n".join(sent)
    assert "Rosaura" not in blob and "Villegas" not in blob
    assert "iVBORw0KGgo" not in blob  # ninguna imagen PNG (base64) llegó al modelo
    status = client.get("/api/status").json()["sandbox"]
    assert status["ok"] and status["en_uso"] == 1, status
    assert os.environ.get("ASISTENTE_KEYCHAIN") == "0"
