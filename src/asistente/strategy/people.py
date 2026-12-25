"""Personas clave (H10, función 5): quién lleva qué, quién está sobrecargado y con qué
dueños de proyectos críticos hace tiempo que no hay contacto.

La asociación nombre ↔ correo sale de los usuarios de Monday (todos traen correo) y, para
quien no está en Monday, de `config/personas.yaml`. Los nombres no salen hacia el modelo.
"""

import re
from datetime import date, datetime
from pathlib import Path

import yaml

from asistente.connectors.asignaciones import _fold
from asistente.strategy.config import StrategyConfig
from asistente.strategy.signals import Event, Inputs, match_project, split_names  # noqa: F401


def _tokens(name: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9ñ]+", _fold(name)) if len(t) > 1]


class PeopleIndex:
    def __init__(
        self,
        users: list[dict],
        extra: dict[str, str] | None = None,
        owner_names: list[str] | None = None,
    ):
        self._by_email: dict[str, str] = {}
        self._entries: list[tuple[list[str], str]] = []  # (tokens del nombre, correo)
        for u in users or []:
            if u.get("email") and u.get("name"):
                self._add(u["name"], u["email"])
        for name, email in (extra or {}).items():
            if email:
                self._add(name, email)
        self._owner = [set(_tokens(n)) for n in owner_names or [] if n]

    def _add(self, name: str, email: str) -> None:
        email = email.lower().strip()
        self._by_email.setdefault(email, name)
        self._entries.append((_tokens(name), email))

    @classmethod
    def load(cls, config_dir: Path, users: list[dict], owner_names=None) -> "PeopleIndex":
        path = config_dir / "personas.yaml"
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
        return cls(users, (raw or {}).get("correos") or {}, owner_names)

    def is_owner(self, name: str) -> bool:
        toks = set(_tokens(name))
        return bool(toks) and any(o and o <= toks for o in self._owner)

    def email_of(self, name: str) -> str | None:
        """Correo de un nombre: coincidencia exacta, o todas sus palabras (al menos dos) en un
        único usuario. Un nombre de una sola palabra solo cuenta si es inequívoco."""
        toks = _tokens(name)
        if not toks:
            return None
        if "@" in name:
            return name.lower().strip()
        exact = [e for t, e in self._entries if t == toks]
        if exact:
            return exact[0]
        hits = {e for t, e in self._entries if set(toks) <= set(t)}
        if len(hits) == 1:
            return next(iter(hits))
        return None

    def is_person(self, name: str) -> bool:
        """Nombre de una persona (no un equipo como «ED2»): con correo conocido, o al menos
        dos palabras sin cifras."""
        if self.email_of(name):
            return True
        toks = _tokens(name)
        return len(toks) >= 2 and not any(c.isdigit() for c in name)

    def name_of(self, email: str) -> str:
        return self._by_email.get(email.lower(), email)

    def key(self, name: str) -> str:
        """Clave estable de una persona: su correo, o su nombre normalizado."""
        return self.email_of(name) or " ".join(_tokens(name))


def _mentions(text: str, name: str) -> bool:
    """El nombre aparece en el texto (nombre y apellido, o el nombre completo)."""
    toks = _tokens(name)
    if not toks:
        return False
    hay = set(_tokens(text))
    return all(t in hay for t in toks[:2])


def last_contacts(index: PeopleIndex, people: dict[str, str], inputs: Inputs) -> dict[str, date]:
    """Último contacto con cada persona: reunión de la agenda o grabación de Plaud con su
    correo entre los invitados o su nombre en el título o entre los participantes.
    `people`: clave -> nombre visible."""
    out: dict[str, date] = {}

    def seen(key: str, day: date) -> None:
        if key not in out or day > out[key]:
            out[key] = day

    for e in inputs.pasado:
        for key, name in people.items():
            if (
                key in e.emails
                or _mentions(e.titulo, name)
                or any(_mentions(n, name) for n in e.nombres)
            ):
                seen(key, e.inicio.date())
    for m in inputs.minutas:
        day = _day(m.inicio)
        if day is None:
            continue
        texts = [m.titulo, *(m.participantes or []), *((m.evento or {}).get("asistentes") or [])]
        for key, name in people.items():
            if any(_mentions(t, name) or key == str(t).lower() for t in texts):
                seen(key, day)
    return out


