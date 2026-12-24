"""Latencia de la voz (8.2): pendientes de Monday en una llamada, razonamiento bajo en los
turnos de voz y acuse inmediato."""

import asyncio
import json
from datetime import date
from pathlib import Path

import httpx
from langchain_openai import ChatOpenAI

from asistente.agent.builder import with_low_effort
from asistente.connectors.asignaciones import (
    assigned_projects,
    build_pending_tool,
    classify_assignments,
)
from asistente.connectors.monday_boards import load_boards
from asistente.knowledge.sources import MondayReader
from asistente.voice.ack import PHRASES, AckClips
from asistente.voice.speech import RealtimeSpeech
from tests.unit.test_voice import fake_connect

CONFIG = Path(__file__).parents[2] / "config"
BOARDS = {b.key: b for b in load_boards(CONFIG)}
TODAY = date(2026, 12, 21)


def item(name, estado, entrega="", responsable="Ana", prioridad="Alta"):
    return {
        "id": name,
        "name": name,
        "url": f"https://monday.example/{name}",
        "column_values": [
            {"id": "color_mm5b5cbt", "type": "status", "text": estado},
            {"id": "date_mm5bwdcg", "type": "date", "text": entrega},
            {"id": "multiple_person_mm5bz16e", "type": "people", "text": responsable},
            {"id": "color_mm5b8tfa", "type": "status", "text": prioridad},
        ],
    }


def test_assignments_are_classified_by_the_pending_rule():
    items = [
        item("hecha", "Completada", "2026-12-01"),
        item("vieja", "En curso", "2026-11-01"),
        item("marcada", "Vencida"),
        item("hoy", "Pendiente", "2026-12-21"),
        item("luego", "Pendiente", "2027-01-15"),
        item("trabada", "Bloqueada", "2027-02-01"),
        item("sin fecha", "Pendiente"),
    ]
    out = classify_assignments(BOARDS["asignaciones"], items, TODAY, TODAY, TODAY)
    assert out["pendientes_total"] == 6
    assert [r["nombre"] for r in out["vencidas"]] == ["vieja", "marcada"]
    assert out["vencidas"][0]["dias_atraso"] == 50
    assert [r["nombre"] for r in out["vencen_en_el_periodo"]] == ["hoy"]
    assert [r["nombre"] for r in out["bloqueadas"]] == ["trabada"]
    assert out["pendientes_sin_fecha"] == 1


def test_projects_assigned_to_the_user_skip_finished_ones():
    board = BOARDS["proyectos_gita"]
    rows = [
        {
            "name": "Portal",
            "url": "u1",
            "column_values": [
                {"id": "multiple_person_mm5bs5yb", "type": "people", "text": "Daniel Boza, Ana"}
            ],
        },
        {
            "name": "Otro",
            "url": "u2",
            "column_values": [{"id": "multiple_person_mm5bs5yb", "type": "people", "text": "Ana"}],
        },
    ]
    assert [p["proyecto"] for p in assigned_projects(board, rows, "Daniel Boza")] == ["Portal"]


def test_pending_tool_answers_in_one_call_with_read_only_queries():
    queries: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        queries.append(body["query"])
        if "me {" in body["query"]:
            return httpx.Response(200, json={"data": {"me": {"id": "1", "name": "Daniel"}}})
        board = body["variables"]["board"][0]
        items = [item("vieja", "En curso", "2026-11-01")] if board == "18422522869" else []
        return httpx.Response(
            200,
            json={
                "data": {"boards": [{"name": "x", "items_page": {"cursor": None, "items": items}}]}
            },
        )

    reader = MondayReader("tok", httpx.MockTransport(handler))
    tool = build_pending_tool(reader, list(BOARDS.values()), "America/Caracas")
    out = json.loads(asyncio.run(tool.ainvoke({})))
    assert out["asignaciones"]["vencidas"][0]["nombre"] == "vieja"
    assert all(q.lstrip().startswith("query") for q in queries)  # nunca mutaciones
    assert len(queries) == 4  # Asignaciones, el usuario y los dos tableros de proyectos


