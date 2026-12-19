"""Benchmark de modelos Qwen como detector de privacidad (11.2).

Para cada GGUF: arranca llama-server en un puerto aparte (mismos parámetros que producción),
mide recall y conservación sobre el corpus de evaluación, y la latencia de punta a punta de
un resultado grande (25 correos, como `mail_search`), sin caché.

    uv run python scripts/bench_qwen.py Qwen3.5-9B-Q8_0.gguf Qwen3.5-4B-Q8_0.gguf

Conviene detener antes el Qwen de producción (`asistente qwen stop`) para no compartir GPU.
"""

import asyncio
import json
import os
import shlex
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from asistente.privacy.detector import QwenConfig, QwenDetector  # noqa: E402
from asistente.privacy.engine import PrivacyConfig, PrivacyEngine  # noqa: E402
from tests.evals.detector_corpus import CASES  # noqa: E402

MODELS_DIR = Path("~/Library/Caches/gita-ai/models").expanduser()
PORT = 8791
URL = f"http://127.0.0.1:{PORT}"

FIRST = ["Mariela", "Óscar", "Nathaly", "Gustavo", "Yelitza", "Rafael", "Josefina", "Héctor"]
LAST = ["Contreras", "Villalba", "Briceño", "Lira", "Urdaneta", "Quintero", "Salas", "Mora"]
ORGS = ["Sistemas Andinos C.A.", "Tecnologías del Caribe", "Deloitte", "Huawei", "Mercantil"]
SUBJECTS = [
    "Seguimiento de acciones de auditoría pendientes, IV trimestre",
    "Registro de modificación presupuestaria",
    "Reordenamiento del ambiente de producción",
    "Circular de suplencia",
    "Invitación: comité de riesgo tecnológico",
]


def big_mail_result(n: int = 25) -> str:
    """Resultado tipo `mail_search` con nombres, organizaciones y extractos (sin datos reales)."""
    items = []
    for i in range(n):
        who = f"{FIRST[i % 8]} {LAST[(i * 3) % 8]}"
        other = f"{FIRST[(i + 3) % 8]} {LAST[(i + 5) % 8]}"
        org = ORGS[i % len(ORGS)]
        items.append(
            {
                "id": str(9000 + i),
                "conversacion": str(-100 - i),
                "fecha": f"2026-11-{10 + i % 18:02d}T13:20:00+00:00",
                "asunto": f"{SUBJECTS[i % len(SUBJECTS)]} ({org})",
                "de": [f"{who} <{who.split()[0].lower()}@bcv.org.ve>"],
                "para": ["dboza@bcv.org.ve"],
                "extracto": (
                    f"Buenas tardes, por instrucciones de {other} se remite la información "
                    f"solicitada por {org} para su revisión antes del cierre. Quedo atento."
                ),
                "no_leido": True,
            }
        )
    return json.dumps({"correos": items, "total": n}, ensure_ascii=False)


def start_server(model: Path) -> subprocess.Popen:
    args = [
        shutil.which("llama-server") or "llama-server",
        "-m", str(model),
        "--host", "127.0.0.1", "--port", str(PORT),
        "-ngl", "99", "-c", "16384", "-np", "4",
        "--reasoning", "off", "--no-webui",
    ]  # fmt: skip
    args += shlex.split(os.environ.get("BENCH_ARGS", ""))  # p. ej. especulación
    log = open(Path(os.environ.get("TMPDIR", "/tmp")) / "bench_qwen.log", "w")  # noqa: SIM115
    proc = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(180):
        try:
            if httpx.get(f"{URL}/health", timeout=1).status_code == 200:
                return proc
        except httpx.HTTPError:
            pass
        time.sleep(1)
    proc.kill()
    raise RuntimeError(f"llama-server no arrancó con {model.name} (ver {log.name})")


def engine_with(config: PrivacyConfig, chunk_chars: int) -> PrivacyEngine:
    engine = PrivacyEngine(config)
    engine.detector = QwenDetector(
        QwenConfig(url=URL, model="bench", chunk_chars=chunk_chars, timeout_s=120,
                   allow=config.allow),
        fallback=engine.spacy,
    )  # fmt: skip
    return engine


async def run(model: Path, chunk_chars: int) -> dict:
    config = PrivacyConfig.load(ROOT / "config")
    engine = engine_with(config, chunk_chars)
    det = engine.detector
    await det.detect("Calentamiento con Ana Pérez.")

    hidden = total = kept = total_keep = 0
    misses: list[str] = []
    start = time.monotonic()
    for i, (text, hide, keep) in enumerate(CASES):
        vault = engine.vault(f"c{i}")
        await engine.aregister([text], vault)
        out = engine.pseudonymize(text, vault, ner=False)
        total += len(hide)
        total_keep += len(keep)
        misses += [v for v in hide if v in out]
        hidden += sum(v not in out for v in hide)
        kept += sum(v in out for v in keep)
    corpus_ms = (time.monotonic() - start) * 1000 / len(CASES)
    await det.aclose()

    big = big_mail_result()
    times = []
    for rep in range(3):  # detector nuevo: sin caché
        engine = engine_with(config, chunk_chars)
        vault = engine.vault(f"big{rep}")
        t = time.monotonic()
        await engine.aregister([big], vault)
        times.append(time.monotonic() - t)
        out = engine.pseudonymize(big, vault, ner=False)
        people = {f"{FIRST[i % 8]} {LAST[(i * 3) % 8]}" for i in range(25)} | {
            f"{FIRST[(i + 3) % 8]} {LAST[(i + 5) % 8]}" for i in range(25)
        }
        seeded = sorted(people | set(ORGS))
        big_leaks = [v for v in seeded if v in out]
        big_recall = 1 - len(big_leaks) / len(seeded)
        await engine.detector.aclose()
    return {
        "model": model.name,
        "chunk": chunk_chars,
        "recall": hidden / total,
        "kept": kept / total_keep,
        "corpus_ms": int(corpus_ms),
        "big_s": round(statistics.median(times), 1),
        "misses": misses,
        "big_leaks": big_leaks,
        "big_recall": big_recall,
        "fallbacks": det.fallbacks,
    }


def main() -> None:
    names = sys.argv[1:] or ["Qwen3.5-9B-Q8_0.gguf"]
    chunks = [int(c) for c in os.environ.get("BENCH_CHUNKS", "2000").split(",")]
    rows = []
    for name in names:
        model = MODELS_DIR / name
        print(f"→ {name}", flush=True)
        proc = start_server(model)
        try:
            for c in chunks:
                r = asyncio.run(run(model, c))
                rows.append(r)
                print(f"  {r}", flush=True)
        finally:
            proc.terminate()
            proc.wait(timeout=30)
    print(
        "\n| Modelo | Ocultos (corpus) | Ocultos (25 correos) | Conservación "
        "| ms/texto | 25 correos (s) |"
    )
    print("|---|---|---|---|---|---|")
    for r in rows:
        print(
            f"| {r['model']} | {r['recall']:.1%} | {r['big_recall']:.1%} | {r['kept']:.1%} "
            f"| {r['corpus_ms']} | {r['big_s']} |"
        )


if __name__ == "__main__":
    main()
