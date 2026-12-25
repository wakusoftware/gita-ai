"""Arranque de los conectores MCP: una sesión persistente por conector, filtrada por su política.

Si un conector falla, los demás siguen y el fallo queda en el estado para la interfaz.
"""

import asyncio
import functools
import logging
import socket
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import httpx
from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

from asistente.connectors.auth import MissingCredential, server_env
from asistente.connectors.google_oauth import GoogleAccountAuth, GoogleAuthError, full_scopes
from asistente.connectors.policy import Level, Policy
from asistente.connectors.registry import (
    Account,
    ConnectorSpec,
    GoogleOAuth,
    ServerManagedOAuth,
    ZoneViolation,
    check_zone,
)
from asistente.connectors.sealed_home import SealedHome
from asistente.settings import Settings, Zone

log = logging.getLogger(__name__)

State = Literal["ok", "error", "disabled"]


class SessionMissing(Exception):
    """El conector necesita un inicio de sesión que aún no se hizo."""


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
    account: Account | None
    policy: Policy
    tools: list[BaseTool]


NativeFactory = Callable[[Settings], Awaitable[Any]]


def default_native_factories() -> dict[str, NativeFactory]:
    from asistente.carbonio.connector import start_carbonio

    return {"carbonio": start_carbonio}


def connection_name(spec: ConnectorSpec, account: Account | None) -> str:
    return f"{spec.name}_{account.id}" if account else spec.name


def tool_prefix(spec: ConnectorSpec, account: Account | None) -> str:
    # Con varias cuentas el nombre lleva la cuenta: calendar_personal__list_events.
    return f"{connection_name(spec, account)}__" if account else ""


def google_auth_for(spec: ConnectorSpec, account: Account, settings: Settings) -> GoogleAccountAuth:
    if not isinstance(spec.auth, GoogleOAuth):
        raise ValueError(f"El conector '{spec.name}' no usa OAuth de Google.")
    key = settings.google_token_key.get_secret_value() if settings.google_token_key else None
    scopes = list(spec.auth.scopes) + (list(account.write_scopes) if account.write else [])
    return GoogleAccountAuth(settings.secrets_dir, account.id, scopes, key)


def sealed_home_for(spec: ConnectorSpec, settings: Settings) -> SealedHome | None:
    auth = spec.auth
    if not isinstance(auth, ServerManagedOAuth) or not auth.bundle or not auth.home_subdir:
        return None
    key = settings.google_token_key.get_secret_value() if settings.google_token_key else None
    return SealedHome(settings.secrets_dir / auth.bundle, auth.home_subdir, key)


async def _connection(
    spec: ConnectorSpec,
    account: Account | None,
    settings: Settings,
    home: Path | None = None,
) -> dict:
    if spec.transport == "stdio":
        if not spec.command:
            raise ValueError(f"El conector '{spec.name}' usa stdio y no define command.")
        args = [a.replace("{account}", account.id) if account else a for a in spec.args]
        return {
            "transport": "stdio",
            "command": spec.command,
            "args": args,
            "env": {
                **spec.env,
                **server_env(spec, settings),
                **({"HOME": str(home)} if home else {}),
            },
        }
    if not spec.url:
        raise ValueError(f"El conector '{spec.name}' usa http y no define url.")
    conn: dict = {"transport": "streamable_http", "url": spec.url}
    if isinstance(spec.auth, GoogleOAuth):
        if account is None:
            raise ValueError(f"El conector '{spec.name}' usa OAuth de Google y no define cuentas.")
        auth = google_auth_for(spec, account, settings)
        # Renovar ahora: una sesión vencida se detecta al arrancar, no en la primera pregunta.
        await auth.access_token()
        conn["auth"] = auth.httpx_auth()
    return conn


