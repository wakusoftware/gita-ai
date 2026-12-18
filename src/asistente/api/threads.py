"""Índice de conversaciones (el contenido vive en el checkpointer de LangGraph)."""

from dataclasses import dataclass
from datetime import UTC, datetime

import aiosqlite

TITLE_MAX = 80


@dataclass
class Thread:
    id: str
    title: str
    created_at: str
    updated_at: str


class ThreadStore:
    def __init__(self, conn: aiosqlite.Connection):
        self._db = conn

    async def setup(self) -> None:
        await self._db.execute(
            "CREATE TABLE IF NOT EXISTS threads ("
            " id TEXT PRIMARY KEY, title TEXT NOT NULL,"
            " created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        await self._db.commit()

    async def touch(self, thread_id: str, first_message: str) -> None:
        now = datetime.now(UTC).isoformat()
        title = " ".join(first_message.split())[:TITLE_MAX] or "Conversación"
        await self._db.execute(
            "INSERT INTO threads (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at",
            (thread_id, title, now, now),
        )
        await self._db.commit()

    async def list(self, limit: int = 100) -> list[Thread]:
        cur = await self._db.execute(
            "SELECT id, title, created_at, updated_at FROM threads"
            " ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        )
        return [Thread(*row) for row in await cur.fetchall()]

    async def exists(self, thread_id: str) -> bool:
        cur = await self._db.execute("SELECT 1 FROM threads WHERE id = ?", (thread_id,))
        return await cur.fetchone() is not None
