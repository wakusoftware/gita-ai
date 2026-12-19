"""Base de datos (D13): Postgres 17 + pgvector en el contenedor; SQLite solo en pruebas.

`open_database` devuelve, según `DATABASE_URL`, la conexión para las tablas propias
(hilos, auditoría), el checkpointer de LangGraph y el *store* (memoria con búsqueda
semántica, 7.6). Las consultas propias se escriben con `?`; en Postgres se traducen a `%s`.
"""

from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any, Protocol

from asistente.settings import Settings


class Database(Protocol):
    dialect: str  # "sqlite" | "postgres"

    async def execute(self, sql: str, params: tuple = ()) -> None: ...

    async def fetchall(self, sql: str, params: tuple = ()) -> list[tuple]: ...

    async def fetchdicts(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]: ...


class SqliteDatabase:
    dialect = "sqlite"

    def __init__(self, conn):
        self._conn = conn

    async def execute(self, sql: str, params: tuple = ()) -> None:
        await self._conn.execute(sql, params)
        await self._conn.commit()

    async def fetchall(self, sql: str, params: tuple = ()) -> list[tuple]:
        cur = await self._conn.execute(sql, params)
        return [tuple(r) for r in await cur.fetchall()]

    async def fetchdicts(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        cur = await self._conn.execute(sql, params)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r, strict=True)) for r in await cur.fetchall()]


class PostgresDatabase:
    dialect = "postgres"

    def __init__(self, pool):
        self._pool = pool  # filas como dict (lo exige el checkpointer de LangGraph)

    @staticmethod
    def _sql(sql: str) -> str:
        return sql.replace("%", "%%").replace("?", "%s")

    async def execute(self, sql: str, params: tuple = ()) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(self._sql(sql), params)

    async def fetchall(self, sql: str, params: tuple = ()) -> list[tuple]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(self._sql(sql), params)
            return [tuple(r.values()) for r in await cur.fetchall()]

    async def fetchdicts(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(self._sql(sql), params)
            return [dict(r) for r in await cur.fetchall()]


@dataclass
class Storage:
    db: Database
    checkpointer: Any
    store: Any | None  # BaseStore de LangGraph (memoria, 7.6); None si no hay embeddings


async def open_database(settings: Settings, stack: AsyncExitStack, embeddings=None) -> Storage:
    """Abre la base según `DATABASE_URL`; lo que abre queda registrado en `stack`."""
    index = (
        {"dims": embeddings.dims, "embed": embeddings, "fields": ["texto"]}
        if embeddings is not None
        else None
    )
    if settings.database_url.startswith(("postgresql://", "postgres://")):
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from langgraph.store.postgres.aio import AsyncPostgresStore
        from psycopg.rows import dict_row
        from psycopg_pool import AsyncConnectionPool

        pool = AsyncConnectionPool(
            settings.postgres_dsn,
            min_size=1,
            max_size=10,
            open=False,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        )
        await pool.open(wait=True, timeout=30)
        stack.push_async_callback(pool.close)
        checkpointer = AsyncPostgresSaver(pool)
        await checkpointer.setup()
        store = None
        if index:
            store = AsyncPostgresStore(pool, index=index)
            await store.setup()
        return Storage(PostgresDatabase(pool), checkpointer, store)

    import aiosqlite
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    from langgraph.store.memory import InMemoryStore

    path = settings.sqlite_path
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = await stack.enter_async_context(aiosqlite.connect(path))
    checkpointer = AsyncSqliteSaver(conn)
    await checkpointer.setup()
    store = InMemoryStore(index=index) if index else None
    return Storage(SqliteDatabase(conn), checkpointer, store)
