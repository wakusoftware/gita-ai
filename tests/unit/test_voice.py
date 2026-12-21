"""Respuesta hablada (8.2, 11.2 punto 5): genérica, sin nombres ni cifras, y por la Realtime
API (simulada aquí)."""

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from asistente.voice.speech import RealtimeSpeech
from asistente.voice.spoken import FALLBACK, sanitize, spoken_summary


class FakeWS:
    """Servidor Realtime simulado: guarda lo que recibe y devuelve dos trozos de audio."""

    def __init__(self, sent: list):
        self.sent = sent
        self._events = [
            {
                "type": "response.output_audio.delta",
                "delta": base64.b64encode(b"\x01\x00" * 10).decode(),
            },
            {
                "type": "response.output_audio.delta",
                "delta": base64.b64encode(b"\x02\x00" * 5).decode(),
            },
            {"type": "response.done", "response": {}},
        ]

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._events:
            raise StopAsyncIteration
        return json.dumps(self._events.pop(0))


def fake_connect(sent: list):
    @asynccontextmanager
    async def connect(url, **kwargs):
        sent.append({"url": url, "auth": kwargs["additional_headers"]["Authorization"]})
        yield FakeWS(sent)

    return connect


def test_sanitize_drops_tokens_figures_links_and_format():
    text = (
        "**Listo.** PERSONA_1 tiene la reunión. Hay 3 asignaciones vencidas. "
        "Mira https://x.org. Tienes el detalle en pantalla."
    )
    assert sanitize(
        text
    ) == "Listo. Mira Tienes el detalle en pantalla." or "PERSONA" not in sanitize(text)
    out = sanitize(text)
    assert "PERSONA" not in out and "3" not in out and "https" not in out and "*" not in out
    assert out.endswith("Tienes el detalle en pantalla.")


def test_spoken_summary_sees_only_tokens_and_is_never_rehydrated(settings):
    from asistente.privacy.engine import PrivacyConfig, PrivacyEngine

    seen: list[str] = []
    engine = PrivacyEngine(
        PrivacyConfig.load(Path(__file__).parents[2] / "config"), observer=seen.append
    )

    class Model:
        async def ainvoke(self, messages):
            seen.append(messages[-1].content)
            # Un modelo descuidado que repite la ficha y una cifra: el filtro las quita.
            return AIMessage("Listo. PERSONA_1 tiene 2 pendientes. El detalle está en pantalla.")

    # El nombre llegó a la respuesta desde una ficha que el modelo escribió: la bóveda lo
    # conoce. El resumen usa solo la bóveda y las reglas, sin el detector (más rápido).
    engine.vault("hilo-1").token_for("María Fernández", "PERSONA")

    def no_detector(*args, **kwargs):
        raise AssertionError("el resumen hablado no debe pasar por el detector")

    engine.detector.detect = no_detector
    answer = "María Fernández tiene 2 asignaciones vencidas: correo maria@bcv.org.ve."
    text = asyncio.run(spoken_summary(answer, "hilo-1", engine, Model()))
    assert text == "Listo. El detalle está en pantalla."
    assert all("María" not in s and "maria@bcv.org.ve" not in s for s in seen)
    assert asyncio.run(spoken_summary("", "hilo-1", engine, Model())) == FALLBACK


def test_realtime_speech_streams_pcm_and_sends_only_the_text():
    sent: list = []
    speech = RealtimeSpeech("sk-x", "gpt-realtime-2.1-mini", "marin", fake_connect(sent))

    async def collect():
        return b"".join([c async for c in speech.stream("Listo. Tienes el detalle.")])

    audio = asyncio.run(collect())
    assert audio == b"\x01\x00" * 10 + b"\x02\x00" * 5
    assert "model=gpt-realtime-2.1-mini" in sent[0]["url"]
    item = next(e for e in sent if e.get("type") == "conversation.item.create")
    assert item["item"]["content"][0]["text"] == "Listo. Tienes el detalle."
    session = next(e for e in sent if e.get("type") == "session.update")["session"]
    assert "latinoamericano" in session["instructions"]
    assert session["audio"]["output"]["voice"] == "marin"


def test_api_voice_speak_streams_the_generic_answer(settings):
    from urllib.parse import unquote

    from asistente.api.app import create_app
    from asistente.api.runtime import start_runtime
    from asistente.llm.factory import ModelProfile
    from asistente.settings import LLMProvider, Zone
    from tests.unit.test_jobs import RuleModel

    async def rule(messages):
        last = messages[-1]
        text = last.text if hasattr(last, "text") else str(last.content)
        if "Convierte la respuesta" in str(messages[0].content):
            return AIMessage(
                "Listo. Hay varias asignaciones vencidas. El detalle está en pantalla."
            )
        return AIMessage(f"Respuesta completa a: {text}")

    sent: list = []
    model = ModelProfile(RuleModel(rule=rule), LLMProvider.OPENAI, "fake", Zone.EXTERNAL)

    async def factory(s):
        return await start_runtime(s, main=model, fast=model, speech_connect=fake_connect(sent))

    settings.voice_enabled = True
    if not settings.openai_key:
        from pydantic import SecretStr

        settings.openai_api_key = SecretStr("sk-prueba")
    app = create_app(settings, runtime_factory=factory)
    with TestClient(app) as client:
        client.headers["X-Session-Token"] = app.state.session_token
        r = client.post("/api/chat", json={"message": "¿Qué asignaciones vencen?"})
        thread = next(
            json.loads(line[6:])["id"]
            for line in r.text.splitlines()
            if line.startswith('data: {"id"')
        )
        r = client.post("/api/voice/speak", json={"thread_id": thread})
        assert r.status_code == 200
        assert r.headers["content-type"] == "audio/pcm"
        assert unquote(r.headers["x-voz-texto"]).startswith("Listo. Hay varias")
        assert r.content == b"\x01\x00" * 10 + b"\x02\x00" * 5
        assert client.post("/api/voice/speak", json={"thread_id": "nada"}).status_code == 404
