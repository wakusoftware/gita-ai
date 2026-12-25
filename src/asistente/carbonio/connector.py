"""Arranque del conector nativo de Carbonio."""

from dataclasses import dataclass

import httpx
from langchain_core.tools import BaseTool

from asistente.carbonio.calendar import CarbonioCalendar
from asistente.carbonio.client import CarbonioClient
from asistente.carbonio.files import ScopedFiles
from asistente.carbonio.mail import Mail
from asistente.carbonio.tools import build_carbonio_tools
from asistente.connectors.auth import MissingCredential
from asistente.settings import Settings

FILES_WRITE_TOOLS = {
    "files_create_folder",
    "files_upload",
    "files_update",
    "files_rename",
    "files_move",
    "files_save_generated",  # documento o gráfico generado → tars (7.10)
}
FILES_TOOLS = FILES_WRITE_TOOLS | {"files_list", "files_read"}
MAIL_SEND_TOOLS = {"mail_send", "mail_reply", "mail_save_draft"}


@dataclass
class CarbonioConnector:
    client: CarbonioClient
    files: ScopedFiles
    mail: Mail
    tools: list[BaseTool]
    calendar: CarbonioCalendar | None = None  # fuente de la agenda única, sin herramienta propia
    mail_problem: str | None = None  # None = correo disponible

    @property
    def status_note(self) -> str:
        return (
            "correo disponible"
            if not self.mail_problem
            else f"correo NO disponible: {self.mail_problem}"
        )

    async def aclose(self) -> None:
        await self.client.aclose()

    @property
    def domain(self) -> str | None:
        email = self.client.email or ""
        return email.split("@", 1)[1].lower() if "@" in email else None

    async def check(self, tool: str, args: dict) -> str | None:
        """Barrera: Files solo dentro de la carpeta permitida."""
        if tool in FILES_TOOLS:
            return await self.files.check_args(tool, args)
        return None

    def warnings(self, tool: str, args: dict) -> list[str]:
        """Avisos para la tarjeta: destinatarios fuera del dominio del usuario."""
        if tool not in MAIL_SEND_TOOLS or not self.domain:
            return []
        recipients = list(args.get("to") or []) + list(args.get("cc") or [])
        external = [a for a in recipients if not a.lower().endswith("@" + self.domain)]
        return (
            [f"Destinatarios externos a @{self.domain}: {', '.join(external)}"] if external else []
        )


async def start_carbonio(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> CarbonioConnector:
    if not (
        settings.carbonio_webmail_url and settings.carbonio_user_name and settings.carbonio_password
    ):
        raise MissingCredential(
            "Faltan CARBONIO_WEBMAIL_URL, CARBONIO_USER_NAME o CARBONIO_PASSWORD (escríbelos en "
            ".env y ejecuta `uv run asistente secrets import`)."
        )
    client = CarbonioClient(
        settings.carbonio_webmail_url,
        settings.carbonio_user_name,
        settings.carbonio_password.get_secret_value(),
        min_interval_s=settings.carbonio_min_interval_s,
        transport=transport,
    )
    try:
        await client.login()
    except BaseException:
        await client.aclose()
        raise
    files = ScopedFiles(client, settings.carbonio_files_root_id)
    mail = Mail(client)
    connector = CarbonioConnector(
        client,
        files,
        mail,
        build_carbonio_tools(mail, files),
        calendar=CarbonioCalendar(client, settings.timezone),
    )
    # Files funciona aunque el correo esté bloqueado: se informa, no se detiene el conector.
    connector.mail_problem = await mail.health()
    return connector
