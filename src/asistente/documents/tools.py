"""Herramientas de documentos (spec 7.10): generar, leer para modificar y guardar en tars.

El modelo entrega la estructura con fichas; el middleware restaura los valores reales en los
argumentos antes de ejecutar, así que el archivo se genera localmente con los datos reales.
Al modelo solo vuelve un resumen (nombre, páginas), nunca el archivo ni su vista previa.
"""

import asyncio
import io
import json
import re
import unicodedata
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field
from pypdf import PdfReader

from asistente.documents.docx_render import render_docx
from asistente.documents.model import Documento
from asistente.documents.text_render import render_markdown, render_text
from asistente.generated import FileStore, current_turn
from asistente.privacy.middleware import current_thread
from asistente.sandbox.tools import SandboxClient, SandboxUnavailable

DESCRIPTION = """Genera un documento y lo entrega al usuario para ver y descargar: Word (docx),
PDF, Markdown (md) o texto plano (txt). Word y PDF usan la plantilla institucional.
- Contenido en `bloques`: titulo, parrafo, vinetas, numerada, tabla, imagen, cita, salto.
- Imágenes: solo gráficos generados con `ejecutar_python` en esta conversación, por su nombre
  (p. ej. 'grafico-2-1.png'). En md y txt quedan como referencia.
- Pon en `fuentes` de dónde salen los datos. Texto en línea: **negrita** e *itálica*.
- Cada cifra debe venir de una herramienta; no inventes datos para rellenar."""

MIME_TEXT = {"md": "text/markdown", "txt": "text/plain"}


def slug(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]+", "-", folded).strip("-")[:60] or "documento"


def count_pages(pdf: bytes) -> int | None:
    try:
        return len(PdfReader(io.BytesIO(pdf)).pages)
    except Exception:  # noqa: BLE001 - el conteo es informativo
        return None


def build_document_tools(
    files: FileStore,
    sandbox: SandboxClient | None,
    style_loader,
    timezone: str,
    owner: str | None,
) -> list[BaseTool]:
    async def generar_documento(**kwargs: Any):
        doc = Documento(**kwargs)  # ya validado por el esquema de la herramienta
        hilo = current_thread()
        images, missing = {}, []
        for name in doc.images():
            found = files.find(hilo, name)
            if found:
                images[name] = found[1].read_bytes()
            else:
                missing.append(name)
        autor = doc.autor or owner or ""
        doc.autor = autor
        style = style_loader()
        today = datetime.now(ZoneInfo(timezone)).date()
        serie = slug(doc.nombre_archivo or doc.titulo)
        # Mismo nombre en la conversación = nueva versión del documento (se conservan todas).
        # Una versión por pedido: si el asistente corrige en el mismo turno lo que acaba de
        # generar, reemplaza esa versión en vez de crear otra.
        previous = files.latest_in_series(hilo, serie)
        turno = current_turn.get()
        replacing = bool(previous and turno and previous.turno == turno)
        version = (previous.version + (0 if replacing else 1)) if previous else 1

        def clear_replaced() -> None:
            if replacing:
                files.remove_version(hilo, serie, version, turno)

        stem = serie if version == 1 else f"{serie}-v{version}"
        if doc.formato in MIME_TEXT:
            render = render_markdown if doc.formato == "md" else render_text
            final_name = f"{stem}.{doc.formato}"
            final = render(doc, autor, today)
            clear_replaced()
            meta = files.save(
                final_name,
                final,
                "documento",
                hilo,
                version=version,
                serie=serie,
                estructura=doc.model_dump(exclude_none=True),
            )
            entry = {**meta.public(), "tipo": "documento"}
            text = (
                f"Documento entregado al usuario: {final_name} (versión {version}"
                + (", corregida en este turno" if replacing else "")
                + "). El usuario puede abrirlo en el visor y descargarlo."
            )
            if missing:
                text += f" Imágenes no encontradas: {', '.join(missing)}."
            return text, {"archivos": [entry]}

        source_name = f"{stem}.docx"
        source = await asyncio.to_thread(render_docx, doc, style, images, today, autor)
        pdf = preview = None
        problem = None
        if sandbox is not None:
            try:
                converted = await sandbox.convert(source_name, source, ["pdf", "png"])
                pdf = converted.get(f"{stem}.pdf")
                preview = converted.get(f"{stem}.png")
            except SandboxUnavailable as exc:
                problem = str(exc)
        if doc.formato == "pdf" and pdf is None:
            reason = problem or "el sandbox de conversión no está disponible"
            return f"Error: no se pudo generar el PDF ({reason}).", {}

        final_name, final = (f"{stem}.pdf", pdf) if doc.formato == "pdf" else (source_name, source)
        clear_replaced()
        meta = files.save(
            final_name,
            final,
            "documento",
            hilo,
            version=version,
            serie=serie,
            estructura=doc.model_dump(exclude_none=True),
        )
        entry = {**meta.public(), "tipo": "documento"}
        if pdf is not None:
            # El visor de la interfaz muestra el PDF (también de un Word).
            entry["pdf"] = (
                meta.id
                if doc.formato == "pdf"
                else files.save(f"{stem}.pdf", pdf, "pdf_visor", hilo, version, serie).id
            )
        if preview:
            entry["vista_previa"] = files.save(
                f"{stem}-vista.png", preview, "vista_previa", hilo, version, serie
            ).id
        pages = count_pages(pdf) if pdf else None
        if pages:
            entry["paginas"] = pages
        text = f"Documento entregado al usuario para descargar: {final_name} (versión {version}"
        if replacing:
            text += ", corregida en este turno"
        if pages:
            text += f", {pages} páginas"
        text += "). El usuario ya ve la vista previa y puede abrirlo en el visor."
        if missing:
            text += (
                f" Imágenes no encontradas (se dejó un aviso en su lugar): {', '.join(missing)}."
            )
        if problem and not preview:
            text += " Sin vista previa: el sandbox no respondió."
        return text, {"archivos": [entry]}

    return [
        StructuredTool.from_function(
            coroutine=generar_documento,
            name="generar_documento",
            description=DESCRIPTION,
            args_schema=Documento,
            response_format="content_and_artifact",
        )
    ]


