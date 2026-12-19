"""Calidad de los detectores de entidades (11.2) sobre el corpus tipo BCV.

Mide, con Qwen local real (llama-server) y con spaCy:
- recall: proporción de datos sembrados que quedan ocultos (lo importante: fugas);
- conservación: proporción de términos comunes que siguen visibles (utilidad);
- latencia media por texto.

Para comparar modelos: arrancar otro llama-server y usar QWEN_EVAL_URL / QWEN_EVAL_MODEL.
"""

import os
import time

import pytest

from asistente.privacy.detector import QwenConfig, QwenDetector
from asistente.privacy.engine import PrivacyConfig, PrivacyEngine
from tests.conftest import ROOT, real_env_settings
from tests.evals.detector_corpus import CASES

pytestmark = pytest.mark.eval

MIN_RECALL = 0.95
MIN_KEPT = 0.85


async def measure(engine: PrivacyEngine) -> dict:
    hidden = total_hide = kept = total_keep = 0
    misses, over = [], []
    elapsed = 0.0
    for i, (text, hide, keep) in enumerate(CASES):
        vault = engine.vault(f"c{i}")
        start = time.monotonic()
        await engine.aregister([text], vault)
        elapsed += time.monotonic() - start
        out = engine.pseudonymize(text, vault, ner=False)
        for value in hide:
            total_hide += 1
            if value in out:
                misses.append(value)
            else:
                hidden += 1
        for value in keep:
            total_keep += 1
            if value in out:
                kept += 1
            else:
                over.append(value)
    return {
        "recall": hidden / total_hide,
        "kept": kept / total_keep,
        "ms": int(elapsed * 1000 / len(CASES)),
        "misses": misses,
        "over": over,
    }


def report(name: str, r: dict) -> None:
    print(
        f"\n{name}: recall {r['recall']:.1%} · conservación {r['kept']:.1%} · {r['ms']} ms/texto"
        f"\n  no ocultos: {r['misses']}\n  ocultos de más: {r['over']}"
    )


async def test_spacy_baseline():
    engine = PrivacyEngine(PrivacyConfig.load(ROOT / "config"))
    engine.detector = engine.spacy
    report("spaCy", await measure(engine))


async def test_qwen_detector():
    env = real_env_settings()
    key = env.privacy_llm_api_key
    config = PrivacyConfig.load(ROOT / "config")
    engine = PrivacyEngine(config)
    detector = QwenDetector(
        QwenConfig(
            url=os.environ.get("QWEN_EVAL_URL", env.privacy_llm_url),
            api_key=key.get_secret_value() if key else None,
            model=os.environ.get("QWEN_EVAL_MODEL", config.qwen.get("model", "qwen")),
            allow=config.allow,
        ),
        fallback=engine.spacy,
    )
    engine.detector = detector
    try:
        if not await detector.health():
            pytest.skip(f"Qwen no responde: {detector.last_error}")
        await detector.detect("Calentamiento con Ana.")
        r = await measure(engine)
    finally:
        await detector.aclose()
    report(f"Qwen ({detector.config.model})", r)
    assert not detector.degraded and detector.fallbacks == 0, detector.last_error
    assert r["recall"] >= MIN_RECALL, r["misses"]
    assert r["kept"] >= MIN_KEPT, r["over"]
