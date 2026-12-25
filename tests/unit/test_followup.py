"""Compromisos sin seguimiento (9.2, CU-07): minutas de Plaud × Asignaciones, sin modelo."""

import asyncio
import json
from datetime import date
from pathlib import Path

import aiosqlite
import httpx

from asistente.connectors.monday_boards import load_boards
from asistente.db import SqliteDatabase
from asistente.knowledge.sources import MondayReader
from asistente.meetings.followup import (
    FollowUp,
    FollowUpConfig,
    ReviewStore,
    build_followup_tool,
    commitment_id,
    parse_commitment,
)
from asistente.meetings.store import Meeting
from asistente.memory.embeddings import LocalEmbeddings
from tests.fakes import fake_embeddings

CONFIG = Path(__file__).parents[2] / "config"
BOARDS = load_boards(CONFIG)
TODAY = date(2026, 11, 20)


def task(i, name, estado="Pendiente", responsable="", entrega="", obs=""):
    return {
        "id": str(i),
        "name": name,
        "url": f"https://monday/a{i}",
        "column_values": [
            {"id": "color_mm5b5cbt", "type": "status", "text": estado},
            {"id": "multiple_person_mm5bz16e", "type": "people", "text": responsable},
            {"id": "date_mm5bwdcg", "type": "date", "text": entrega},
            {"id": "text_mm5exhj3", "type": "text", "text": obs},
        ],
    }


TASKS = [
    task(1, "Enviar informe de incidentes del SOC", responsable="Ana Pérez",
         entrega="2026-11-18"),
    task(2, "Renovar licencias de respaldo", estado="Completada"),
]  # fmt: skip

MEETING = Meeting(
    plaud_id="p1",
    titulo="11-11 Comité SOC",
    inicio="2026-11-11T14:00:00+00:00",
    compromisos=[
        {"texto": "Enviar el **informe de incidentes del SOC** — *Ana Pérez; 18 de noviembre*",
         "hecho": False},
        {"texto": "Contratar auditoría externa de la red inalámbrica del edificio sede",
         "hecho": False},
        {"texto": "Cerrar el contrato de mantenimiento", "hecho": True},
        {"texto": "Ciberseguridad y cultura:", "hecho": False},
    ],
)  # fmt: skip


class Meetings:
    async def between(self, desde=None, hasta=None):
        return [MEETING]


def monday(calls: list):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["query"].lstrip().startswith("query")  # solo lectura
        calls.append(body["variables"])
        page = {"cursor": None, "items": TASKS}
        return httpx.Response(200, json={"data": {"boards": [{"name": "A", "items_page": page}]}})

    return httpx.MockTransport(handler)


async def follow_up(tmp_path, embeddings=True):
    conn = await aiosqlite.connect(tmp_path / "f.db")
    reviews = ReviewStore(SqliteDatabase(conn))
    await reviews.setup()
    emb = (
        LocalEmbeddings("http://emb", async_transport=fake_embeddings.transport())
        if embeddings
        else None
    )
    # Umbrales para los vectores de bolsa de palabras del servidor falso.
    cfg = FollowUpConfig(dias=60, con_tarea=0.55, dudoso=0.35)
    calls: list = []
    fu = FollowUp(
        Meetings(), reviews, MondayReader("t", monday(calls)), BOARDS, "America/Caracas", cfg, emb
    )
    return fu, conn, calls


def test_parse_who_and_when_from_plaud_text():
    ref = date(2026, 11, 11)
    c = parse_commitment("Coordinar con Michelle la reunión del **18 de noviembre**.", ref)
    assert c["cuando"] == date(2026, 11, 18) and c["quien"] is None
    assert "**" not in c["que"]

    c = parse_commitment(
        "Realizar sesiones de trabajo. — *Cada equipo; semana del 2 de noviembre de 2026*", ref
    )
    assert c["quien"] == "Cada equipo" and c["cuando"] == date(2026, 11, 2)
    assert c["que"] == "Realizar sesiones de trabajo."

    c = parse_commitment(
        "Regnology to send its formal RFP response, expected November 6, 2026.", ref
    )
    assert c["quien"] == "Regnology" and c["cuando"] == date(2026, 11, 6)
    c = parse_commitment("The vendor will provide infrastructure sizing.", ref)
    assert c["quien"] == "The vendor" and c["cuando"] is None
    c = parse_commitment("Check and provide the exact database versions in use.", ref)
    assert c["quien"] is None

    # Sin año y en enero, tras una reunión de noviembre: es el año siguiente.
    c = parse_commitment("Entregar el plan el 15 de enero", ref)
    assert c["cuando"] == date(2027, 1, 15)


