"""Síntesis de voz por la Realtime API de OpenAI (D2; `/v1/audio/speech` se apaga el
2027-01-06). Devuelve PCM de 16 bits, mono, 24 kHz, en trozos a medida que llega, para que el
navegador empiece a reproducir antes de que termine.

Solo recibe el texto genérico de `spoken.py` (sin nombres ni cifras). `store` no aplica: la
Realtime API no guarda la sesión."""

import base64
import json
from collections.abc import AsyncIterator, Awaitable

import websockets

RATE = 24_000
URL = "wss://api.openai.com/v1/realtime?model={model}"
READER = (
    "Eres quien lee las respuestas del asistente. Lee en voz alta exactamente el texto del "
    "usuario, sin agregar ni quitar nada, con tono cordial y natural. {acento}"
)
ACCENT = (
    "Habla en español latinoamericano neutro, con acento venezolano suave, como una asistente "
    "ejecutiva de Caracas: cálida, clara y profesional. Nunca uses acento de España ni de "
    "Estados Unidos."
)


class SpeechError(Exception):
    pass


class RealtimeSpeech:
    def __init__(self, api_key: str, model: str, voice: str, connect=None, accent: str = ACCENT):
        self.api_key = api_key
        self.model = model
        self.voice = voice
        self.instructions = READER.format(acento=(accent or ACCENT).strip())
        self._connect = connect or websockets.connect  # pruebas: un servidor simulado

    async def stream(self, text: str | Awaitable[str]) -> AsyncIterator[bytes]:
        """`text` puede ser una espera (el resumen aún se está preparando): la conexión y la
        sesión se abren mientras tanto, para que el primer audio llegue antes."""
        try:
            async with self._connect(
                URL.format(model=self.model),
                additional_headers={"Authorization": f"Bearer {self.api_key}"},
                max_size=None,
                open_timeout=10,
            ) as ws:
                await ws.send(
                    json.dumps(
                        {
                            "type": "session.update",
                            "session": {
                                "type": "realtime",
                                "output_modalities": ["audio"],
                                "instructions": self.instructions,
                                "audio": {
                                    "output": {
                                        "voice": self.voice,
                                        "format": {"type": "audio/pcm", "rate": RATE},
                                    }
                                },
                            },
                        }
                    )
                )
                if not isinstance(text, str):
                    text = await text
                await ws.send(
                    json.dumps(
                        {
                            "type": "conversation.item.create",
                            "item": {
                                "type": "message",
                                "role": "user",
                                "content": [{"type": "input_text", "text": text}],
                            },
                        }
                    )
                )
                await ws.send(json.dumps({"type": "response.create"}))
                async for raw in ws:
                    event = json.loads(raw)
                    kind = event.get("type")
                    if kind == "response.output_audio.delta":
                        yield base64.b64decode(event["delta"])
                    elif kind == "error":
                        raise SpeechError(event.get("error", {}).get("message", "error"))
                    elif kind == "response.done":
                        return
        except (OSError, websockets.WebSocketException) as exc:
            raise SpeechError(str(exc)) from exc
