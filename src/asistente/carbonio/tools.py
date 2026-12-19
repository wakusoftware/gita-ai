"""Herramientas de Carbonio para el agente. La política decide cuáles se exponen y cuáles
requieren aprobación (config/policies/carbonio.yaml)."""

import json
from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from asistente.carbonio.client import CarbonioError, CarbonioUnavailable
from asistente.carbonio.files import ScopedFiles
from asistente.carbonio.mail import Mail


def _safe(
    fn: Callable[..., Awaitable[Any]], hint: Callable[[], str] | None = None
) -> Callable[..., Awaitable[str]]:
    async def run(**kwargs: Any) -> str:
        try:
            return json.dumps(await fn(**kwargs), ensure_ascii=False, default=str)
        except CarbonioUnavailable as exc:
            return json.dumps({"error": hint() if hint else str(exc)}, ensure_ascii=False)
        except (CarbonioError, ValueError) as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

    return run


class MailSearch(BaseModel):
    query: str = Field(
        default="in:inbox",
        description='Consulta de Carbonio: "in:inbox", "from:ana", "subject:informe", '
        '"after:2026/12/01", "is:unread", combinables con espacios',
    )
    limit: int = Field(default=10, ge=1, le=25)


class MessageId(BaseModel):
    message_id: str


class ConversationId(BaseModel):
    conversation_id: str


class MailCompose(BaseModel):
    to: list[str] = Field(description="Direcciones de correo de los destinatarios")
    subject: str
    body: str = Field(description="Cuerpo en texto plano")
    cc: list[str] = []


class MailReply(BaseModel):
    message_id: str
    body: str
    reply_all: bool = False


class FolderArg(BaseModel):
    folder_id: str | None = Field(default=None, description="Carpeta dentro de tars; vacío = tars")


class Keywords(BaseModel):
    keywords: list[str] = Field(description="Palabras a buscar en nombres de archivo")


class NodeId(BaseModel):
    node_id: str


class NewFolder(BaseModel):
    name: str
    parent_id: str | None = Field(default=None, description="Carpeta dentro de tars; vacío = tars")


class NewFile(BaseModel):
    name: str = Field(description="Nombre con extensión, p. ej. informe.md")
    content: str = Field(description="Contenido de texto (txt, md, csv, json)")
    parent_id: str | None = None


class UpdateFile(BaseModel):
    node_id: str
    content: str


class Rename(BaseModel):
    node_id: str
    new_name: str


class Move(BaseModel):
    node_id: str
    destination_id: str


def build_carbonio_tools(mail: Mail, files: ScopedFiles) -> list[BaseTool]:
    spec = [
        (
            "mail_search",
            "Busca correos en Carbonio (sin abrirlos ni marcarlos como leídos).",
            MailSearch,
            mail.search,
        ),
        (
            "mail_read",
            "Lee un correo completo por id. No lo marca como leído.",
            MessageId,
            mail.read,
        ),
        (
            "mail_thread",
            "Lee todos los mensajes de una conversación de correo.",
            ConversationId,
            lambda conversation_id: mail.thread(conversation_id),
        ),
        (
            "mail_send",
            "Envía un correo nuevo. Requiere aprobación del usuario.",
            MailCompose,
            mail.send,
        ),
        (
            "mail_reply",
            "Responde un correo (al remitente o a todos). Requiere aprobación.",
            MailReply,
            mail.reply,
        ),
        (
            "mail_save_draft",
            "Guarda un borrador de correo sin enviarlo. Requiere aprobación.",
            MailCompose,
            mail.save_draft,
        ),
        (
            "files_list",
            "Lista archivos y carpetas dentro de la carpeta tars de Files.",
            FolderArg,
            lambda folder_id=None: files.list_folder(folder_id),
        ),
        (
            "files_search",
            "Busca archivos por nombre dentro de la carpeta tars.",
            Keywords,
            files.search,
        ),
        (
            "files_read",
            "Lee el texto de un archivo de tars (txt, md, csv, pdf, docx, xlsx).",
            NodeId,
            files.read,
        ),
        (
            "files_create_folder",
            "Crea una carpeta dentro de tars. Requiere aprobación.",
            NewFolder,
            files.create_folder,
        ),
        (
            "files_upload",
            "Crea un archivo de texto dentro de tars. Requiere aprobación.",
            NewFile,
            files.upload_text,
        ),
        (
            "files_update",
            "Reemplaza el contenido de un archivo de tars (nueva versión). Requiere aprobación.",
            UpdateFile,
            files.update_text,
        ),
        (
            "files_rename",
            "Renombra un archivo o carpeta de tars. Requiere aprobación.",
            Rename,
            files.rename,
        ),
        (
            "files_move",
            "Mueve un archivo o carpeta a otra carpeta dentro de tars. Requiere aprobación.",
            Move,
            files.move,
        ),
    ]
    return [
        StructuredTool.from_function(
            coroutine=_safe(fn, mail._c.blocked_hint if name.startswith("mail_") else None),
            name=name,
            description=desc,
            args_schema=schema,
        )
        for name, desc, schema, fn in spec
    ]
