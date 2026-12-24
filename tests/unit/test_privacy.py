"""Seudonimización reversible frente al modelo (11.2): sin cuentas reales ni red."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from asistente.api.app import create_app
from asistente.api.runtime import start_runtime
from asistente.privacy.calc import evaluate
from asistente.privacy.engine import PrivacyConfig, PrivacyEngine, StreamRehydrator
from tests.fakes.fake_qwen import HALLUCINATED, FakeQwen
from tests.unit.test_api import ToolCapableFake, sse_events

ROOT = Path(__file__).resolve().parents[2]

SEEDED = [
    "Ana Pérez",
    "Luis Gómez",
    "Carla Ruiz",
    "teresa@bcv.org.ve",
    "V-12.345.678",
    "J-12345678-9",
    "0102-0123-45-1234567890",
    "Bs. 1.234.567,89",
    "USD 450.000",
    "Estratek",
    "Daniel Boza",
    "dboza@bcv.org.ve",
]


@pytest.fixture
def engine():
    return PrivacyEngine(PrivacyConfig.load(ROOT / "config"))


TEXT = (
    "Daniel Boza pidió a Teresa Rodríguez (teresa@bcv.org.ve, 0414-555-12-34) revisar con "
    "Estratek el pago de Bs. 1.234.567,89 y USD 450.000; cuenta 0102-0123-45-1234567890, "
    "RIF J-12345678-9, cédula V-12.345.678. Luego Rodríguez confirmó."
)


def test_detects_every_category_and_hides_owner(engine):
    out = engine.pseudonymize(TEXT, engine.vault("t"))
    for value in [
        "Daniel Boza",
        "Teresa Rodríguez",
        "teresa@bcv.org.ve",
        "0414-555-12-34",
        "Estratek",
        "1.234.567,89",
        "450.000",
        "1234567890",
        "J-12345678-9",
        "12.345.678",
    ]:
        assert value not in out, value
    for token in [
        "USUARIO",
        "PERSONA_1",
        "CORREO_1",
        "TELEFONO_1",
        "MONTO_1",
        "MONTO_2",
        "CUENTA_1",
        "RIF_1",
        "CEDULA_1",
    ]:
        assert token in out, token
    assert "Rodríguez confirmó" not in out  # el apellido solo apunta a la misma persona


def test_roundtrip_and_consistency(engine):
    vault = engine.vault("t")
    first = engine.pseudonymize("Reunión con Carla Ruiz y Oracle.", vault)
    second = engine.pseudonymize("Carla Ruiz pidió el informe a ORACLE.", vault)
    token = first.split()[2]
    assert token.startswith("PERSONA_") and token in second
    assert vault.rehydrate(first) == "Reunión con Carla Ruiz y Oracle."


def test_threads_have_separate_vaults(engine):
    a = engine.pseudonymize("Habla con Carla Ruiz", engine.vault("a"))
    b = engine.pseudonymize("Habla con Luis Gómez", engine.vault("b"))
    assert a.endswith("PERSONA_1") and b.endswith("PERSONA_1")
    assert engine.vault("a").rehydrate("PERSONA_1") == "Carla Ruiz"
    assert engine.vault("b").rehydrate("PERSONA_1") == "Luis Gómez"


def test_allowlist_and_common_words_survive(engine):
    out = engine.pseudonymize("Avance del tablero Asignaciones en Monday: 60 %.", engine.vault("t"))
    assert out == "Avance del tablero Asignaciones en Monday: 60 %."


def test_stream_rehydrates_split_tokens(engine):
    vault = engine.vault("t")
    engine.pseudonymize("Carla Ruiz y Daniel Boza", vault)
    r = StreamRehydrator(vault)
    parts = ["Avísale a PERS", "ONA_1 y a USU", "ARIO", "."]
    assert "".join(r.feed(p) for p in parts) + r.flush() == "Avísale a Carla Ruiz y a Daniel Boza."


def test_disabled_engine_is_passthrough():
    engine = PrivacyEngine(PrivacyConfig(enabled=False))
    assert engine.pseudonymize(TEXT, engine.vault("t")) == TEXT


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("Bs. 1.234.567,89 + Bs. 765.432,11", "Bs. 2.000.000,00"),
        ("USD 450.000 * 0.15", "USD 67,500.00"),
        ("USD 450.000 > USD 1,2 MM", "falso"),
        ("(USD 100 + USD 50) / 3", "USD 50.00"),
    ],
)
def test_calc(expr, expected):
    assert evaluate(expr) == expected


def test_calc_rejects_mixed_currency_and_code():
    from asistente.privacy.calc import CalcError

    with pytest.raises(CalcError):
        evaluate("USD 5 + Bs. 3")
    with pytest.raises(CalcError):
        evaluate("__import__('os').system('id')")


# --- de punta a punta: lo que ve el modelo, lo que ejecuta la herramienta, lo que ve el usuario


class Recorder(ToolCapableFake):
    seen: list = []

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        Recorder.seen.append([m.text for m in messages])
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


@pytest.fixture
def private_client(settings):
    (settings.config_dir / "privacy.yaml").write_text(
        (ROOT / "config" / "privacy.yaml").read_text()
    )
    Recorder.seen = []
    responses = [
        AIMessage(
            "", tool_calls=[{"id": "c1", "name": "get_board_items_page", "args": {"boardId": 1001}}]
        ),
        # El modelo opera con la ficha del monto que dio el usuario.
        AIMessage(
            "", tool_calls=[{"id": "c2", "name": "calcular", "args": {"expresion": "MONTO_1 * 2"}}]
        ),
        AIMessage("PERSONA_2 tiene bloqueada la tarea; el doble del presupuesto es MONTO_2."),
    ]
    main = Recorder(messages=iter(responses), disable_streaming=True)
    fast = Recorder(messages=iter([AIMessage("resumen")]), disable_streaming=True)
    from asistente.llm.factory import ModelProfile
    from asistente.settings import LLMProvider, Zone

    async def factory(s):
        return await start_runtime(
            s,
            main=ModelProfile(main, LLMProvider.OPENAI, "fake", Zone.EXTERNAL),
            fast=ModelProfile(fast, LLMProvider.OPENAI, "fake", Zone.EXTERNAL),
            privacy_transport=FakeQwen().transport(),
        )

    app = create_app(settings, runtime_factory=factory)
    with TestClient(app) as c:
        c.headers["X-Session-Token"] = app.state.session_token
        yield c


def test_model_sees_tokens_user_sees_real_values(private_client):
    # El Monday simulado devuelve nombres reales (Ana Pérez, Luis Gómez, Carla Ruiz).
    msg = "El presupuesto es Bs. 1.500,00. ¿Cómo va el proyecto Core?"
    events = sse_events(private_client.post("/api/chat", json={"message": msg}).text)
    sent = json.dumps(Recorder.seen, ensure_ascii=False)
    for value in ["Ana Pérez", "Luis Gómez", "Carla Ruiz", "1.500,00", "3.000,00"]:
        assert value not in sent, f"{value} llegó al modelo"
    assert "PERSONA_" in sent
    answer = "".join(d["text"] for k, d in events if k == "token")
    assert "PERSONA_" not in answer and "MONTO_" not in answer
    assert "Luis Gómez" in answer  # PERSONA_2 = responsable de la tarea bloqueada
    assert "Bs. 3.000,00" in answer  # calcular operó con el monto real


def test_urls_and_json_boundaries_are_preserved(engine):
    vault = engine.vault("t")
    text = (
        '{"name": "Reunión con Cruz y equipo para chequear avances en nueva Gerencia", '
        '"url": "https://x.monday.com/boards/1"} Ver http://documentos.intra.bcv/GCI/a.mp4 '
        "y escribir a soporte@bcv.org.ve; lo firma el BCV."
    )
    out = engine.pseudonymize(text, vault)
    assert "http://documentos.intra.bcv/GCI/a.mp4" in out  # URL intacta
    assert '"url": "https://x.monday.com/boards/1"' in out  # JSON intacto
    assert "el ORG_" in out  # BCV como palabra sí se oculta
    assert vault.rehydrate(out) == text


@pytest.mark.parametrize(
    "question",
    [
        "¿Qué está pendiente en Asignaciones? Solo las 5 más urgentes.",
        "Solo dime qué tengo hoy en Monday.",
        "¿Cómo va el tablero Asignaciones? Hoy quiero el detalle.",
    ],
)
def test_user_questions_keep_common_words(engine, question):
    assert engine.pseudonymize(question, engine.vault("t")) == question


# --- detector Qwen local (llama-server simulado) --------------------------------------


def qwen_engine(fake: FakeQwen, **overrides):
    from asistente.privacy.detector import QwenConfig, QwenDetector

    engine = PrivacyEngine(PrivacyConfig.load(ROOT / "config"))
    engine.detector = QwenDetector(
        QwenConfig(**{"timeout_s": 2, **overrides}),
        fallback=engine.spacy,
        transport=fake.transport(),
    )
    return engine


async def apseudo(engine, *texts, thread="t"):
    vault = engine.vault(thread)
    await engine.aregister(list(texts), vault)
    return [engine.pseudonymize(t, vault, ner=False) for t in texts], vault


async def test_qwen_detects_and_vault_restores():
    fake = FakeQwen()
    engine = qwen_engine(fake)
    text = "Pedro Gómez confirmó con Estratek el Proyecto Atalaya por dos millones de bolívares."
    [out], vault = await apseudo(engine, text)
    for value in ["Pedro Gómez", "Estratek", "Atalaya", "dos millones"]:
        assert value not in out, value
    assert "PERSONA_1" in out and "INTERNO_" in out and "MONTO_1" in out
    assert vault.rehydrate(out) == text
    assert HALLUCINATED not in vault.real.values()  # lo inventado por el modelo se descarta
    assert not engine.detector.degraded


async def test_qwen_detection_spreads_across_messages():
    """Un nombre detectado en un mensaje queda oculto también en los demás."""
    fake = FakeQwen()
    engine = qwen_engine(fake)
    outs, _ = await apseudo(engine, "Hablé con Gómez ayer.", "Luis Gómez aprobó el cambio.")
    assert all("Gómez" not in o for o in outs), outs


async def test_qwen_cache_avoids_repeated_calls():
    fake = FakeQwen()
    engine = qwen_engine(fake)
    await apseudo(engine, "Reunión con Carla Ruiz.")
    await apseudo(engine, "Reunión con Carla Ruiz.")
    assert fake.calls == 1


async def test_qwen_chunks_long_text():
    fake = FakeQwen()
    engine = qwen_engine(fake, chunk_chars=200)
    text = ("Informe de avance del Equipo. " * 20) + "Firmado: Ana Pérez."
    [out], _ = await apseudo(engine, text)
    assert fake.calls > 1 and "Ana Pérez" not in out


async def test_lowercase_text_skips_qwen():
    fake = FakeQwen()
    engine = qwen_engine(fake)
    await apseudo(engine, "dame los pendientes de hoy")
    assert fake.calls == 0


@pytest.mark.parametrize("mode", ["down", "bad_json", "error"])
async def test_qwen_failure_falls_back_to_spacy(mode):
    fake = FakeQwen(mode)
    engine = qwen_engine(fake)
    [out], _ = await apseudo(engine, TEXT)
    assert "Teresa Rodríguez" not in out and "Estratek" not in out
    status = engine.status()
    assert status["detector"] == "qwen" and status["degraded"] and status["error"]


async def test_qwen_recovers_after_failure():
    fake = FakeQwen("down")
    engine = qwen_engine(fake)
    await apseudo(engine, "Reunión con Carla Ruiz.")
    assert engine.detector.degraded
    fake.mode = "ok"
    await apseudo(engine, "Nota de Ana Pérez.")
    assert not engine.detector.degraded and engine.status()["ok"]


def test_status_reports_privacy(private_client):
    status = private_client.get("/api/status").json()["privacy"]
    assert status["enabled"] and status["detector"] == "qwen" and status["ok"]


def test_names_with_enie_are_replaced(engine):
    """La bóveda guarda claves sin tildes ('Peña' → 'pena'): la ñ también debe reemplazarse."""
    vault = engine.vault("t")
    vault.token_for("Nathaly Briceño", "PERSONA")
    out = engine.pseudonymize("Responsable: Nathaly Briceño.", vault, ner=False)
    assert "Briceño" not in out and "PERSONA_1" in out


def test_json_tool_results_are_flattened_for_qwen():
    from asistente.privacy.detector import flatten_json

    raw = json.dumps(
        {"correos": [{"id": "1", "de": ["Teresa <x@y.z>"], "n": 3, "a": "Teresa <x@y.z>"}]}
    )
    assert flatten_json(raw) == "Teresa <x@y.z>"
    assert flatten_json("Hola {no json}") == "Hola {no json}"


def test_sender_display_name_is_person(engine):
    out = engine.pseudonymize('de: ["Teresa <teresa@bcv.org.ve>"]', engine.vault("t"), ner=False)
    assert "Teresa" not in out and "PERSONA_1 <CORREO_1>" in out


def test_proper_noun_accepts_symbols_and_versions():
    from asistente.privacy.engine import _proper_noun

    assert _proper_noun("Ernst & Young") and _proper_noun("Tesorero 2.0")
    assert not _proper_noun("el comité") and not _proper_noun("2026")


async def test_qwen_persistent_cache_survives_restart(tmp_path):
    """Tras reiniciar, lo ya analizado sale de la base: no se vuelve a llamar a Qwen."""
    import aiosqlite

    from asistente.db import SqliteDatabase
    from asistente.privacy.detector import DetectionCache

    async with aiosqlite.connect(tmp_path / "c.db") as conn:
        store = DetectionCache(SqliteDatabase(conn))
        await store.setup()
        text = "Reunión con Carla Ruiz sobre el Proyecto Atalaya."
        first, second = FakeQwen(), FakeQwen()
        a = qwen_engine(first)
        a.detector.store = store
        [out_a], _ = await apseudo(a, text)
        b = qwen_engine(second)  # «reinicio»: caché en memoria vacía
        b.detector.store = store
        [out_b], _ = await apseudo(b, text)
        assert first.calls == 1 and second.calls == 0
        assert out_a == out_b and "Carla Ruiz" not in out_b


def test_weekday_is_not_an_amount():
    """«jueves 24» contiene «ves 24» (bolívares, VES): no es un monto."""
    engine = PrivacyEngine(PrivacyConfig.load(ROOT / "config"))
    vault = engine.vault("dias")
    text = "La reunión es el jueves 24 y el pago de VES 1.200 sigue pendiente."
    out = engine.pseudonymize(text, vault, ner=False)
    assert "jueves 24" in out and "VES 1.200" not in out
