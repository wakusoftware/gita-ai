"""Migración única de SQLite a Postgres (D13).

Al primer arranque con Postgres, si existe `data/asistente.db`, se copian los hilos, la
auditoría y todo el estado de LangGraph (checkpoints y escrituras pendientes, así sobreviven
las aprobaciones a medio camino). Queda marcado en la tabla `meta` y no se repite. El archivo
SQLite se conserva como respaldo.
"""

import logging
from collections import defaultdict

from asistente.db import Storage
from asistente.settings import Settings

log = logging.getLogger(__name__)
FLAG = "sqlite_migrated"


async def migrate_from_sqlite_once(settings: Settings, storage: Storage) -> dict | None:
    if storage.db.dialect != "postgres":
        return None
    db = storage.db
    await db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    if await db.fetchall("SELECT 1 FROM meta WHERE key = ?", (FLAG,)):
        return None
    source = settings.data_dir / "asistente.db"
    if not source.exists():
        await db.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (FLAG, "sin origen"))
        return None
    counts = await copy_sqlite(source, storage)
    await db.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (FLAG, str(counts)))
    log.info("Migración desde SQLite completada: %s", counts)
    return counts


async def copy_sqlite(source, storage: Storage) -> dict:
    import aiosqlite
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    from asistente.db import SqliteDatabase

    counts = {"hilos": 0, "auditoria": 0, "checkpoints": 0}
    async with aiosqlite.connect(source) as conn:
        old = SqliteDatabase(conn)
        tables = {r[0] for r in await old.fetchall("SELECT name FROM sqlite_master")}
        if "threads" in tables:
            for row in await old.fetchall(
                "SELECT id, title, created_at, updated_at FROM threads"
            ):
                await storage.db.execute(
                    "INSERT INTO threads (id, title, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?) ON CONFLICT (id) DO NOTHING",
                    row,
                )
                counts["hilos"] += 1
        if "audit" in tables:
            cols = (
                "ts, thread_id, connector, tool, args, kind, status,"
                " result_chars, duration_ms, note"
            )
            for row in await old.fetchall(f"SELECT {cols} FROM audit ORDER BY id"):
                await storage.db.execute(
                    f"INSERT INTO audit ({cols}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", row
                )
                counts["auditoria"] += 1
        if "checkpoints" in tables:
            saver = AsyncSqliteSaver(conn)
            items = [t async for t in saver.alist(None)]
            # Del más antiguo al más reciente: cada uno apunta a su padre ya copiado.
            items.sort(key=lambda t: t.checkpoint["id"])
            for t in items:
                cfg = t.config["configurable"]
                target = t.parent_config or {
                    "configurable": {
                        "thread_id": cfg["thread_id"],
                        "checkpoint_ns": cfg.get("checkpoint_ns", ""),
                    }
                }
                saved = await storage.checkpointer.aput(
                    target, t.checkpoint, t.metadata, t.checkpoint["channel_versions"]
                )
                writes: dict[str, list] = defaultdict(list)
                for task_id, channel, value in t.pending_writes or []:
                    writes[task_id].append((channel, value))
                for task_id, items_ in writes.items():
                    await storage.checkpointer.aput_writes(saved, items_, task_id)
                counts["checkpoints"] += 1
    return counts
