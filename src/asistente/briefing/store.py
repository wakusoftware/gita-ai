"""Briefings guardados (spec 9.1): uno por día, con la foto de proyectos para comparar."""

import json
from datetime import UTC, datetime

from asistente.db import Database


class BriefingStore:
    def __init__(self, db: Database):
        self.db = db

    async def setup(self) -> None:
        await self.db.execute(
            "CREATE TABLE IF NOT EXISTS briefings ("
            " fecha TEXT PRIMARY KEY, generado TEXT NOT NULL, contenido TEXT NOT NULL,"
            " foto TEXT)"
        )

    async def save(self, fecha: str, contenido: dict, foto: dict | None) -> None:
        await self.db.execute(
            "INSERT INTO briefings (fecha, generado, contenido, foto) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (fecha) DO UPDATE SET generado = excluded.generado,"
            " contenido = excluded.contenido, foto = excluded.foto",
            (
                fecha,
                datetime.now(UTC).isoformat(timespec="seconds"),
                json.dumps(contenido, ensure_ascii=False),
                json.dumps(foto, ensure_ascii=False) if foto is not None else None,
            ),
        )

    async def get(self, fecha: str) -> dict | None:
        rows = await self.db.fetchdicts("SELECT contenido FROM briefings WHERE fecha = ?", (fecha,))
        return json.loads(rows[0]["contenido"]) if rows else None

    async def latest(self) -> dict | None:
        rows = await self.db.fetchdicts(
            "SELECT contenido FROM briefings ORDER BY fecha DESC LIMIT 1"
        )
        return json.loads(rows[0]["contenido"]) if rows else None

    async def dates(self, limit: int = 60) -> list[str]:
        rows = await self.db.fetchall(
            "SELECT fecha FROM briefings ORDER BY fecha DESC LIMIT ?", (limit,)
        )
        return [r[0] for r in rows]

    async def previous_snapshot(self, before: str) -> dict | None:
        """La foto del último briefing anterior a `before` (otro día)."""
        rows = await self.db.fetchdicts(
            "SELECT foto FROM briefings WHERE fecha < ? AND foto IS NOT NULL"
            " ORDER BY fecha DESC LIMIT 1",
            (before,),
        )
        return json.loads(rows[0]["foto"]) if rows else None

    async def snapshots(self, limit: int = 60) -> list[tuple[str, dict]]:
        """Fotos de proyectos guardadas, de la más antigua a la más reciente (radar, H10)."""
        rows = await self.db.fetchdicts(
            "SELECT fecha, foto FROM briefings WHERE foto IS NOT NULL ORDER BY fecha DESC LIMIT ?",
            (limit,),
        )
        return [(r["fecha"], json.loads(r["foto"])) for r in reversed(rows)]

    async def trend(self, limit: int = 30) -> list[dict]:
        """Serie diaria por tablero (avance promedio, en riesgo) para los gráficos."""
        rows = await self.db.fetchdicts(
            "SELECT fecha, contenido FROM briefings ORDER BY fecha DESC LIMIT ?", (limit,)
        )
        out = []
        for r in reversed(rows):
            content = json.loads(r["contenido"])
            for b in (content.get("proyectos") or {}).get("tableros") or []:
                out.append(
                    {
                        "fecha": r["fecha"],
                        "key": b.get("key"),
                        "avance_promedio": b.get("avance_promedio"),
                        "en_riesgo": b.get("en_riesgo"),
                        "atencion": b.get("atencion"),
                    }
                )
        return out
