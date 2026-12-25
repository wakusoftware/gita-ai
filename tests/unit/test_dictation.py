"""Dictado local (8.3): el audio va a whisper-server por la ruta secreta y vuelve texto."""

import asyncio
import io
import wave

import httpx
import pytest
from fastapi.testclient import TestClient

from asistente.voice.dictation import Dictation, DictationError
from asistente.voice.whisper_server import WhisperConfig


def wav_bytes(seconds: float = 1.0) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16_000)
        w.writeframes(b"\x00\x00" * int(16_000 * seconds))
    return buf.getvalue()


def whisper_transport(calls: list, text: str = " Revisa las asignaciones vencidas. "):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        calls.append(request)
        if request.url.path != "/inference-clave":
            return httpx.Response(404)
        if not request.content:
            return httpx.Response(400, json={"error": "no file"})
        return httpx.Response(200, json={"text": text})

    return httpx.MockTransport(handler)


def test_transcribes_through_the_secret_path_with_spanish_and_terms():
    calls = []
    cfg = WhisperConfig(terminos="GSI, Monday")
    d = Dictation("http://whisper:8791", "clave", cfg, whisper_transport(calls))
    text = asyncio.run(d.transcribe(wav_bytes()))
    assert text == "Revisa las asignaciones vencidas."
    body = calls[0].content.decode("latin-1")
    assert 'name="language"' in body and "\r\nes\r\n" in body
    assert "GSI, Monday" in body


def test_the_secret_path_never_reaches_the_log():
    import logging

    from asistente.logs import RedactingFormatter

    lines = []

    class Capture(logging.Handler):
        def emit(self, record):
            lines.append(self.format(record))

    handler = Capture()
    handler.setFormatter(RedactingFormatter(logging.BASIC_FORMAT))
    logger = logging.getLogger("httpx")
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        d = Dictation("http://w", "clave", WhisperConfig(), whisper_transport([]))
        asyncio.run(d.transcribe(wav_bytes()))
        try:
            raise RuntimeError("404 for url http://w/inference-clave")
        except RuntimeError:
            logger.exception("fallo")
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
    text = "\n".join(lines)
    assert text.count("/inference-***") >= 2  # la llamada y la traza
    assert "clave" not in text


def test_silence_hallucinations_are_dropped():
    d = Dictation("http://w", "clave", WhisperConfig(), whisper_transport([], "[Música]"))
    assert asyncio.run(d.transcribe(wav_bytes())) == ""


def test_non_wav_or_too_long_audio_is_rejected():
    d = Dictation("http://w", "clave", WhisperConfig(max_segundos=2), whisper_transport([]))
    with pytest.raises(DictationError, match="WAV"):
        asyncio.run(d.transcribe(b"OggS...."))
    with pytest.raises(DictationError, match="supera"):
        asyncio.run(d.transcribe(wav_bytes(5)))


def test_api_transcribe_and_status(settings):
    from pydantic import SecretStr

    from asistente.api.app import create_app
    from asistente.api.runtime import start_runtime
    from asistente.llm.factory import ModelProfile
    from asistente.settings import LLMProvider, Zone
    from tests.unit.test_jobs import RuleModel, Script

    settings.whisper_api_key = SecretStr("clave")
    calls = []
    model = ModelProfile(RuleModel(rule=Script()), LLMProvider.OPENAI, "fake", Zone.EXTERNAL)

    async def factory(s):
        return await start_runtime(
            s, main=model, fast=model, dictation_transport=whisper_transport(calls)
        )

    app = create_app(settings, runtime_factory=factory)
    with TestClient(app) as client:
        client.headers["X-Session-Token"] = app.state.session_token
        r = client.post("/api/transcribe", content=wav_bytes())
        assert r.status_code == 200 and r.json()["texto"] == "Revisa las asignaciones vencidas."
        assert client.post("/api/transcribe", content=b"no es audio").status_code == 422
        assert client.get("/api/status").json()["dictation"]["ok"] is True
        # Sin token de sesión, no.
        assert (
            client.post("/api/transcribe", content=wav_bytes(), headers={"X-Session-Token": "x"})
        ).status_code in (401, 403)
