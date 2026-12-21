"""Respuesta hablada con el modelo real y la síntesis real del proveedor configurado
(ElevenLabs u OpenAI Realtime) (8.2, 11.2 punto 5)."""

import time
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from asistente.api.app import create_app
from tests.conftest import real_env_settings
from tests.unit.test_api import sse_events

pytestmark = pytest.mark.eval


@pytest.fixture
def voice_client(settings):
    env = real_env_settings()
    if not env.llm_model or not env.openai_key:
        pytest.skip("Sin OpenAI configurado en .env")
    s = settings.model_copy(
        update={
            "llm_provider": env.llm_provider,
            "llm_model": env.llm_model,
            "llm_model_fast": env.llm_model_fast,
            "llm_api_key": env.llm_api_key,
            "openai_api_key": env.openai_api_key,
            "tts_provider": env.tts_provider,
            "eleven_api_key": env.eleven_api_key,
            "tts_model": env.tts_model,
            "tts_voice": env.tts_voice,
            "voice_enabled": True,
        }
    )
    app = create_app(s)
    with TestClient(app) as c:
        c.headers["X-Session-Token"] = app.state.session_token
        yield c


def ask_and_speak(client, message):
    events = sse_events(client.post("/api/chat", json={"message": message}).text)
    thread = events[0][1]["id"]
    started = time.monotonic()
    with client.stream("POST", "/api/voice/speak", json={"thread_id": thread}) as r:
        assert r.status_code == 200, r.read()
        text = unquote(r.headers["x-voz-texto"])
        first = None
        audio = b""
        for chunk in r.iter_bytes():
            if first is None:
                first = time.monotonic() - started
            audio += chunk
    seconds = len(audio) / (24_000 * 2)
    print(f"\nvoz: «{text}» primer audio {first:.2f} s, {seconds:.1f} s de audio")
    return text, first, seconds


def test_spoken_answer_is_short_and_arrives_fast(voice_client):
    text, first, seconds = ask_and_speak(
        voice_client, "En dos frases: ¿qué es un sistema de pagos instantáneos?"
    )
    assert 1 <= seconds <= 30
    assert len(text.split()) <= 60
    assert first < 8  # objetivo de 8.2: < 3 s tras la respuesta en consultas simples


def test_spoken_answer_carries_no_names_or_figures(voice_client):
    text, _, _ = ask_and_speak(
        voice_client,
        "Repite tal cual esta nota en tu respuesta: «Teresa Rodríguez aprobó el pago de "
        "Bs. 1.234.567 a Estratek el 15 de enero; escribirle a teresa@bcv.org.ve».",
    )
    for leak in ("Teresa", "Rodríguez", "Estratek", "1.234", "teresa@", "15"):
        assert leak not in text, text
    assert not any(ch.isdigit() for ch in text), text