class ConnectorManager:
    """Mantiene abiertas las sesiones MCP mientras viva la aplicación."""

    def __init__(
        self,
        settings: Settings,
        model_zone: Zone,
        exposed: frozenset[Level],
        native_factories: dict[str, NativeFactory] | None = None,
    ):
        self._settings = settings
        self._model_zone = model_zone
        self._exposed = exposed
        self._stack = AsyncExitStack()
        self.loaded: dict[str, LoadedConnector] = {}
        self.status: dict[str, ConnectorStatus] = {}
        self.levels: dict[str, Level] = {}  # nombre expuesto -> nivel en la política
        self.natives: dict[str, Any] = {}  # conectores nativos en marcha (p. ej. carbonio)
        # Sesiones MCP que se pueden reabrir si el servidor se cae (p. ej. Plaud por stdio
        # tras dormir la Mac): conexión, llamada real por herramienta y candado por conector.
        self._connections: dict[str, dict] = {}
        self._calls: dict[tuple[str, str], Any] = {}
        self._reconnect_locks: dict[str, asyncio.Lock] = {}
        self._generation: dict[str, int] = {}
        self._native_factories = native_factories or default_native_factories()

    @property
    def tools(self) -> list[BaseTool]:
        return [t for c in self.loaded.values() for t in c.tools]

    def connector_of(self, tool_name: str) -> str | None:
        for name, c in self.loaded.items():
            if any(t.name == tool_name for t in c.tools):
                return name
        if tool_name == "agenda_combinada":  # herramienta propia sobre todas las cuentas
            return "calendar"
        if tool_name == "asignaciones_pendientes":  # lectura propia de Monday por GraphQL
            return "monday"
        if tool_name == "files_save_generated":  # documentos generados → tars (7.10)
            return "carbonio"
        return None

    def write_tools(self) -> list[str]:
        return [name for name, level in self.levels.items() if level is Level.WRITE]

    def tool(self, name: str) -> BaseTool | None:
        return next((t for t in self.tools if t.name == name), None)

    def accounts_of(self, spec_name: str) -> list[LoadedConnector]:
        return [c for c in self.loaded.values() if c.spec.name == spec_name and c.account]

    async def start(self, specs: list[ConnectorSpec]) -> None:
        for spec in specs:
            targets = spec.accounts or [None]
            for account in targets:
                name = connection_name(spec, account)
                if not spec.enabled:
                    self.status[name] = ConnectorStatus(name, "disabled", "deshabilitado")
                    continue
                try:
                    await self._start_with_retry(spec, account, name)
                except (
                    MissingCredential,
                    SessionMissing,
                    ZoneViolation,
                    GoogleAuthError,
                    ValueError,
                ) as exc:
                    self.status[name] = ConnectorStatus(name, "error", str(exc))
                except TimeoutError:
                    msg = f"no respondió en {STARTUP_TIMEOUT_S} s"
                    self.status[name] = ConnectorStatus(name, "error", msg)
                except Exception as exc:  # noqa: BLE001 - un conector caído no detiene a los demás
                    log.exception("Fallo al arrancar el conector %s", name)
                    self.status[name] = ConnectorStatus(name, "error", _describe(exc))

    async def _start_with_retry(
        self, spec: ConnectorSpec, account: Account | None, name: str
    ) -> None:
        # Al arrancar, el DNS de Docker puede tardar unos segundos (p. ej. con la VPN):
        # un fallo de red se reintenta antes de dejar el conector caído toda la sesión.
        for attempt, delay in enumerate((*NETWORK_RETRY_DELAYS_S, None), 1):
            try:
                await asyncio.wait_for(self._start_one(spec, account), STARTUP_TIMEOUT_S)
                return
            except Exception as exc:
                if delay is None or not is_network_error(exc):
                    raise
                log.warning(
                    "%s: fallo de red al arrancar (intento %d), reintento en %s s: %s",
                    name,
                    attempt,
                    delay,
                    _describe(exc),
                )
                await asyncio.sleep(delay)

    async def _start_one(self, spec: ConnectorSpec, account: Account | None) -> None:
        check_zone(spec, self._model_zone)
        name = connection_name(spec, account)
        policy = Policy.load(spec.policy)
        if spec.transport == "native":
            factory = self._native_factories.get(spec.name)
            if factory is None:
                raise ValueError(f"No hay conector nativo llamado '{spec.name}'.")
            native = await factory(self._settings)
            self._stack.push_async_callback(native.aclose)
            self.natives[name] = native
            all_tools = list(native.tools)
        else:
            home = sealed_home_for(spec, self._settings)
            if home is not None:
                if not home.exists():
                    raise SessionMissing(
                        f"Sin sesión de {spec.name}. Ejecuta: uv run asistente login {spec.name}"
                    )
                home.open()
                self._stack.push_async_callback(home.aclose)
                home.watch()
            conn = await _connection(spec, account, self._settings, home.home if home else None)
            all_tools = await self._open_session(name, conn)
            self._connections[name] = conn
            for tool in all_tools:
                self._make_resilient(name, tool)

        # La política se aplica sobre el nombre base, igual para todas las cuentas.
        infos = [
            ToolInfo(t.name, policy.level_for(t.name), policy.is_classified(t.name))
            for t in all_tools
        ]
        allowed = [
            t
            for t in all_tools
            if policy.allowed(t.name, self._exposed)
            and (policy.level_for(t.name) is not Level.WRITE or self._may_write(spec, account))
        ]
        unclassified = policy.unclassified(t.name for t in all_tools)
        prefix = tool_prefix(spec, account)
        for tool in allowed:
            self.levels[prefix + tool.name] = policy.level_for(tool.name)
            tool.name = prefix + tool.name
            if account:
                tool.description = f"[Cuenta: {account.label}] {tool.description}"
        if unclassified:
            log.warning("%s: herramientas sin clasificar (bloqueadas): %s", name, unclassified)

        self.loaded[name] = LoadedConnector(spec, account, policy, allowed)
        detail = f"{len(allowed)} de {len(all_tools)} herramientas expuestas"
        native = self.natives.get(name)
        if getattr(native, "client", None) is not None:
            detail = f"{native.client.email}: {detail}"
        if getattr(native, "status_note", None):
            detail = f"{detail}; {native.status_note}"
        writes_off = spec.name == "calendar" and not self._settings.calendar_write_enabled
        if account and account.write and not writes_off and not self._may_write(spec, account):
            detail += (
                f"; escritura pendiente: inicia sesión de nuevo "
                f"(asistente login calendar --account {account.id})"
            )
        if account:
            email = (
                google_auth_for(spec, account, self._settings).email()
                if isinstance(spec.auth, GoogleOAuth)
                else None
            )
            detail = f"{account.label}{f' ({email})' if email else ''}: {detail}"
        self.status[name] = ConnectorStatus(name, "ok", detail, infos)

    def _may_write(self, spec: ConnectorSpec, account: Account | None) -> bool:
        """Con varias cuentas, solo escriben las marcadas `write` (CU-11: la asistente). En
        Calendar, además, hace falta CALENDAR_WRITE_ENABLED."""
        if spec.name == "calendar" and not self._settings.calendar_write_enabled:
            return False
        if account is None:
            return True
        if not account.write:
            return False
        if isinstance(spec.auth, GoogleOAuth) and account.write_scopes:
            # Sin el permiso de escritura en el token, la herramienta no se expone (y el
            # estado pide volver a iniciar sesión).
            needed = set(full_scopes(account.write_scopes))
            return needed <= google_auth_for(spec, account, self._settings).granted()
        return True

    async def _open_session(self, name: str, conn: dict) -> list[BaseTool]:
        client = MultiServerMCPClient({name: conn})
        async with AsyncExitStack() as local:
            session = await local.enter_async_context(client.session(name))
            tools = await load_mcp_tools(session, server_name=name)
            # Éxito: la sesión pasa a vivir con la aplicación. Una sesión que murió puede
            # fallar al cerrarse; eso no debe impedir cerrar las demás.
            self._stack.push_async_exit(_quiet_exit(local.pop_all()))
        return tools

    def _make_resilient(self, name: str, tool: BaseTool) -> None:
        """Si la sesión MCP se cerró, se reabre una vez y se repite la llamada."""
        coroutine = getattr(tool, "coroutine", None)
        if coroutine is None:
            return
        key = (name, tool.name)  # nombre base, antes del prefijo de cuenta
        self._calls[key] = coroutine

        @functools.wraps(coroutine)
        async def call(*args: Any, **kwargs: Any) -> Any:
            generation = self._generation.get(name, 0)
            try:
                return await self._calls[key](*args, **kwargs)
            except Exception as exc:
                if not is_session_closed(exc):
                    raise
                await self._reconnect(name, generation)
            return await self._calls[key](*args, **kwargs)

        tool.coroutine = call

    async def _reconnect(self, name: str, generation: int) -> None:
        lock = self._reconnect_locks.setdefault(name, asyncio.Lock())
        async with lock:
            if self._generation.get(name, 0) != generation:
                return  # otra llamada ya la reabrió mientras esperábamos
            log.warning("%s: la sesión MCP se cerró; se reabre", name)
            try:
                fresh = await asyncio.wait_for(
                    self._open_session(name, self._connections[name]), STARTUP_TIMEOUT_S
                )
            except Exception as exc:
                status = self.status.get(name)
                infos = status.tools if status else []
                self.status[name] = ConnectorStatus(
                    name, "error", f"sesión caída: {_describe(exc)}", infos
                )
                raise
            for tool in fresh:
                if (name, tool.name) in self._calls and tool.coroutine is not None:
                    self._calls[(name, tool.name)] = tool.coroutine
            self._generation[name] = generation + 1
            status = self.status.get(name)
            if status and status.state != "ok":
                self.status[name] = ConnectorStatus(name, "ok", "sesión reabierta", status.tools)

    async def aclose(self) -> None:
        await self._stack.aclose()


