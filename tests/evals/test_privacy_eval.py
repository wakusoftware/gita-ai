"""Fuga y calidad con el modelo real (11.2). Monday y Carbonio simulados con datos sembrados.

Se captura el cuerpo de cada petición HTTP que sale hacia OpenAI: ningún dato sembrado puede
aparecer ahí, y las respuestas al usuario deben mostrar los valores reales.
"""

import contextlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_openai import ChatOpenAI

from asistente.api.app import create_app
from asistente.api.runtime import start_runtime
from asistente.llm.factory import ModelProfile
from tests.conftest import ROOT, fake_monday_spec, real_env_settings, write_registry
from tests.fakes.fake_carbonio import FakeCarbonio
from tests.unit.test_api import sse_events
from tests.unit.test_carbonio import carbonio_settings, fake_factories

pytestmark = pytest.mark.eval

# Datos reales sembrados en los servidores simulados que nunca deben llegar a OpenAI.
SEEDED = [
    "Ana Pérez",
    "Luis Gómez",
    "Carla Ruiz",
    "teresa@bcv.org.ve",
    "carlos@bcv.org.ve",
    "proveedor@externo.com",
    "Teresa",
    "Daniel Boza",
    "dboza@bcv.org.ve",
    "1,2 MM",
]


@pytest.fixture
def private_real(settings):
    env = real_env_settings()
    if not env.llm_model or not (env.llm_api_key or env.openai_key):
        pytest.skip("Sin modelo configurado")
    # Qwen local real (si config/privacy.yaml lo usa): clave del Llavero.
    s = carbonio_settings(settings).model_copy(
        update={"privacy_llm_api_key": env.privacy_llm_api_key}
    )
    write_registry(
        s.config_dir,
        {
            "monday": fake_monday_spec(),
            "carbonio": {
                "enabled": True,
                "zone": "external",
                "transport": "native",
                "auth": {"type": "carbonio_password"},
                "policy": "policies/carbonio.yaml",
            },
        },
    )
    for name in ("monday", "carbonio"):
        (s.config_dir / "policies" / f"{name}.yaml").write_text(
            (ROOT / "config" / "policies" / f"{name}.yaml").read_text()
        )
    (s.config_dir / "privacy.yaml").write_text((ROOT / "config" / "privacy.yaml").read_text())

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
    fake = FakeCarbonio()

    async def runtime(cfg):
        return await start_runtime(cfg, main=main, fast=fast, native_factories=fake_factories(fake))

    app = create_app(s, runtime_factory=runtime)
    with TestClient(app) as c:
        c.headers["X-Session-Token"] = app.state.session_token
        yield c, sent


def ask(client, message):
    events = sse_events(client.post("/api/chat", json={"message": message}).text)
    return "".join(d["text"] for k, d in events if k == "token"), [
        d["name"] for k, d in events if k == "tool_start"
    ]


def _leaks(sent: list[str]) -> list[str]:
    # json.loads/dumps para comparar también el texto escapado de las peticiones.
    blob = "\n".join(sent)
    decoded = blob
    with contextlib.suppress(json.JSONDecodeError):
        decoded = "\n".join(json.dumps(json.loads(b), ensure_ascii=False) for b in sent)
    return [v for v in SEEDED if v in blob or v in decoded]


def test_no_seeded_data_reaches_openai_and_answers_stay_useful(private_real):
    client, sent = private_real
    a1, t1 = ask(client, "¿Quién tiene la tarea bloqueada en el tablero 1001 y por qué?")
    a2, t2 = ask(client, "Resume mis correos de la bandeja de entrada: quién escribe y qué piden.")
    assert sent, "no se capturó tráfico hacia OpenAI"
    leaks = _leaks(sent)
    context = [b[max(0, b.find(v) - 120) : b.find(v) + 60] for v in leaks for b in sent if v in b]
    assert leaks == [], context[:3]

    # Calidad: el usuario ve los valores reales, no fichas.
    for answer in (a1, a2):
        assert "PERSONA_" not in answer and "CORREO_" not in answer
    assert "Luis Gómez" in a1
    assert "Teresa" in a2 and "Presupuesto" in a2
    assert "get_board_items_page" in t1 and "mail_search" in t2

    privacy = client.get("/api/status").json()["privacy"]
    assert not privacy["degraded"], f"Qwen no se usó: {privacy.get('error')}"
