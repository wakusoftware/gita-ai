"""Documentos generados (H6, 7.10): Word, PDF, Markdown, texto, versiones, visor y tars."""

import io
import json
import struct
import zlib

import pytest
from docx import Document as DocxDocument
from pypdf import PdfWriter

from asistente.carbonio.connector import FILES_TOOLS, FILES_WRITE_TOOLS
from asistente.documents.docx_render import render_docx
from asistente.documents.model import Documento
from asistente.documents.style import Style, runs
from asistente.documents.text_render import render_markdown, render_text
from asistente.documents.tools import (
    build_document_tools,
    build_read_tool,
    build_save_tool,
    slug,
)
from asistente.generated import FileStore
from asistente.sandbox.pool import SandboxError
from asistente.sandbox.tools import SandboxUnavailable
from tests.fakes.fake_docker import FakeDocker
from tests.unit.test_sandbox import make_pool

TODAY = __import__("datetime").date(2026, 12, 20)


def png(w=40, h=25) -> bytes:
    """PNG válido mínimo (sin Pillow)."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    raw = b"".join(b"\x00" + b"\x46\x82\xb4" * w for _ in range(h))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def pdf(pages: int) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


INFORME = {
    "formato": "docx",
    "titulo": "Informe de avance GSI",
    "subtitulo": "Diciembre 2026",
    "bloques": [
        {"tipo": "titulo", "texto": "Resumen", "nivel": 1},
        {"tipo": "parrafo", "texto": "Avanza **según lo previsto**, con riesgo en *SOC*."},
        {"tipo": "vinetas", "items": ["Core: 120 h", "SOC: 85 h"]},
        {"tipo": "tabla", "tabla": {"columnas": ["Proyecto", "Horas"], "filas": [["Core", 120]]}},
        {"tipo": "imagen", "imagen": "grafico-1-1.png", "pie": "Figura 1"},
        {"tipo": "salto"},
        {"tipo": "titulo", "texto": "Anexo", "nivel": 2},
    ],
    "fuentes": ["Monday: Proyectos GSI"],
}


# --- estructura y render -------------------------------------------------------------


def test_model_validation():
    with pytest.raises(ValueError):
        Documento(formato="pptx", titulo="x", bloques=[{"tipo": "parrafo", "texto": "a"}])
    with pytest.raises(ValueError):
        Documento(formato="pdf", titulo="x", bloques=[])
    t = Documento(**INFORME).bloques[3].tabla
    assert t.filas == [["Core", "120"]]  # celdas a texto y filas al ancho de las columnas


def test_inline_markup():
    assert runs("Hola **mundo** y *más*") == [
        ("Hola ", False, False),
        ("mundo", True, False),
        (" y ", False, False),
        ("más", False, True),
    ]


def test_docx_content_table_image_page_break():
    doc = Documento(**INFORME)
    data = render_docx(doc, Style(), {"grafico-1-1.png": png()}, TODAY, "Daniel Boza")
    word = DocxDocument(io.BytesIO(data))
    texts = [p.text for p in word.paragraphs]
    assert texts[0] == "Informe de avance GSI"
    assert "Daniel Boza · 20 de diciembre de 2026" in texts
    bold = [r.text for p in word.paragraphs for r in p.runs if r.bold]
    assert "según lo previsto" in bold
    assert len(word.tables) == 1 and word.tables[0].cell(1, 1).text == "120"
    assert len(word.inline_shapes) == 1
    anexo = next(p for p in word.paragraphs if p.text == "Anexo")
    assert anexo.paragraph_format.page_break_before  # salto sin página en blanco
    assert "Fuentes" in texts and word.core_properties.author == "Daniel Boza"


def test_markdown_and_text():
    doc = Documento(**{**INFORME, "formato": "md"})
    md = render_markdown(doc, "Daniel Boza", TODAY).decode()
    assert md.startswith("# Informe de avance GSI\n")
    assert "## Resumen" in md and "**según lo previsto**" in md
    assert "| Proyecto | Horas |\n| --- | --- |\n| Core | 120 |" in md
    assert "archivo grafico-1-1.png" in md and "## Fuentes" in md
    txt = render_text(Documento(**{**INFORME, "formato": "txt"}), "Daniel Boza", TODAY).decode()
    assert "RESUMEN\n=======" in txt and "**" not in txt and "según lo previsto" in txt
    assert "Proyecto  Horas" in txt and "Core      120" in txt


def test_style_from_config(tmp_path):
    folder = tmp_path / "plantillas"
    folder.mkdir()
    (folder / "estilo.yaml").write_text("colores: {primario: '#112233'}\npie: Uso interno\n")
    style = Style.load(tmp_path)
    assert style.primario == "112233" and style.pie == "Uso interno" and style.logo is None


# --- herramienta ------------------------------------------------------------------------


class FakeConverter:
    def __init__(self, pages=3, fail=False):
        self.calls = []
        self.pages = pages
        self.fail = fail

    async def convert(self, name, data, formats):
        self.calls.append((name, formats))
        if self.fail:
            raise SandboxUnavailable("El sandbox no responde: ConnectError")
        stem = name.rsplit(".", 1)[0]
        return {f"{stem}.pdf": pdf(self.pages), f"{stem}.png": png()}


def tools_for(store, converter):
    return {
        t.name: t
        for t in build_document_tools(
            store, converter, lambda: Style(), "America/Caracas", "Daniel Boza"
        )
        + [build_read_tool(store)]
    }


async def call(tool, args):
    return await tool.ainvoke({"type": "tool_call", "id": "t", "name": tool.name, "args": args})


async def test_generate_versions_preview_viewer_and_read_back(tmp_path):
    store = FileStore(tmp_path)
    store.save("grafico-1-1.png", png(), "sandbox", None)
    conv = FakeConverter(pages=4)
    tools = tools_for(store, conv)
    informe = {**INFORME, "bloques": [*INFORME["bloques"], {"tipo": "imagen", "imagen": "x.png"}]}
    msg = await call(tools["generar_documento"], informe)
    entry = msg.artifact["archivos"][0]
    assert entry["nombre"] == "Informe-de-avance-GSI.docx" and entry["version"] == 1
    assert entry["paginas"] == 4 and entry["vista_previa"] and entry["pdf"]
    assert store.get(entry["pdf"])[0].mime == "application/pdf"
    assert "versión 1, 4 páginas" in msg.content
    assert "x.png" in msg.content  # imagen faltante avisada al modelo

    read = await call(tools["leer_documento"], {"archivo": "Informe-de-avance-GSI.docx"})
    estructura = json.loads(read.content.split("\n", 1)[1])
    assert estructura["bloques"][0]["texto"] == "Resumen" and "versión 2" in read.content

    estructura["bloques"].append({"tipo": "parrafo", "texto": "Párrafo nuevo"})
    msg2 = await call(tools["generar_documento"], estructura)
    entry2 = msg2.artifact["archivos"][0]
    assert entry2["nombre"] == "Informe-de-avance-GSI-v2.docx" and entry2["version"] == 2
    assert conv.calls[-1] == ("Informe-de-avance-GSI-v2.docx", ["pdf", "png"])
    read2 = await call(tools["leer_documento"], {"archivo": "Informe de avance GSI"})
    assert "Párrafo nuevo" in read2.content and "(versión 2)" in read2.content


async def test_markdown_and_text_need_no_sandbox_and_version(tmp_path):
    store = FileStore(tmp_path)
    conv = FakeConverter()
    tools = tools_for(store, conv)
    md = (await call(tools["generar_documento"], {**INFORME, "formato": "md"})).artifact
    entry = md["archivos"][0]
    assert entry["nombre"] == "Informe-de-avance-GSI.md" and entry["mime"] == "text/markdown"
    assert "pdf" not in entry and conv.calls == []  # sin conversión
    txt = (await call(tools["generar_documento"], {**INFORME, "formato": "txt"})).artifact
    entry = txt["archivos"][0]
    # Mismo título: es otra versión de la misma serie, aunque cambie el formato.
    assert entry["nombre"] == "Informe-de-avance-GSI-v2.txt" and entry["mime"] == "text/plain"
    assert store.get(entry["id"])[1].read_text().startswith("Informe de avance GSI\n")


async def test_pdf_format_and_sandbox_down(tmp_path):
    store = FileStore(tmp_path)
    tools = tools_for(store, FakeConverter(pages=2))
    msg = await call(tools["generar_documento"], {**INFORME, "formato": "pdf"})
    entry = msg.artifact["archivos"][0]
    assert entry["nombre"] == "Informe-de-avance-GSI.pdf" and entry["pdf"] == entry["id"]
    assert store.get(entry["id"])[1].read_bytes().startswith(b"%PDF")

    down = tools_for(FileStore(tmp_path / "b"), FakeConverter(fail=True))
    err = await call(down["generar_documento"], {**INFORME, "formato": "pdf"})
    assert err.content.startswith("Error: no se pudo generar el PDF")
    ok = await call(down["generar_documento"], INFORME)  # el Word sale igual, sin vista previa
    assert ok.artifact["archivos"][0]["nombre"].endswith(".docx")
    assert "vista_previa" not in ok.artifact["archivos"][0] and "Sin vista previa" in ok.content

    nobox = tools_for(FileStore(tmp_path / "c"), None)
    assert (await call(nobox["generar_documento"], INFORME)).artifact["archivos"]


async def test_invalid_structure_is_rejected(tmp_path):
    from pydantic import ValidationError

    tools = tools_for(FileStore(tmp_path), FakeConverter())
    # El agente devuelve el error de validación al modelo para que corrija la estructura.
    with pytest.raises(ValidationError):
        await call(tools["generar_documento"], {"formato": "pptx", "titulo": "x"})


class FakeScopedFiles:
    def __init__(self):
        self.uploads = []

    async def upload_bytes(self, name, content, parent_id=None):
        self.uploads.append((name, content, parent_id))
        return {"id": "n1", "nombre": name, "carpeta": parent_id or "tars"}


async def test_save_generated_to_tars(tmp_path):
    store = FileStore(tmp_path)
    store.save("informe.docx", b"DOCX", "documento", None)
    scoped = FakeScopedFiles()
    tool = build_save_tool(store, scoped)
    msg = await call(tool, {"archivo": "informe.docx", "parent_id": "carpeta-1"})
    assert scoped.uploads == [("informe.docx", b"DOCX", "carpeta-1")]
    assert "Guardado en tars" in msg.content
    missing = await call(tool, {"archivo": "otro.docx"})
    assert missing.content.startswith("Error: no hay un archivo generado")
    # La barrera de tars revisa la carpeta de destino y la escritura pide aprobación.
    assert "files_save_generated" in FILES_TOOLS and "files_save_generated" in FILES_WRITE_TOOLS


def test_slug():
    assert slug("Informe de Avance – Ñandú 2026!") == "Informe-de-Avance-Nandu-2026"
    assert slug("***") == "documento"


# --- conversión en el sandbox ----------------------------------------------------------


async def test_pool_convert_uses_disposable_sandbox():
    docker = FakeDocker()
    pool = await make_pool(docker)
    out = await pool.convert("informe.docx", b"DOCX", ["pdf", "png"])
    assert set(out) == {"informe.pdf", "informe.png"}
    assert docker.conversions == [
        ("/work/entrada/informe.docx", "pdf"),
        ("/work/entrada/informe.docx", "png"),
    ]
    assert pool.status()["en_uso"] == 0  # el sandbox de conversión se destruyó
    with pytest.raises(SandboxError, match="no permitido"):
        await pool.convert("informe.docx", b"x", ["html"])
    with pytest.raises(SandboxError, match="no permitido"):
        await pool.convert("../x.docx", b"x", ["pdf"])
    await pool.aclose()


async def test_correction_in_the_same_turn_replaces_the_version(tmp_path):
    """Una versión por pedido: si el asistente corrige su documento en el mismo turno,
    reemplaza esa versión (archivo, PDF del visor y vista previa) en vez de crear otra."""
    from asistente.generated import current_turn

    store = FileStore(tmp_path)
    tools = tools_for(store, FakeConverter(pages=2))
    token = current_turn.set("turno-1")
    try:
        first = (await call(tools["generar_documento"], INFORME)).artifact["archivos"][0]
        read = await call(tools["leer_documento"], {"archivo": "Informe de avance GSI"})
        assert "reemplaza esta misma versión" in read.content
        fixed = {**INFORME, "subtitulo": "Corregido"}
        msg = await call(tools["generar_documento"], fixed)
        second = msg.artifact["archivos"][0]
        assert second["version"] == 1 and second["nombre"] == first["nombre"]
        assert "corregida en este turno" in msg.content
        assert "turno" not in second and second["serie"] == "Informe-de-avance-GSI"
        # Lo anterior de esa versión ya no existe; lo nuevo sí.
        for old in (first["id"], first["pdf"], first["vista_previa"]):
            assert store.get(old) is None
        assert store.get(second["id"]) and store.get(second["pdf"])
        assert store.structure(second["id"])["subtitulo"] == "Corregido"
    finally:
        current_turn.reset(token)
    # En el turno siguiente (el usuario pidió cambios) sí sale la v2, y la v1 se conserva.
    token = current_turn.set("turno-2")
    try:
        v2 = (await call(tools["generar_documento"], INFORME)).artifact["archivos"][0]
        assert v2["version"] == 2 and store.get(second["id"])
    finally:
        current_turn.reset(token)