def test_review_classifies_and_skips_done_headers_and_dismissed(tmp_path):
    asyncio.run(_review(tmp_path))


async def _review(tmp_path):
    fu, conn, calls = await follow_up(tmp_path)
    data = await fu.review(today=TODAY)
    assert data["ok"] and calls  # leyó Asignaciones por GraphQL de solo lectura
    by_text = {c["que"].split()[0]: c for c in data["compromisos"]}
    assert len(data["compromisos"]) == 2  # ni el hecho ni el encabezado «…:»

    informe = by_text["Enviar"]
    assert informe["clase"] == "con_tarea"
    assert informe["tarea"]["nombre"] == "Enviar informe de incidentes del SOC"
    assert informe["quien"] == "Ana Pérez" and informe["cuando"] == "2026-11-18"
    assert informe["vencido"] is True  # 18 de noviembre < 20 de noviembre

    audit = by_text["Contratar"]
    assert audit["clase"] == "sin_tarea" and "tarea" not in audit
    assert data["totales"] == {"sin_tarea": 1, "dudoso": 0, "con_tarea": 1}
    assert data["compromisos"][0]["clase"] == "sin_tarea"  # los sin tarea primero

    # «No aplica»: deja de aparecer; al restaurarlo, vuelve.
    cid = audit["id"]
    assert cid == commitment_id("p1", MEETING.compromisos[1]["texto"])
    await fu.reviews.dismiss(cid, audit["que"])
    assert all(c["id"] != cid for c in (await fu.review(today=TODAY))["compromisos"])
    await fu.reviews.restore(cid)
    assert any(c["id"] == cid for c in (await fu.review(today=TODAY))["compromisos"])
    await conn.close()


def test_without_embeddings_falls_back_to_word_overlap(tmp_path):
    async def run():
        fu, conn, _ = await follow_up(tmp_path, embeddings=False)
        data = await fu.review(today=TODAY)
        await conn.close()
        return data

    data = asyncio.run(run())
    assert data["ok"] and "palabras" in data["detalle"]
    classes = {c["que"][:8]: c["clase"] for c in data["compromisos"]}
    assert classes["Enviar e"] == "con_tarea" and classes["Contrata"] == "sin_tarea"


def test_tool_lists_only_open_gaps_by_default(tmp_path):
    async def run():
        fu, conn, _ = await follow_up(tmp_path)
        tool = build_followup_tool(fu)
        short = json.loads(await tool.ainvoke({}))
        full = json.loads(await tool.ainvoke({"incluir_con_tarea": True}))
        await conn.close()
        return short, full

    short, full = asyncio.run(run())
    assert [c["clase"] for c in short["compromisos"]] == ["sin_tarea"]
    assert "id" not in short["compromisos"][0]  # el modelo no necesita el id interno
    assert "aprobación" in short["nota"] and "No crees tareas" in short["nota"]
    assert {c["clase"] for c in full["compromisos"]} == {"sin_tarea", "con_tarea"}


def test_monday_down_still_lists_commitments(tmp_path, monkeypatch):
    async def no_wait(_s):
        return None

    monkeypatch.setattr("asistente.knowledge.sources.asyncio.sleep", no_wait)

    async def run():
        fu, conn, _ = await follow_up(tmp_path)
        fu.reader = MondayReader("t", httpx.MockTransport(lambda r: httpx.Response(500, json={})))
        data = await fu.review(today=TODAY)
        await conn.close()
        return data

    data = asyncio.run(run())
    assert not data["ok"] and data["detalle"] == "No se pudo leer Asignaciones."
    assert len(data["compromisos"]) == 2
