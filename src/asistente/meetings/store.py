"""Índice local de reuniones (6.4): una fila por grabación de Plaud con su minuta resumida,
compromisos extraídos y el evento de la agenda con el que coincide. Base de CU-04, CU-06,
CU-07 y del briefing. Los compromisos salen tal cual del resumen de Plaud (sin modelo)."""

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from asistente.db import Database


@dataclass
class Meeting:
    plaud_id: str
    titulo: str
    inicio: str | None  # ISO 8601 con zona
    fin: str | None = None
    duracion_min: float | None = None
    resumen: str = ""  # resumen de Plaud (Markdown)
    participantes: list[str] = field(default_factory=list)
    compromisos: list[dict] = field(default_factory=list)  # {texto, hecho}
    pendientes: list[str] = field(default_factory=list)  # asuntos sin resolver
    evento: dict | None = None  # ver link.event_summary
    version: str = ""
    indexado: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


COLUMNS = (
    "plaud_id, titulo, inicio, fin, duracion_min, resumen, participantes, compromisos,"
    " pendientes, evento, version, indexado"
)


class MeetingStore:
    def __init__(self, db: Database):
        self.db = db

    async def setup(self) -> None:
        await self.db.execute(
            "CREATE TABLE IF NOT EXISTS reuniones ("
            " plaud_id TEXT PRIMARY KEY, titulo TEXT NOT NULL, inicio TEXT, fin TEXT,"
            " duracion_min REAL, resumen TEXT, participantes TEXT, compromisos TEXT,"
            " pendientes TEXT,"
            " evento TEXT, version TEXT NOT NULL, indexado TEXT NOT NULL)"
        )

    async def versions(self) -> dict[str, str]:
        rows = await self.db.fetchall("SELECT plaud_id, version FROM reuniones")
        return {r[0]: r[1] for r in rows}

    async def save(self, m: Meeting) -> None:
        m.indexado = _now()
        await self.db.execute(
            f"INSERT INTO reuniones ({COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (plaud_id) DO UPDATE SET titulo = excluded.titulo,"
            " inicio = excluded.inicio, fin = excluded.fin,"
            " duracion_min = excluded.duracion_min, resumen = excluded.resumen,"
            " participantes = excluded.participantes, compromisos = excluded.compromisos,"
            " pendientes = excluded.pendientes,"
            " evento = excluded.evento, version = excluded.version,"
            " indexado = excluded.indexado",
            (
                m.plaud_id,
                m.titulo,
                m.inicio,
                m.fin,
                m.duracion_min,
                m.resumen,
                json.dumps(m.participantes, ensure_ascii=False),
                json.dumps(m.compromisos, ensure_ascii=False),
                json.dumps(m.pendientes, ensure_ascii=False),
                json.dumps(m.evento, ensure_ascii=False) if m.evento else None,
                m.version,
                m.indexado,
            ),
        )

    async def remove(self, plaud_id: str) -> None:
        await self.db.execute("DELETE FROM reuniones WHERE plaud_id = ?", (plaud_id,))

    async def get(self, plaud_id: str) -> Meeting | None:
        rows = await self.db.fetchdicts(
            f"SELECT {COLUMNS} FROM reuniones WHERE plaud_id = ?", (plaud_id,)
        )
        return _meeting(rows[0]) if rows else None

    async def between(self, desde: str | None = None, hasta: str | None = None) -> list[Meeting]:
        """Reuniones con inicio en [desde, hasta) (comparación de texto ISO en UTC)."""
        sql, params = f"SELECT {COLUMNS} FROM reuniones WHERE 1 = 1", []
        if desde:
            sql += " AND inicio >= ?"
            params.append(desde)
        if hasta:
            sql += " AND inicio < ?"
            params.append(hasta)
        rows = await self.db.fetchdicts(sql + " ORDER BY inicio DESC", tuple(params))
        return [_meeting(r) for r in rows]

    async def count(self) -> int:
        rows = await self.db.fetchall("SELECT COUNT(*) FROM reuniones")
        return int(rows[0][0]) if rows else 0


def _load(value, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except ValueError:
        return default


def _meeting(row: dict) -> Meeting:
    return Meeting(
        plaud_id=row["plaud_id"],
        titulo=row["titulo"],
        inicio=row["inicio"],
        fin=row["fin"],
        duracion_min=row["duracion_min"],
        resumen=row["resumen"] or "",
        participantes=_load(row["participantes"], []),
        compromisos=_load(row["compromisos"], []),
        pendientes=_load(row["pendientes"], []),
        evento=_load(row["evento"], None),
        version=row["version"],
        indexado=row["indexado"],
    )
