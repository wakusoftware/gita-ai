"""Cliente del dictado local (spec 8.3). El backend recibe el audio del navegador (WAV mono de
16 kHz, codificado en el navegador) y lo pasa a whisper-server en la Mac. El audio no sale
de la Mac ni se guarda; el texto vuelve al cuadro del chat para revisarlo antes de enviar."""

import re
import time

import httpx

from asistente.voice.whisper_server import WhisperConfig, inference_path

# Whisper alucina con silencio o ruido: frases típicas que no son dictado real.
HALLUCINATIONS = re.compile(
    r"^\s*(\[.*?\]|\(.*?\)|subtítulos.*|gracias por ver.*|suscríbete.*|amara\.org.*)\s*$",
    re.I,
)


class DictationError(Exception):
    pass


class Dictation:
    def __init__(self, base_url: str, api_key: str, config: WhisperConfig, transport=None):
        self.config = config
        self.path = inference_path(api_key)
        self._client = httpx.AsyncClient(base_url=base_url, timeout=60, transport=transport)
        self.last_latency_ms: int | None = None

    async def aclose(self) -> None:
        await self._client.aclose()

    async def health(self) -> dict:
        try:
            ok = (await self._client.get("/health", timeout=3)).status_code == 200
            if ok:  # y la ruta secreta coincide con la clave (un POST vacío no es 404)
                ok = (await self._client.post(self.path, timeout=5)).status_code != 404
        except httpx.HTTPError:
            ok = False
        return {"ok": ok, "modelo": self.config.file, "latencia_ms": self.last_latency_ms}

    async def transcribe(self, wav: bytes) -> str:
        if not wav.startswith(b"RIFF") or wav[8:12] != b"WAVE":
            raise DictationError("El audio debe ser WAV.")
        seconds = max(0, len(wav) - 44) / (16_000 * 2)
        if seconds > self.config.max_segundos + 1:
            raise DictationError(f"El dictado supera {self.config.max_segundos} s.")
        data = {
            "language": self.config.idioma,
            "response_format": "json",
            "temperature": "0.0",
        }
        if self.config.terminos:
            data["prompt"] = self.config.terminos
        started = time.monotonic()
        try:
            r = await self._client.post(
                self.path, files={"file": ("dictado.wav", wav, "audio/wav")}, data=data
            )
            r.raise_for_status()
        except httpx.HTTPError as exc:
            raise DictationError(
                "El dictado local no responde (`asistente whisper start`)."
            ) from exc
        self.last_latency_ms = int((time.monotonic() - started) * 1000)
        text = " ".join((r.json().get("text") or "").split())
        return "" if HALLUCINATIONS.match(text) else text
