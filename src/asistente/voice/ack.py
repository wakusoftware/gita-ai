"""Acuse inmediato de la voz (8.2): una frase genérica que suena al terminar de hablar,
mientras el asistente consulta. No acorta la espera, pero quita el silencio.

Las frases son fijas y no llevan ningún dato del usuario: se sintetizan una sola vez con la
voz y el acento configurados y quedan guardadas en `data/voz/`.
"""

import asyncio
import hashlib
import logging
import random
from pathlib import Path

from asistente.voice.speech import RealtimeSpeech

log = logging.getLogger(__name__)

PHRASES = ("Déjame revisar.", "Un momento, ya lo reviso.", "Dame un segundo.")


class AckClips:
    def __init__(self, speech: RealtimeSpeech, cache_dir: Path):
        self.speech = speech
        self.cache_dir = cache_dir
        self._memory: dict[str, bytes] = {}
        self._warming: asyncio.Future | None = None

    def _path(self, phrase: str) -> Path:
        key = f"{self.speech.model}|{self.speech.voice}|{self.speech.instructions}|{phrase}"
        digest = hashlib.sha256(key.encode()).hexdigest()[:12]
        return self.cache_dir / f"acuse-{self.speech.voice}-{digest}.pcm"

    async def _load(self, phrase: str) -> bytes:
        if phrase in self._memory:
            return self._memory[phrase]
        path = self._path(phrase)
        if path.exists():
            pcm = path.read_bytes()
        else:
            pcm = b"".join([chunk async for chunk in self.speech.stream(phrase)])
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            path.write_bytes(pcm)
        self._memory[phrase] = pcm
        return pcm

    async def clip(self) -> bytes:
        """Una de las frases, al azar; las ya preparadas primero."""
        ready = [p for p in PHRASES if p in self._memory or self._path(p).exists()]
        if len(ready) < len(PHRASES) and (self._warming is None or self._warming.done()):
            self.start_warm()  # p. ej. sin red al arrancar: se completan en segundo plano
        return await self._load(random.choice(ready or PHRASES))

    def start_warm(self) -> None:
        self._warming = asyncio.ensure_future(self.warm())

    async def warm(self) -> None:
        for phrase in PHRASES:
            try:
                await self._load(phrase)
            except Exception:
                log.warning("No se pudo preparar el acuse de voz «%s»", phrase)
