"""Índice de conversaciones (el contenido vive en el checkpointer de LangGraph)."""

from dataclasses import dataclass
from datetime import UTC, datetime

from asistente.db import Database

TITLE_MAX = 80


@dataclass
class Thread:
    id: str
    title: str
    created_at: str
    updated_at: str


class ThreadStore:
    def __init__(self, db: Database):
        self._db = db

    async def setup(self) -> None:
        await self._db.execute(
            "CREATE TABLE IF NOT EXISTS threads ("
            " id TEXT PRIMARY KEY, title TEXT NOT NULL,"
            " created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )

    async def touch(self, thread_id: str, first_message: str) -> None:
        now = datetime.now(UTC).isoformat()
        title = " ".join(first_message.split())[:TITLE_MAX] or "Conversación"
        await self._db.execute(
            "INSERT INTO threads (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at",
            (thread_id, title, now, now),
        )

    async def list(self, limit: int = 100) -> list[Thread]:
        rows = await self._db.fetchall(
            "SELECT id, title, created_at, updated_at FROM threads"
            " ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        )
        return [Thread(*row) for row in rows]

    async def exists(self, thread_id: str) -> bool:
        return bool(await self._db.fetchall("SELECT 1 FROM threads WHERE id = ?", (thread_id,)))