def test_voice_turns_use_low_reasoning_only_with_openai():
    openai = ChatOpenAI(model="gpt-x", api_key="sk-x", use_responses_api=True)
    assert with_low_effort(openai).reasoning == {"effort": "low"}
    assert openai.reasoning is None  # el original no cambia
    local = ChatOpenAI(model="qwen", api_key="x", base_url="http://local/v1")
    assert with_low_effort(local) is local


def test_ack_clips_are_synthesized_once_and_cached(tmp_path):
    sent: list = []
    speech = RealtimeSpeech("sk-x", "gpt-realtime-2.1-mini", "marin", fake_connect(sent))
    clips = AckClips(speech, tmp_path)
    asyncio.run(clips.warm())
    texts = [
        e["item"]["content"][0]["text"] for e in sent if e.get("type") == "conversation.item.create"
    ]
    assert texts == list(PHRASES)  # solo frases fijas, sin datos del usuario
    assert len(list(tmp_path.glob("acuse-marin-*.pcm"))) == len(PHRASES)
    again = AckClips(speech, tmp_path)
    assert asyncio.run(again.clip()) == b"\x01\x00" * 10 + b"\x02\x00" * 5
    assert len([e for e in sent if e.get("type") == "conversation.item.create"]) == len(PHRASES)


def test_eleven_speech_streams_pcm_and_sends_only_the_text():
    import pytest

    from asistente.voice.eleven import ElevenSpeech
    from asistente.voice.speech import SpeechError

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json=[])
        return httpx.Response(200, content=b"\x01\x00" * 8)

    async def summary():
        return "Listo. El detalle está en pantalla."

    speech = ElevenSpeech("clave", transport=httpx.MockTransport(handler))

    async def collect(s, text):
        return b"".join([c async for c in s.stream(text)])

    assert asyncio.run(collect(speech, summary())) == b"\x01\x00" * 8
    tts = seen[-1]
    assert tts.url.path == "/v1/text-to-speech/4VDZLGtT3KMPG6CtDKCT/stream"
    assert tts.url.params["output_format"] == "pcm_24000"
    assert tts.headers["xi-api-key"] == "clave"
    assert json.loads(tts.content) == {
        "text": "Listo. El detalle está en pantalla.",
        "model_id": "eleven_v4_turbo",
        "language_code": "es",
    }

    bad = ElevenSpeech(
        "clave", transport=httpx.MockTransport(lambda r: httpx.Response(402, text="pago"))
    )
    with pytest.raises(SpeechError):
        asyncio.run(collect(bad, "Hola."))


def test_voice_turns_ask_for_brief_answers(settings):
    from asistente.agent.builder import SCREEN_FORMAT, VOICE_FORMAT, render_system_prompt

    spoken = render_system_prompt(settings, voice=True)
    written = render_system_prompt(settings)
    assert VOICE_FORMAT in spoken and SCREEN_FORMAT not in spoken
    assert SCREEN_FORMAT in written and VOICE_FORMAT not in written


def test_stale_tool_results_are_trimmed_only_from_previous_turns():
    """Las páginas y búsquedas de turnos anteriores no viajan enteras en cada pregunta."""
    from langchain.agents.middleware import ModelRequest
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from asistente.agent.builder import StaleToolResults

    big = "x" * 5000
    call = lambda i: AIMessage("", tool_calls=[{"id": i, "name": "leer_pagina", "args": {}}])  # noqa: E731
    messages = [
        HumanMessage("Investiga esto"),
        call("a"),
        ToolMessage(big, tool_call_id="a", name="leer_pagina"),
        ToolMessage("corto", tool_call_id="b", name="buscar_web"),
        AIMessage("Este es el informe."),
        HumanMessage("¿Quién eres tú?"),
        call("c"),
        ToolMessage(big, tool_call_id="c", name="leer_pagina"),  # turno en curso: intacto
    ]
    seen = {}

    async def handler(request):
        seen["messages"] = request.messages
        return AIMessage("ok")

    request = ModelRequest(model=None, messages=messages, system_message=None, tools=[])
    asyncio.run(StaleToolResults().awrap_model_call(request, handler))
    sent = seen["messages"]
    assert "omitido (5000 caracteres)" in sent[2].content and sent[2].tool_call_id == "a"
    assert sent[3].content == "corto"
    assert sent[7].content == big
    assert messages[2].content == big  # el historial guardado no cambia
