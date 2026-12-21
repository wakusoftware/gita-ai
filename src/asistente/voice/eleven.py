"""Síntesis de voz con ElevenLabs (decisión del dueño, 2026-12-21): voces grabadas con acento
venezolano y primer audio en unos 0,2 s, frente a 1,2 s de la Realtime API.

Misma interfaz que `RealtimeSpeech`: PCM de 16 bits, mono, 24 kHz, en trozos. Solo recibe el
texto genérico de `spoken.py` (sin nombres ni cifras), igual que antes recibía OpenAI. La
clave (`ELEVEN_API_KEY`) está en el Llavero y llega al contenedor como Docker secret.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable

import httpx

from asistente.voice.speech import RATE, SpeechError

BASE_URL = "https://api.elevenlabs.io"
DEFAULT_MODEL = "eleven_v4_turbo"
DEFAULT_VOICE = "4VDZLGtT3KMPG6CtDKCT"  # Ligia Elena, venezolana (es-VE)


class ElevenSpeech:
    provider = "elevenlabs"

    def __init__(
        self,
        api_key: str,
        model: str | None = None,
        voice: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.model = model or DEFAULT_MODEL
        self.voice = voice or DEFAULT_VOICE
        self.instructions = ""  # el acento lo da la voz; sin instrucciones de lectura
        self._http = httpx.AsyncClient(
            base_url=BASE_URL,
            headers={"xi-api-key": api_key},
            timeout=httpx.Timeout(30, connect=10),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _warm(self) -> None:
        """Abre la conexión (TLS) mientras se prepara el resumen."""
        with contextlib.suppress(httpx.HTTPError):
            await self._http.get("/v1/models")

    async def stream(self, text: str | Awaitable[str]) -> AsyncIterator[bytes]:
        if not isinstance(text, str):
            text, _ = await asyncio.gather(text, self._warm())
        body = {"text": text, "model_id": self.model, "language_code": "es"}
        try:
            async with self._http.stream(
                "POST",
                f"/v1/text-to-speech/{self.voice}/stream",
                params={"output_format": f"pcm_{RATE}"},
                json=body,
            ) as r:
                if r.status_code != 200:
                    detail = (await r.aread())[:200].decode(errors="replace")
                    raise SpeechError(f"ElevenLabs respondió {r.status_code}: {detail}")
                async for chunk in r.aiter_bytes():
                    if chunk:
                        yield chunk
        except httpx.HTTPError as exc:
            raise SpeechError(f"ElevenLabs no respondió: {exc}") from exc
