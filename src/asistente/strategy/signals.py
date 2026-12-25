"""Datos de entrada comunes del procesamiento estratégico, ya normalizados.

Se leen una vez (agenda pasada y próxima, proyectos, mitigación, Asignaciones, usuarios de
Monday, minutas, compromisos sin tarea y fotos de proyectos) y cada análisis trabaja sobre
este paquete, sin volver a llamar a las fuentes.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from asistente.connectors.asignaciones import _fold
from asistente.meetings.link import event_window

STOP = {
    "de", "del", "la", "las", "el", "los", "y", "e", "en", "con", "para", "por", "a", "al",
    "un", "una", "sobre", "reunion", "reunión", "seguimiento", "revision", "revisión", "sesion",
    "sesión", "mesa", "trabajo", "proyecto", "plan", "fase", "the", "and", "of", "to", "with",
}  # fmt: skip


def split_names(text: str | None) -> list[str]:
    """'Ana Pérez, Luis Gómez y Carla' -> ['Ana Pérez', 'Luis Gómez', 'Carla']."""
    parts = re.split(r"\s*(?:,|;|/|\by\b|\band\b)\s*", text or "")
    return [p.strip() for p in parts if p and p.strip() and len(p.strip()) > 1]


def words(text: str) -> set[str]:
    """Palabras significativas (sin acentos, sin vacías); las siglas cuentan."""
    out = set()
    for w in re.findall(r"[\wÁÉÍÓÚÑáéíóúñ]+", text or ""):
        f = _fold(w)
        if f in STOP or f.isdigit():
            continue
        if len(f) >= 4 or (w.isupper() and len(w) >= 2):
            out.add(f)
    return out


@dataclass
class Event:
    titulo: str
    inicio: datetime
    fin: datetime
    emails: set[str] = field(default_factory=set)
    nombres: list[str] = field(default_factory=list)
    enlace: str | None = None
    serie: str | None = None  # id de la serie (Google) o el título (Carbonio)
    cuentas: list[str] = field(default_factory=list)

    @property
    def minutos(self) -> float:
        return max((self.fin - self.inicio).total_seconds() / 60, 0)


def _declined(raw: dict) -> bool:
    if raw.get("mi_respuesta") == "rechazada" or raw.get("estado") == "cancelada":
        return True
    if raw.get("status") == "cancelled":
        return True
    for a in raw.get("attendees") or []:
        if isinstance(a, dict) and a.get("self") and a.get("responseStatus") == "declined":
            return True
    return False


def events_of(raw_events: list[dict]) -> list[Event]:
    """Eventos con hora (sin los de día completo, rechazados o cancelados)."""
    out = []
    for raw in raw_events:
        window = event_window(raw)
        if window is None or _declined(raw):
            continue
        emails, names = set(), []
        for a in raw.get("attendees") or []:
            if not isinstance(a, dict) or a.get("self") or a.get("resource"):
                continue
            if a.get("email"):
                emails.add(str(a["email"]).lower())
            if a.get("displayName"):
                names.append(str(a["displayName"]))
        title = raw.get("summary") or raw.get("title") or "(sin título)"
        out.append(
            Event(
                titulo=title,
                inicio=window[0],
                fin=window[1],
                emails=emails,
                nombres=names,
                enlace=raw.get("htmlLink") or raw.get("link"),
                serie=raw.get("recurringEventId") or None,
                cuentas=list(raw.get("cuentas") or []),
            )
        )
    return sorted(out, key=lambda e: e.inicio)


@dataclass
class Inputs:
    """Todo lo que leen los análisis. Lo que no se pudo leer queda vacío y en `errores`."""

    hoy: date
    ahora: datetime
    proyectos: list[dict] = field(default_factory=list)  # filas de portfolio.project_rows
    mitigacion: list[dict] = field(default_factory=list)
    asignaciones: list[dict] = field(default_factory=list)  # {nombre, enlace, personas, ...}
    usuarios: list[dict] = field(default_factory=list)  # usuarios de Monday {name, email}
    pasado: list[Event] = field(default_factory=list)
    proximo: list[Event] = field(default_factory=list)
    minutas: list[Any] = field(default_factory=list)  # meetings.store.Meeting
    seguimiento: dict | None = None  # FollowUp.review
    fotos: list[tuple[str, dict]] = field(default_factory=list)  # (fecha, foto), antigua→nueva
    huecos: dict[str, list[tuple[datetime, datetime]]] = field(default_factory=dict)
    errores: list[str] = field(default_factory=list)

    def activos(self) -> list[dict]:
        return [p for p in self.proyectos if p.get("activo")]


def match_project(e: "Event", projects: list[dict], index=None) -> dict | None:
    """Proyecto al que corresponde una reunión, o None.
    1) Título: dos palabras significativas en común (una si el nombre del proyecto tiene una
       o dos). 2) Si no, asistentes: el único proyecto cuyos responsables están invitados."""
    title = words(e.titulo)
    best, best_score = None, 0.0
    for p in projects:
        name = words(p["nombre"])
        if not name:
            continue
        shared = title & name
        need = 1 if len(name) <= 2 else 2
        if len(shared) >= need:
            score = len(shared) / len(name)
            if score > best_score:
                best, best_score = p, score
    if best is not None:
        return best
    if index is None or not e.emails:
        return None
    hits = [
        p
        for p in projects
        if any((index.email_of(n) or "") in e.emails for n in split_names(p.get("responsable")))
    ]
    return hits[0] if len(hits) == 1 else None
