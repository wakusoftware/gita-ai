"""Banco del dictado local (spec 8.3): compara modelos de whisper.cpp en tasa de error por
palabra (WER) y latencia, con frases en español del trabajo del dueño.

Los audios se generan con las voces del sistema (`say`) y se convierten a WAV mono de 16 kHz
(`afconvert`): sirven para comparar modelos entre sí; para la precisión real, graba tus
propias frases y pásalas con --audios carpeta (cada .wav con su .txt al lado).

    uv run python scripts/bench_whisper.py
"""

import argparse
import asyncio
import re
import secrets
import subprocess
import tempfile
import time
import unicodedata
from pathlib import Path

from asistente.privacy.qwen_server import fetch
from asistente.voice import whisper_server as ws
from asistente.voice.dictation import Dictation

BASE = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/"
MODELS = [
    "ggml-large-v3-turbo-q8_0.bin",
    "ggml-large-v3-turbo.bin",
    "ggml-large-v3-q5_0.bin",
]
PHRASES = [
    "Revisa las asignaciones vencidas del tablero de Monday y avísame cuáles están bloqueadas.",
    "Agenda una reunión con el equipo de GSI el jueves a las diez de la mañana.",
    "¿Cómo va el proyecto Core Bancario y qué riesgos tiene esta semana?",
    "Resume la última reunión de Plaud sobre el plan de implementación PCO-GSI.",
    "Busca en Carbonio los correos del Banco Central de Venezuela sobre la sala SOC.",
    "Prepárame un informe en Word con los proyectos atrasados de la gerencia.",
    "¿Qué dice el PEI sobre ciberseguridad y continuidad operativa?",
    "Crea una tarea para revisar el contrato de mantenimiento antes del quince de enero.",
    "Investiga a fondo cómo adoptaron los pagos instantáneos los bancos centrales de la región.",
    "Muéstrame un gráfico con la evolución mensual de incidentes del SOC en 2026.",
]
VOICES = ["Paulina", "Mónica"]


def norm(text: str) -> list[str]:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^\w\s-]", " ", text).split()


def wer(ref: str, hyp: str) -> float:
    r, h = norm(ref), norm(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = d[j]
            d[j] = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev = cur
    return d[len(h)] / max(1, len(r))


def synth(folder: Path) -> list[tuple[Path, str]]:
    out = []
    for v, voice in enumerate(VOICES):
        for i, phrase in enumerate(PHRASES):
            aiff = folder / f"{v}-{i}.aiff"
            wav = folder / f"{v}-{i}.wav"
            subprocess.run(["say", "-v", voice, "-o", str(aiff), phrase], check=True)
            subprocess.run(
                ["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(aiff), str(wav)],
                check=True,
            )
            out.append((wav, phrase))
    return out


def own(folder: Path) -> list[tuple[Path, str]]:
    return [(w, w.with_suffix(".txt").read_text().strip()) for w in sorted(folder.glob("*.wav"))]


async def measure(cfg: ws.WhisperConfig, key: str, samples) -> tuple[float, float, list]:
    d = Dictation(cfg.url, key, cfg)
    errors, times, worst = [], [], []
    try:
        await d.transcribe(samples[0][0].read_bytes())  # calentamiento
        for wav, ref in samples:
            t = time.monotonic()
            hyp = await d.transcribe(wav.read_bytes())
            times.append(time.monotonic() - t)
            errors.append(wer(ref, hyp))
            if errors[-1] > 0:
                worst.append((errors[-1], ref, hyp))
    finally:
        await d.aclose()
    worst.sort(reverse=True)
    return sum(errors) / len(errors), sorted(times)[len(times) // 2], worst[:3]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--audios", type=Path, help="carpeta con .wav y .txt propios")
    p.add_argument("--modelos", nargs="*", default=MODELS)
    args = p.parse_args()
    base = ws.WhisperConfig.load(Path("config"))
    with tempfile.TemporaryDirectory() as tmp:
        samples = own(args.audios) if args.audios else synth(Path(tmp))
        print(f"{len(samples)} audios\n")
        rows = []
        for model in args.modelos:
            cfg = ws.WhisperConfig(**{**base.__dict__, "file": model, "port": 8799})
            fetch(cfg.model_path, BASE + model)
            key = secrets.token_urlsafe(16)
            data = Path(tmp) / "srv"
            try:
                ws.start(cfg, key, data, echo=lambda *_: None)
                w, t, worst = asyncio.run(measure(cfg, key, samples))
            finally:
                ws.stop(data)
                time.sleep(1)
            rows.append((model, w, t))
            print(f"{model:32} WER {w:6.1%}   latencia mediana {t:5.2f} s")
            for e, ref, hyp in worst:
                print(f"    {e:.0%}  «{ref}»\n         → «{hyp}»")
        best = min(rows, key=lambda r: (round(r[1], 2), r[2]))
        print(f"\nMejor: {best[0]}")


if __name__ == "__main__":
    main()