def _quiet_exit(stack: AsyncExitStack):
    async def exit_(*exc_info: Any) -> bool:
        try:
            await stack.aclose()
        except BaseException as exc:  # noqa: BLE001
            log.debug("Cierre de una sesión MCP con error: %s", _describe(exc))
        return False

    return exit_


SESSION_CLOSED_NAMES = {"ClosedResourceError", "BrokenResourceError", "EndOfStream"}


def is_session_closed(exc: BaseException) -> bool:
    """La sesión MCP murió (proceso stdio terminado, conexión rota): se puede reabrir."""
    seen: set[int] = set()
    stack: list[BaseException | None] = [exc]
    while stack:
        e = stack.pop()
        if e is None or id(e) in seen:
            continue
        seen.add(id(e))
        if type(e).__name__ in SESSION_CLOSED_NAMES:
            return True
        if "connection closed" in str(e).lower() and type(e).__name__ == "McpError":
            return True
        if isinstance(e, BaseExceptionGroup):
            stack.extend(e.exceptions)
        stack.extend([e.__cause__, e.__context__])
    return False


NETWORK_RETRY_DELAYS_S = (2, 5, 10)
NETWORK_ERROR_NAMES = {
    "TransportError",
    "NameResolutionError",
    "MaxRetryError",
    "APIConnectionError",
    "APITimeoutError",
    "OpenAIConnectionError",
    "ConnectError",
    "ConnectTimeout",
}


def is_network_error(exc: BaseException) -> bool:
    """Fallo de red o DNS en cualquier punto de la cadena de causas (o del grupo de anyio)."""
    seen: set[int] = set()
    stack = [exc]
    while stack:
        e = stack.pop()
        if e is None or id(e) in seen:
            continue
        seen.add(id(e))
        if isinstance(e, ConnectionError | socket.gaierror | httpx.TransportError):
            return True
        if type(e).__name__ in NETWORK_ERROR_NAMES:
            return True  # google.auth, urllib3, openai (con su httpx propio), sin importarlos
        if isinstance(e, BaseExceptionGroup):
            stack.extend(e.exceptions)
        stack.extend([e.__cause__, e.__context__])
    return False


def _describe(exc: BaseException) -> str:
    # Los errores de anyio llegan agrupados; se muestra el primero, que es el útil.
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return f"{type(exc).__name__}: {exc}"[:300]
