"""Estado de la aplicación en ejecución: conectores, agente, conversaciones."""

from contextlib import AsyncExitStack
from dataclasses import dataclass

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from asistente.agent.builder import build_agent
from asistente.api.threads import ThreadStore
from asistente.connectors.loader import ConnectorManager
from asistente.connectors.policy import Level
from asistente.connectors.registry import load_registry
from asistente.llm.factory import ModelProfile, build_chat_model
from asistente.settings import Settings

# Las herramientas `write` se exponen cuando existan las aprobaciones (H4).
EXPOSED_LEVELS = frozenset({Level.READ})


@dataclass
class Runtime:
    settings: Settings
    main: ModelProfile
    connectors: ConnectorManager
    threads: ThreadStore
    agent: object
    _stack: AsyncExitStack

    async def aclose(self) -> None:
        await self._stack.aclose()


async def start_runtime(
    settings: Settings,
    main: ModelProfile | None = None,
    fast: ModelProfile | None = None,
) -> Runtime:
    main = main or build_chat_model(settings, "main")
    fast = fast or build_chat_model(settings, "fast")

    stack = AsyncExitStack()
    try:
        db_path = settings.sqlite_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = await stack.enter_async_context(aiosqlite.connect(db_path))
        checkpointer = AsyncSqliteSaver(conn)
        await checkpointer.setup()
        threads = ThreadStore(conn)
        await threads.setup()

        connectors = ConnectorManager(settings, main.zone, EXPOSED_LEVELS)
        stack.push_async_callback(connectors.aclose)
        await connectors.start(load_registry(settings.config_dir))

        agent = build_agent(settings, main.model, fast.model, connectors.tools, checkpointer)
    except BaseException:
        await stack.aclose()
        raise
    return Runtime(settings, main, connectors, threads, agent, stack)
