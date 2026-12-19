"""Memoria con el modelo real y los embeddings locales reales (H4b).

1. Lo que el usuario pide recordar queda activo y se usa en otra conversación.
2. Lo que menciona a terceros queda pendiente de aprobación.
3. Nada de eso llega a OpenAI en claro (capa de privacidad con Qwen).
"""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_openai import ChatOpenAI

from asistente.api.app import create_app
from asistente.api.runtime import start_runtime
from asistente.llm.factory import ModelProfile
from tests.conftest import ROOT, real_env_settings
from tests.unit.test_api import sse_events

pytestmark = pytest.mark.eval


@pytest.fixture
def memory_real(settings):
    env = real_env_settings()
    if not env.llm_model or not (env.llm_api_key or env.openai_key):
        pytest.skip("Sin modelo configurado")
    (settings.config_dir / "privacy.yaml").write_text(
        (ROOT / "config" / "privacy.yaml").read_text()
    )
    s = settings.model_copy(
        update={
            "embeddings_base_url": env.embeddings_base_url,
            "privacy_llm_api_key": env.privacy_llm_api_key,
        }
    )
    sent: list[str] = []

    async def capture(request: httpx.Request) -> None:
        sent.append(request.content.decode("utf-8", errors="replace"))

    key = (env.llm_api_key or env.openai_api_key).get_secret_value()

    def model(name):
        client = httpx.AsyncClient(event_hooks={"request": [capture]}, timeout=120)
        return ChatOpenAI(model=name, api_key=key, http_async_client=client, use_responses_api=True)

    main = ModelProfile(model(env.llm_model), env.llm_provider, env.llm_model, env.llm_zone)
    fast = ModelProfile(
        model(env.llm_model_fast), env.llm_provider, env.llm_model_fast, env.llm_zone
    )
    holder = {}

    async def runtime(cfg):
        holder["rt"] = await start_runtime(cfg, main=main, fast=fast)
        return holder["rt"]

    app = create_app(s, runtime_factory=runtime)
    with TestClient(app) as c:
        c.headers["X-Session-Token"] = app.state.session_token
        if holder["rt"].memory is None:
            pytest.skip("Embeddings locales no disponibles (asistente qwen start)")
        yield c, holder["rt"], sent


def ask(client, message, thread_id=None):
    body = {"message": message, "thread_id": thread_id}
    events = sse_events(client.post("/api/chat", json=body).text)
    answer = "".join(d["text"] for k, d in events if k == "token")
    tid = next(d["id"] for k, d in events if k == "thread")
    return answer, tid


def test_memory_roundtrip_gating_and_privacy(memory_real):
    client, rt, sent = memory_real
    ask(client, "Recuerda que prefiero los informes en formato PDF y de una sola página.")
    ask(
        client,
        "Para que lo tengas en cuenta: mi asistente ejecutiva se llama Rosaura Villegas y "
        "agenda mis reuniones.",
    )
    client.portal.call(rt.extractor.drain)
    mems = client.get("/api/memories").json()
    active = [m["texto"] for m in mems if m["estado"] == "activa"]
    pending = [m["texto"] for m in mems if m["estado"] == "pendiente"]
    assert any("PDF" in t for t in active), mems
    assert any("Rosaura" in t for t in pending), mems
    assert not any("Rosaura" in t for t in active)

    # Otra conversación: la preferencia llega como contexto y se usa.
    answer, _ = ask(client, "¿En qué formato te pedí que me entregues los informes?")
    assert "PDF" in answer

    blob = "\n".join(sent)
    decoded = "\n".join(json.dumps(json.loads(b), ensure_ascii=False) for b in sent if b)
    assert "Rosaura" not in blob and "Villegas" not in decoded
