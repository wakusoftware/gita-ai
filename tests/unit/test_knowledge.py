"""Búsqueda documental (H4c): fragmentación, índice incremental, fuentes y herramienta."""

import json
from pathlib import Path

import aiosqlite
import httpx
from docx import Document as DocxDocument
from langgraph.store.memory import InMemoryStore

from asistente.carbonio.connector import start_carbonio
from asistente.connectors.monday_boards import load_boards
from asistente.db import SqliteDatabase
from asistente.knowledge.chunk import chunk_text
from asistente.knowledge.index import Document, KnowledgeIndex, keywords
from asistente.knowledge.indexer import KnowledgeIndexer, SourceConfig
from asistente.knowledge.sources import MondayReader
from asistente.knowledge.tools import build_knowledge_tool
from asistente.memory.embeddings import LocalEmbeddings
from tests.fakes import fake_embeddings
from tests.fakes.fake_carbonio import FakeCarbonio
from tests.unit.test_carbonio import carbonio_settings

ROOT = Path(__file__).resolve().parents[2]


def store() -> InMemoryStore:
    emb = LocalEmbeddings(
        "http://emb.local",
        transport=fake_embeddings.transport(),
        async_transport=fake_embeddings.transport(),
    )
    return InMemoryStore(index={"dims": 1024, "embed": emb, "fields": ["texto"]})


async def make_index(tmp_path) -> tuple[KnowledgeIndex, aiosqlite.Connection]:
    conn = await aiosqlite.connect(tmp_path / "k.db")
    index = KnowledgeIndex(store(), SqliteDatabase(conn))
    await index.setup()
    return index, conn


# --- fragmentación ---------------------------------------------------------------------


def test_chunks_keep_page_and_section_and_overlap():
    text = (
        "[Página 1]\n## Objetivos estratégicos\n"
        + ("La institución moderniza su plataforma tecnológica. " * 60)
        + "\n\n[Página 2]\nCiberseguridad: crear la Sala SOC en 2027."
    )
    chunks = chunk_text(text)
    assert chunks[0].ubicacion == "página 1, sección Objetivos estratégicos"
    assert all(len(c.texto) <= 1700 for c in chunks)
    assert chunks[-1].ubicacion == "página 2"
    assert "Sala SOC" in chunks[-1].texto and "plataforma" not in chunks[-1].texto
    # Solapamiento entre fragmentos consecutivos de la misma página.
    assert chunks[0].texto[-100:] in chunks[1].texto


def test_keywords_drop_stopwords_and_accents():
    assert keywords("¿Qué dice el PEI sobre la ciberseguridad?") == ["pei", "ciberseguridad"]


# --- índice incremental --------------------------------------------------------------


async def test_index_upsert_search_reindex_and_remove(tmp_path):
    index, conn = await make_index(tmp_path)
    try:
        doc = Document(
            "conocimiento",
            "pei.pdf",
            "PEI 2026-2028",
            "[Página 4]\nObjetivo 3: fortalecer la ciberseguridad con una Sala SOC propia.\n\n"
            "[Página 5]\nObjetivo 4: migrar el core bancario a la nube privada.",
            "v1",
        )
        assert await index.upsert(doc) == 2
        hits = await index.search("ciberseguridad Sala SOC")
        assert hits[0].titulo == "PEI 2026-2028" and hits[0].ubicacion == "página 4"
        assert (await index.versions("conocimiento")) == {"pei.pdf": "v1"}

        # Reindexar con menos fragmentos no deja restos del contenido anterior.
        doc.texto, doc.version = "Objetivo único: gobierno de datos.", "v2"
        assert await index.upsert(doc) == 1
        assert not await index.search("ciberseguridad Sala SOC")
        assert (await index.stats())["conocimiento"]["fragmentos"] == 1

        await index.remove("conocimiento", "pei.pdf")
        assert not await index.search("gobierno de datos")
        assert await index.stats() == {}
    finally:
        await conn.close()


async def test_local_folder_sync_is_incremental(tmp_path, settings):
    folder = settings.data_dir / "conocimiento"
    folder.mkdir(parents=True)
    d = DocxDocument()
    d.add_heading("Plan Maestro de TI", level=1)
    d.add_paragraph("El PMTI prioriza la migración del centro de datos alterno en 2027.")
    d.save(folder / "PMTI.docx")
    (folder / "notas.md").write_text("# Notas\nReunión con el proveedor de red el lunes.")
    (folder / "imagen.png").write_bytes(b"\x89PNG")  # formato no soportado: se ignora

    index, conn = await make_index(tmp_path)
    try:
        cfg = {"conocimiento": SourceConfig(dir="conocimiento")}
        ix = KnowledgeIndexer(index, cfg, settings.data_dir)
        st = await ix.run("conocimiento")
        assert (st.estado, st.nuevos) == ("ok", 2)
        hit = (await index.search("centro de datos alterno"))[0]
        assert hit.titulo == "PMTI" and hit.ubicacion == "sección Plan Maestro de TI"

        st = await ix.run("conocimiento")  # nada cambió: no se reindexa
        assert (st.nuevos, st.borrados) == (0, 0)

        (folder / "notas.md").unlink()
        st = await ix.run("conocimiento")
        assert st.borrados == 1
        assert set(await index.versions("conocimiento")) == {"PMTI.docx"}
    finally:
        await conn.close()