def _day(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def project_meetings(projects: list[dict], inputs: Inputs, index=None) -> dict[str, date]:
    """Última reunión (agenda o Plaud) sobre cada proyecto, reconocida por el título."""
    out: dict[str, date] = {}
    pseudo = [
        Event(
            m.titulo, datetime.fromisoformat(str(m.inicio)), datetime.fromisoformat(str(m.inicio))
        )
        for m in inputs.minutas
        if _day(m.inicio)
    ]
    for e in [*inputs.pasado, *pseudo]:
        p = match_project(e, projects, index)
        if p and (p["id"] not in out or e.inicio.date() > out[p["id"]]):
            out[p["id"]] = e.inicio.date()
    return out


def people_view(inputs: Inputs, index: PeopleIndex, cfg: StrategyConfig) -> dict:
    """Carga por responsable y contactos que se enfrían."""
    load: dict[str, dict] = {}

    def person(name: str) -> dict | None:
        if index.is_owner(name) or not index.is_person(name):
            return None
        key = index.key(name)
        if not key:
            return None
        email = index.email_of(name)
        return load.setdefault(
            key,
            {
                "clave": key,
                "persona": index.name_of(email) if email else name,
                "correo": email,
                "proyectos": [],
                "en_riesgo": 0,
                "atencion": 0,
                "asignaciones": 0,
                "vencidas": 0,
            },
        )

    for p in inputs.activos():
        for name in split_names(p.get("responsable")):
            row = person(name)
            if row is None:
                continue
            row["proyectos"].append(
                {"nombre": p["nombre"], "enlace": p.get("enlace"), "nivel": p.get("nivel")}
            )
            row["en_riesgo"] += p.get("nivel") == "alto"
            row["atencion"] += p.get("nivel") == "medio"
    for a in inputs.asignaciones:
        for name in a.get("personas") or []:
            row = person(name)
            if row is None:
                continue
            row["asignaciones"] += 1
            row["vencidas"] += bool(a.get("vencida"))

    high = int(cfg.get("personas", "carga_alta", 4))
    for row in load.values():
        row["sobrecargado"] = len(row["proyectos"]) >= high
        row["puntaje"] = (
            row["en_riesgo"] * 3
            + row["atencion"]
            + row["vencidas"] * 2
            + len(row["proyectos"]) * 0.5
        )
    carga = sorted(load.values(), key=lambda r: (-r["puntaje"], r["persona"]))

    # Contactos que se enfrían: responsables de proyectos en riesgo alto sin reunión
    # reciente sobre esos proyectos ni con ellos (por nombre o correo).
    owned: dict[str, list[dict]] = {}
    names: dict[str, str] = {}
    for p in inputs.activos():
        if p.get("nivel") not in ("alto", "medio"):
            continue
        for name in split_names(p.get("responsable")):
            if index.is_owner(name) or not index.is_person(name):
                continue
            key = index.key(name)
            owned.setdefault(key, []).append(p)
            names.setdefault(key, name)
    contacts = last_contacts(index, names, inputs)
    about = project_meetings(inputs.activos(), inputs, index)
    limit = int(cfg.get("personas", "dias_sin_contacto", 21))
    cooling = []
    for key, projects in owned.items():
        if not any(p.get("nivel") == "alto" for p in projects):
            continue
        dates = [d for d in [contacts.get(key), *(about.get(p["id"]) for p in projects)] if d]
        last = max(dates) if dates else None
        days = (inputs.hoy - last).days if last else None
        if days is not None and days < limit:
            continue
        email = index.email_of(names[key])
        projects = sorted(projects, key=lambda p: p.get("nivel") != "alto")
        cooling.append(
            {
                "clave": key,
                "persona": index.name_of(email) if email else names[key],
                "correo": email,
                "ultimo_contacto": last.isoformat() if last else None,
                "dias": days,
                "proyectos": [
                    {"nombre": p["nombre"], "enlace": p.get("enlace"), "nivel": p.get("nivel")}
                    for p in projects
                ],
                "motivo": (
                    f"La última reunión sobre sus proyectos fue hace {days} días"
                    if days is not None
                    else f"No veo reuniones sobre sus proyectos en los últimos "
                    f"{cfg.historia_dias} días"
                ),
            }
        )
    cooling.sort(
        key=lambda c: (
            -sum(1 for p in c["proyectos"] if p.get("nivel") == "alto"),
            not c["correo"],
            -(c["dias"] if c["dias"] is not None else 999),
        )
    )
    return {"carga": carga, "enfriandose": cooling}