class ReadArgs(BaseModel):
    archivo: str = Field(
        description="Nombre del documento generado (p. ej. 'informe-gsi.docx') o su título"
    )


def build_read_tool(files: FileStore) -> BaseTool:
    async def leer_documento(archivo: str) -> str:
        hilo = current_thread()
        found = files.find(hilo, archivo)
        meta = found[0] if found else None
        if meta is None or meta.serie is None:
            meta = files.latest_in_series(hilo, slug(archivo.rsplit(".", 1)[0]))
        elif (latest := files.latest_in_series(hilo, meta.serie)) is not None:
            meta = latest
        estructura = files.structure(meta.id) if meta else None
        if estructura is None:
            return f"Error: no encontré un documento generado '{archivo}' en esta conversación."
        if meta.turno and meta.turno == current_turn.get():
            return (
                f"{meta.nombre} (versión {meta.version}, generada en este turno). Si encuentras "
                "un error, llama a generar_documento con la estructura completa corregida y el "
                f"mismo nombre_archivo '{meta.serie}': reemplaza esta misma versión, no crea "
                "otra.\n" + json.dumps(estructura, ensure_ascii=False)
            )
        return (
            f"{meta.nombre} (versión {meta.version}). Para modificarlo, llama a "
            "generar_documento con la estructura completa corregida y el mismo "
            f"nombre_archivo '{meta.serie}' (queda como versión {meta.version + 1}):\n"
            + json.dumps(estructura, ensure_ascii=False)
        )

    return StructuredTool.from_function(
        coroutine=leer_documento,
        name="leer_documento",
        description="Lee la estructura de un documento generado en esta conversación (su "
        "última versión), para modificarlo cuando el usuario pide cambios.",
        args_schema=ReadArgs,
    )


class SaveArgs(BaseModel):
    archivo: str = Field(description="Nombre de un archivo generado en esta conversación")
    parent_id: str | None = Field(
        default=None, description="Carpeta de destino dentro de tars (por omisión, la raíz)"
    )
    nombre: str | None = Field(default=None, description="Nombre con el que se guarda")


def build_save_tool(files: FileStore, scoped_files) -> BaseTool:
    async def files_save_generated(
        archivo: str, parent_id: str | None = None, nombre: str | None = None
    ) -> str:
        found = files.find(current_thread(), archivo)
        if not found:
            return f"Error: no hay un archivo generado llamado '{archivo}' en esta conversación."
        meta, path = found
        try:
            result = await scoped_files.upload_bytes(
                nombre or meta.nombre, path.read_bytes(), parent_id
            )
        except Exception as exc:  # noqa: BLE001 - el error se informa al modelo
            return f"Error: {exc}"
        return f"Guardado en tars: {result}"

    return StructuredTool.from_function(
        coroutine=files_save_generated,
        name="files_save_generated",
        description="Guarda en la carpeta tars de Files un documento, gráfico o tabla generado "
        "en esta conversación. Requiere aprobación del usuario.",
        args_schema=SaveArgs,
    )