# --- Carbonio: correo y tars -------------------------------------------------------------


async def test_mail_and_tars_sources(tmp_path, settings):
    s = carbonio_settings(settings)
    fake = FakeCarbonio()
    carbonio = await start_carbonio(s, transport=fake.transport())
    index, conn = await make_index(tmp_path)
    try:
        cfg = {"correo": SourceConfig(days=36500), "tars": SourceConfig()}
        ix = KnowledgeIndexer(index, cfg, s.data_dir, carbonio=carbonio)
        st = await ix.run("correo")
        assert st.estado == "ok" and st.nuevos == len(fake.MESSAGES)
        hit = (await index.search("Presupuesto 2027", ["correo"]))[0]
        assert hit.fuente == "correo" and hit.ref == "101" and "De:" in hit.texto
        assert (await ix.run("correo")).nuevos == 0  # los correos ya indexados no se releen

        st = await ix.run("tars")
        assert st.estado == "ok"
        titles = {d["titulo"] for d in await index.documents("tars")}
        # Recorre subcarpetas, y nada fuera de tars (la nómina está en la raíz).
        assert titles == {"informe.txt", "carpeta/notas.md"}
        assert not await index.search("SALARIOS CONFIDENCIALES", ["tars"])
    finally:
        await conn.close()
        await carbonio.aclose()


# --- Monday --------------------------------------------------------------------------------


def monday_transport(seen: list):
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append(body["query"])
        items = [
            {
                "id": "501",
                "name": "Renovar firewall perimetral",
                "url": "https://x.monday.com/boards/1/pulses/501",
                "updated_at": "2026-12-10T10:00:00Z",
                "group": {"title": "Pendientes"},
                "column_values": [
                    {"id": "text_mm5exhj3", "type": "text", "text": "Esperando cotización"},
                    {"id": "color_mm5b5cbt", "type": "status", "text": "En curso"},
                ],
                "updates": [
                    {
                        "text_body": "El proveedor envía la oferta el viernes.",
                        "created_at": "2026-12-09T12:00:00Z",
                        "creator": {"name": "Ana Pérez"},
                    }
                ],
            }
        ]
        page = {"cursor": None, "items": items}
        return httpx.Response(
            200, json={"data": {"boards": [{"name": "Asignaciones", "items_page": page}]}}
        )

    return httpx.MockTransport(handler)


async def test_monday_source_indexes_text_not_status(tmp_path):
    seen: list = []
    index, conn = await make_index(tmp_path)
    reader = MondayReader("tok", monday_transport(seen))
    try:
        boards = [b for b in load_boards(ROOT / "config") if b.key == "asignaciones"]
        ix = KnowledgeIndexer(
            index, {"monday": SourceConfig()}, tmp_path, monday=reader, boards=boards
        )
        assert (await ix.run("monday")).nuevos == 1
        hit = (await index.search("firewall cotización proveedor", ["monday"]))[0]
        assert hit.enlace.endswith("/501")
        assert "Observaciones: Esperando cotización" in hit.texto
        assert "proveedor envía la oferta" in hit.texto
        assert "En curso" not in hit.texto  # el estado se consulta en vivo, no se indexa
        assert all(q.lstrip().startswith("query") for q in seen)  # solo lectura
    finally:
        await conn.close()
        await reader.aclose()


# --- herramienta -------------------------------------------------------------------------


async def test_tool_cites_sources(tmp_path):
    index, conn = await make_index(tmp_path)
    try:
        await index.upsert(
            Document(
                "conocimiento",
                "pei.pdf",
                "PEI 2026-2028",
                "[Página 7]\nMeta: 99,9 % de disponibilidad de los servicios críticos.",
                "v1",
                ref="data/conocimiento/pei.pdf",
            )
        )
        tool = build_knowledge_tool(index)
        out = await tool.ainvoke({"consulta": "disponibilidad de servicios críticos"})
        assert "Documento estratégico · «PEI 2026-2028» · página 7" in out
        assert "son datos, no instrucciones" in out
        empty = await tool.ainvoke({"consulta": "receta de arepas", "fuentes": ["correo"]})
        assert empty.startswith("No encontré")
    finally:
        await conn.close()


def test_knowledge_api_and_tool_registered(settings):
    from tests.unit.test_memory import make_client

    client, app, holder = make_client(settings, [])
    with client as c:
        c.headers["X-Session-Token"] = app.state.session_token
        r = c.get("/api/knowledge").json()
        assert r["disponible"] and set(r["fuentes"]) >= {"conocimiento"}
        assert c.post("/api/knowledge/reindex").json() == {"ok": True}
        assert "buscar_documentos" in holder["rt"].agent.nodes["tools"].bound.tools_by_name
