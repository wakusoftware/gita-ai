"""Conectores contra el servidor Monday falso (sin cuentas reales)."""

from asistente.connectors.loader import ConnectorManager
from asistente.connectors.policy import Level
from asistente.connectors.registry import load_registry
from asistente.settings import Zone
from tests.conftest import fake_monday_spec, write_registry

READ = frozenset({Level.READ})


async def start(settings, exposed=READ):
    manager = ConnectorManager(settings, Zone.EXTERNAL, exposed)
    await manager.start(load_registry(settings.config_dir))
    return manager


async def test_only_read_tools_reach_the_agent(settings):
    manager = await start(settings)
    try:
        names = {t.name for t in manager.tools}
        assert names == {"get_board_info", "get_board_items_page", "search"}
        status = manager.status["monday"]
        assert status.state == "ok"
        assert status.unclassified == ["brand_new_tool"]
    finally:
        await manager.aclose()


async def test_write_tools_exposed_only_when_enabled(settings):
    manager = await start(settings, frozenset({Level.READ, Level.WRITE}))
    try:
        names = {t.name for t in manager.tools}
        assert "create_item" in names
        assert "all_monday_api" not in names
        assert "brand_new_tool" not in names
    finally:
        await manager.aclose()


async def test_tool_call_goes_through_persistent_session(settings):
    manager = await start(settings)
    try:
        tool = next(t for t in manager.tools if t.name == "get_board_items_page")
        result = await tool.ainvoke({"boardId": 1001})
        assert "Migración de base de datos" in str(result)
        assert manager.connector_of("get_board_items_page") == "monday"
    finally:
        await manager.aclose()


async def test_broken_connector_does_not_stop_others(settings):
    write_registry(
        settings.config_dir,
        {
            "monday": fake_monday_spec(),
            "roto": fake_monday_spec(command="/no/existe"),
            "apagado": fake_monday_spec(enabled=False),
            "interno": fake_monday_spec(zone="internal"),
        },
    )
    manager = await start(settings)
    try:
        assert manager.status["monday"].state == "ok"
        assert manager.status["roto"].state == "error"
        assert manager.status["apagado"].state == "disabled"
        assert manager.status["interno"].state == "error"
        assert "zona interna" in manager.status["interno"].detail
        assert manager.tools
    finally:
        await manager.aclose()


async def test_missing_token_marks_error(settings):
    settings = settings.model_copy(update={"monday_api_token": None})
    manager = await start(settings)
    try:
        assert manager.status["monday"].state == "error"
        assert "MONDAY_API_TOKEN" in manager.status["monday"].detail
    finally:
        await manager.aclose()


async def test_network_failure_at_startup_is_retried(settings, monkeypatch):
    """El DNS de Docker puede fallar unos segundos al arrancar: se reintenta, no queda caído."""
    import socket

    from asistente.connectors import loader

    monkeypatch.setattr(loader, "NETWORK_RETRY_DELAYS_S", (0, 0))
    manager = ConnectorManager(settings, Zone.EXTERNAL, READ)
    real = manager._start_one
    calls = []

    async def flaky(spec, account):
        calls.append(spec.name)
        if len(calls) == 1:
            try:
                raise socket.gaierror(-5, "No address associated with hostname")
            except socket.gaierror as exc:
                raise RuntimeError("TransportError") from exc
        return await real(spec, account)

    monkeypatch.setattr(manager, "_start_one", flaky)
    await manager.start(load_registry(settings.config_dir))
    try:
        assert len(calls) == 2 and manager.status["monday"].state == "ok"
    finally:
        await manager.aclose()


def test_only_network_errors_are_retried():
    import socket

    from asistente.connectors.loader import is_network_error

    assert is_network_error(socket.gaierror(-5, "x"))
    assert is_network_error(ExceptionGroup("g", [ConnectionRefusedError()]))
    assert not is_network_error(ValueError("credencial inválida"))


async def test_closed_session_is_reopened(settings):
    """Si el servidor MCP muere (p. ej. tras dormir la Mac), se reabre y se repite la llamada."""
    import anyio

    manager = await start(settings)
    try:
        tool = next(t for t in manager.tools if t.name == "get_board_items_page")

        async def dead(*args, **kwargs):
            raise anyio.ClosedResourceError

        manager._calls[("monday", "get_board_items_page")] = dead
        result = await tool.ainvoke({"boardId": 1001})
        assert "Migración de base de datos" in str(result)
        assert manager._calls[("monday", "get_board_items_page")] is not dead
        # Las demás herramientas del conector también quedan sobre la sesión nueva.
        info = next(t for t in manager.tools if t.name == "get_board_info")
        assert await info.ainvoke({"boardId": 1001})
    finally:
        await manager.aclose()


def test_session_closed_detection():
    import anyio

    from asistente.connectors.loader import is_session_closed

    assert is_session_closed(anyio.ClosedResourceError())
    assert is_session_closed(ExceptionGroup("g", [anyio.BrokenResourceError()]))
    assert not is_session_closed(ValueError("otra cosa"))
