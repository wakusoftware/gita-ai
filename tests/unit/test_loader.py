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
        result = await tool.ainvoke({"board_id": "1001"})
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
