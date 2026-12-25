from pathlib import Path

import pytest

from asistente.connectors.auth import MissingCredential, server_env
from asistente.connectors.policy import Level, Policy
from asistente.connectors.registry import ZoneViolation, check_zone, load_registry
from asistente.settings import Settings, Zone

ROOT = Path(__file__).resolve().parents[2]


def test_unlisted_tool_is_blocked():
    p = Policy(read=frozenset({"a"}), write=frozenset({"b"}))
    assert p.level_for("a") is Level.READ
    assert p.level_for("b") is Level.WRITE
    assert p.level_for("nueva") is Level.BLOCKED
    assert p.unclassified(["a", "b", "nueva"]) == ["nueva"]


def test_blocked_wins_over_other_lists():
    p = Policy(read=frozenset({"x"}), blocked=frozenset({"x"}))
    assert p.level_for("x") is Level.BLOCKED


def test_read_and_write_overlap_rejected():
    with pytest.raises(ValueError):
        Policy(read=frozenset({"x"}), write=frozenset({"x"}))


def test_allowed_respects_exposed_levels():
    p = Policy(read=frozenset({"r"}), write=frozenset({"w"}))
    only_read = frozenset({Level.READ})
    assert p.allowed("r", only_read)
    assert not p.allowed("w", only_read)
    assert p.allowed("w", frozenset({Level.READ, Level.WRITE}))


@pytest.mark.parametrize("name", ["monday", "calendar", "plaud"])
def test_shipped_policies_load(name):
    policy = Policy.load(ROOT / "config" / "policies" / f"{name}.yaml")
    assert policy.read


def test_monday_policy_blocks_raw_graphql_and_deletes():
    p = Policy.load(ROOT / "config" / "policies" / "monday.yaml")
    for tool in ["all_monday_api", "all_api_write", "delete_update", "fetch_file_content"]:
        assert p.level_for(tool) is Level.BLOCKED


def test_calendar_policy_only_creates_and_keeps_the_rest_blocked():
    """CU-11 (2026-12-25): crear eventos es `write` (con aprobación); editar, responder y
    borrar siguen bloqueados."""
    p = Policy.load(ROOT / "config" / "policies" / "calendar.yaml")
    assert p.write == {"create_event"}
    for tool in ("delete_event", "update_event", "respond_to_event"):
        assert p.level_for(tool) is Level.BLOCKED


def test_only_the_assistant_account_may_write_in_the_shipped_registry():
    specs = {s.name: s for s in load_registry(ROOT / "config")}
    accounts = {a.id: a for a in specs["calendar"].accounts}
    assert accounts["asistente"].write and accounts["asistente"].write_scopes == ["calendar.events"]
    assert not accounts["personal"].write


def test_shipped_registry_loads():
    specs = {s.name: s for s in load_registry(ROOT / "config")}
    assert specs["monday"].enabled
    monday = Policy.load(specs["monday"].policy)
    assert monday.write == {
        "create_item",
        "change_item_column_values",
        "create_update",
        "delete_item",
    }
    for batch in ("create_items", "update_items", "create_updates", "move_item_to_group"):
        assert monday.level_for(batch) is Level.BLOCKED
    assert [a.id for a in specs["calendar"].accounts] == ["personal", "asistente"]


def test_zone_rule(config_dir):
    spec = load_registry(config_dir)[0]
    check_zone(spec, Zone.EXTERNAL)
    internal = spec.model_copy(update={"zone": Zone.INTERNAL})
    check_zone(internal, Zone.INTERNAL)
    with pytest.raises(ZoneViolation):
        check_zone(internal, Zone.EXTERNAL)


def test_env_token_passed_under_server_name(config_dir):
    spec = load_registry(config_dir)[0]
    env = server_env(spec, Settings(_env_file=None, monday_api_token="tok"))
    assert env == {"MONDAY_TOKEN": "tok"}


def test_missing_token_reported(config_dir, monkeypatch):
    monkeypatch.delenv("MONDAY_API_TOKEN", raising=False)
    spec = load_registry(config_dir)[0]
    with pytest.raises(MissingCredential, match="MONDAY_API_TOKEN"):
        server_env(spec, Settings(_env_file=None))


def test_only_asignaciones_is_writable():
    from asistente.connectors.monday_boards import load_boards, writable_board_ids

    boards = load_boards(ROOT / "config")
    assert writable_board_ids(boards) == {18422522869}
    names = {b.name for b in boards}
    assert {"Proyectos GITA", "Proyectos GSI", "Estrategia de mitigación", "Sala SOC"} <= names
