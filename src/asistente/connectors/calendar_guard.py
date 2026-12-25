"""Barrera de escritura en la agenda (CU-11, decisión del dueño del 2026-12-25).

Solo se crean eventos, y solo en el calendario principal de las cuentas marcadas `write`
(la de la asistente). Se aplica igual que la de Monday: al mostrar la tarjeta de aprobación
y justo antes de ejecutar, aunque ya se haya aprobado. Editar, responder y borrar eventos
siguen bloqueados por la política.
"""

import re
from typing import Any

CREATE = "create_event"
# Argumentos que no se permiten: otro calendario, series, adjuntos ni dar permisos de edición.
FORBIDDEN = ("recurrenceData", "attachments", "workingLocationProperties")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class CalendarGuard:
    def __init__(self, allowed_tools: set[str], labels: dict[str, str] | None = None):
        self._allowed = allowed_tools
        self._labels = labels or {}  # nombre expuesto -> «Agenda de la asistente (correo)»

    def guards(self, tool_name: str) -> bool:
        return tool_name.endswith(CREATE)

    async def check(self, tool_name: str, args: dict[str, Any]) -> str | None:
        if not self.guards(tool_name):
            return None
        if tool_name not in self._allowed:
            return "Solo se pueden crear eventos en la agenda de la asistente."
        calendar = args.get("calendarId")
        if calendar not in (None, "", "primary"):
            return "Solo se puede crear el evento en el calendario principal de la asistente."
        for arg in FORBIDDEN:
            if args.get(arg):
                return f"No se permite el argumento '{arg}' al crear eventos."
        perms = args.get("guestPermissions") or {}
        if isinstance(perms, dict) and perms.get("guestsCanModify"):
            return "No se permite que los invitados modifiquen el evento."
        for a in _attendees(args):
            if not EMAIL.match(a):
                return f"Correo de invitado inválido: {a}"
        if not args.get("summary") or not args.get("startTime") or not args.get("endTime"):
            return "Faltan el título, el inicio o el fin del evento."
        return None

    def warnings(self, tool_name: str, args: dict[str, Any]) -> list[str]:
        """Para la tarjeta: en qué agenda se crea y a quién se invita (reciben correo)."""
        if not self.guards(tool_name):
            return []
        out = [f"Se crea en: {self._labels.get(tool_name, tool_name.split('__')[0])}."]
        people = _attendees(args)
        out.append(
            f"Google enviará la invitación a: {', '.join(people)}." if people else "Sin invitados."
        )
        return out


def _attendees(args: dict[str, Any]) -> list[str]:
    out = [a.get("email", "") for a in args.get("attendees") or [] if isinstance(a, dict)]
    out += [str(a) for a in args.get("attendeeEmails") or []]
    return [a.strip() for a in out if a and a.strip()]
