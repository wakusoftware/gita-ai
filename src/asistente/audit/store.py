"""Registro de auditoría (sección 11.6): cada llamada a herramienta y cada decisión de aprobación.

No se guardan resultados (transcripciones, descripciones de eventos), solo su tamaño.
"""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import aiosqlite
from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.config import get_config

from asistente.connectors.write_guard import WriteGuard

ARGS_MAX = 1_000


@dataclass
class AuditRow:
    ts: str
    thread_id: str | None
    connector: str | None
    tool: str
    args: str
    kind: str  # call | decision
    status: str  # ok | error | blocked | approve | edit | reject
    result_chars: int | None = None
    duration_ms: int | None = None
    note: str | None = None


class AuditStore:
    def __init__(self, conn: aiosqlite.Connection):
        self._db = conn

    async def setup(self) -> None:
        await self._db.execute(
            "CREATE TABLE IF NOT EXISTS audit ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, thread_id TEXT,"
            " connector TEXT, tool TEXT NOT NULL, args TEXT NOT NULL, kind TEXT NOT NULL,"
            " status TEXT NOT NULL, result_chars INTEGER, duration_ms INTEGER, note TEXT)"
        )
        await self._db.commit()

    async def add(self, row: AuditRow) -> None:
        await self._db.execute(
            "INSERT INTO audit (ts, thread_id, connector, tool, args, kind, status,"
            " result_chars, duration_ms, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                row.ts,
                row.thread_id,
                row.connector,
                row.tool,
                row.args,
                row.kind,
                row.status,
                row.result_chars,
                row.duration_ms,
                row.note,
            ),
        )
        await self._db.commit()

    async def list(self, limit: int = 200, thread_id: str | None = None) -> list[dict]:
        sql = "SELECT * FROM audit"
        params: tuple = ()
        if thread_id:
            sql += " WHERE thread_id = ?"
            params = (thread_id,)
        cur = await self._db.execute(sql + " ORDER BY id DESC LIMIT ?", (*params, limit))
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r, strict=True)) for r in await cur.fetchall()]


def now() -> str:
    return datetime.now(UTC).isoformat()


def args_summary(args: Any) -> str:
    return json.dumps(args, ensure_ascii=False, default=str)[:ARGS_MAX]


def current_thread() -> str | None:
    try:
        return get_config().get("configurable", {}).get("thread_id")
    except RuntimeError:
        return None


class GuardAndAudit(AgentMiddleware):
    """Aplica la barrera de escritura y registra cada llamada con su resultado."""

    def __init__(
        self,
        store: AuditStore,
        guard: WriteGuard | None,
        connector_of: Callable[[str], str | None],
    ):
        super().__init__()
        self._store = store
        self._guard = guard
        self._connector_of = connector_of

    async def awrap_tool_call(self, request: ToolCallRequest, handler):
        call = request.tool_call
        name, args = call["name"], call.get("args", {})
        row = AuditRow(
            ts=now(),
            thread_id=current_thread(),
            connector=self._connector_of(name),
            tool=name,
            args=args_summary(args),
            kind="call",
            status="ok",
        )
        reason = await self._guard.check(name, args) if self._guard else None
        if reason:
            row.status, row.note = "blocked", reason
            await self._store.add(row)
            return ToolMessage(
                content=f"Escritura bloqueada por la política: {reason}",
                tool_call_id=call["id"],
                name=name,
                status="error",
            )
        start = time.monotonic()
        result = await handler(request)
        row.duration_ms = int((time.monotonic() - start) * 1000)
        if isinstance(result, ToolMessage):
            row.result_chars = len(result.text)
            row.status = "error" if result.status == "error" else "ok"
        await self._store.add(row)
        return result
