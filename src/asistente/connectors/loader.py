"""Arranque de los conectores MCP: una sesión persistente por conector, filtrada por su política.

Si un conector falla, los demás siguen y el fallo queda en el estado para la interfaz.
"""

import asyncio
import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Literal

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

from asistente.connectors.auth import MissingCredential, server_env
from asistente.connectors.policy import Level, Policy
from asistente.connectors.registry import ConnectorSpec, ZoneViolation, check_zone
from asistente.settings import Settings, Zone

log = logging.getLogger(__name__)

State = Literal["ok", "error", "disabled"]
STARTUP_TIMEOUT_S = 90  # npx puede descargar el paquete la primera vez


@dataclass
class ToolInfo:
    name: str
    level: Level
    classified: bool


@dataclass
class ConnectorStatus:
    name: str
    state: State
    detail: str = ""
    tools: list[ToolInfo] = field(default_factory=list)

    @property
    def unclassified(self) -> list[str]:
        return [t.name for t in self.tools if not t.classified]


@dataclass
class LoadedConnector:
    spec: ConnectorSpec
    policy: Policy
    tools: list[BaseTool]


def _connection(spec: ConnectorSpec, settings: Settings) -> dict:
    if spec.transport == "stdio":
        if not spec.command:
            raise ValueError(f"El conector '{spec.name}' usa stdio y no define command.")
        return {
            "transport": "stdio",
            "command": spec.command,
            "args": spec.args,
            "env": server_env(spec, settings),
        }
    raise NotImplementedError(f"Transporte '{spec.transport}' disponible a partir de H2.")


class ConnectorManager:
    """Mantiene abiertas las sesiones MCP mientras viva la aplicación."""

    def __init__(self, settings: Settings, model_zone: Zone, exposed: frozenset[Level]):
        self._settings = settings
        self._model_zone = model_zone
        self._exposed = exposed
        self._stack = AsyncExitStack()
        self.loaded: dict[str, LoadedConnector] = {}
        self.status: dict[str, ConnectorStatus] = {}

    @property
    def tools(self) -> list[BaseTool]:
        return [t for c in self.loaded.values() for t in c.tools]

    def connector_of(self, tool_name: str) -> str | None:
        for name, c in self.loaded.items():
            if any(t.name == tool_name for t in c.tools):
                return name
        return None

    async def start(self, specs: list[ConnectorSpec]) -> None:
        for spec in specs:
            if not spec.enabled:
                self.status[spec.name] = ConnectorStatus(spec.name, "disabled", "deshabilitado")
                continue
            try:
                await asyncio.wait_for(self._start_one(spec), STARTUP_TIMEOUT_S)
            except (MissingCredential, ZoneViolation, NotImplementedError) as exc:
                self.status[spec.name] = ConnectorStatus(spec.name, "error", str(exc))
            except TimeoutError:
                msg = f"no respondió en {STARTUP_TIMEOUT_S} s"
                self.status[spec.name] = ConnectorStatus(spec.name, "error", msg)
            except Exception as exc:  # noqa: BLE001 - un conector caído no detiene a los demás
                log.exception("Fallo al arrancar el conector %s", spec.name)
                self.status[spec.name] = ConnectorStatus(spec.name, "error", _describe(exc))

    async def _start_one(self, spec: ConnectorSpec) -> None:
        check_zone(spec, self._model_zone)
        policy = Policy.load(spec.policy)
        client = MultiServerMCPClient({spec.name: _connection(spec, self._settings)})

        async with AsyncExitStack() as local:
            session = await local.enter_async_context(client.session(spec.name))
            all_tools = await load_mcp_tools(session, server_name=spec.name)
            # Éxito: la sesión pasa a vivir con la aplicación.
            self._stack.push_async_exit(local.pop_all())

        infos = [
            ToolInfo(t.name, policy.level_for(t.name), policy.is_classified(t.name))
            for t in all_tools
        ]
        allowed = [t for t in all_tools if policy.allowed(t.name, self._exposed)]
        unclassified = policy.unclassified(t.name for t in all_tools)
        if unclassified:
            log.warning("%s: herramientas sin clasificar (bloqueadas): %s", spec.name, unclassified)

        self.loaded[spec.name] = LoadedConnector(spec, policy, allowed)
        detail = f"{len(allowed)} de {len(all_tools)} herramientas expuestas"
        self.status[spec.name] = ConnectorStatus(spec.name, "ok", detail, infos)

    async def aclose(self) -> None:
        await self._stack.aclose()


def _describe(exc: BaseException) -> str:
    # Los errores de anyio llegan agrupados; se muestra el primero, que es el útil.
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return f"{type(exc).__name__}: {exc}"[:300]
