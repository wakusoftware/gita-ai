"""Alcance de las escrituras en Monday: solo en tableros marcados `writable`.

Se aplica dos veces: al mostrar la tarjeta de aprobación (para avisar y no permitir
aprobar) y justo antes de ejecutar (la barrera que cuenta, aunque se haya aprobado).
"""

import json
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from langchain_core.tools import BaseTool

# Argumentos que cambian estructura del tablero o salen del elemento: nunca se permiten.
FORBIDDEN_ARGS = {
    "create_item": ("parentItemId", "duplicateFromItemId"),
    "change_item_column_values": (),
    "create_update": ("parentId",),
    "delete_item": (),
}
LABEL_ARG = "createLabelsIfMissing"

ItemLookup = Callable[[int, int], Awaitable[bool]]


class WriteGuard:
    def __init__(self, writable_boards: frozenset[int], item_on_board: ItemLookup):
        self._boards = writable_boards
        self._item_on_board = item_on_board

    def guards(self, tool_name: str) -> bool:
        return tool_name in FORBIDDEN_ARGS

    async def check(self, tool_name: str, args: dict[str, Any]) -> str | None:
        """Devuelve el motivo del rechazo, o None si la escritura está dentro del alcance."""
        if not self.guards(tool_name):
            return None
        if not self._boards:
            return "No hay tableros habilitados para escritura."
        for arg in FORBIDDEN_ARGS[tool_name]:
            if args.get(arg) not in (None, "", 0):
                return f"No se permite el argumento '{arg}' en {tool_name}."
        if args.get(LABEL_ARG):
            return "No se permite crear etiquetas nuevas en el tablero (createLabelsIfMissing)."

        board = _as_int(args.get("boardId"))
        item = _as_int(args.get("itemId"))
        # Un boardId dado tiene que ser escribible en toda herramienta: `delete_item` y
        # `create_update` ni siquiera lo usan al ejecutar, así que no puede servir para
        # "demostrar" que un elemento de otro tablero está permitido.
        if (board is not None or tool_name in ("create_item", "change_item_column_values")) and (
            board not in self._boards
        ):
            return f"Solo se permite escribir en los tableros {sorted(self._boards)}."
        if item is not None:
            # La pertenencia se comprueba solo contra los tableros escribibles.
            for b in sorted(self._boards):
                if await self._item_on_board(b, item):
                    return None
            return f"El elemento {item} no pertenece a un tablero habilitado para escritura."
        if tool_name in ("create_update", "delete_item"):
            return "Falta itemId."
        return None


def _as_int(value: Any) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def item_lookup_via(read_tool: BaseTool) -> ItemLookup:
    """Comprueba con `get_board_items_page` si un elemento está en un tablero."""

    async def lookup(board_id: int, item_id: int) -> bool:
        result = await read_tool.ainvoke({"boardId": board_id, "itemIds": [item_id]})
        text = (
            "".join(b.get("text", "") for b in result if isinstance(b, dict))
            if isinstance(result, list)
            else str(result)
        )
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return False
        items = data.get("items") if isinstance(data, dict) else None
        return any(str(i.get("id")) == str(item_id) for i in items or [])

    return lookup


class Checker(Protocol):
    async def check(self, tool_name: str, args: dict[str, Any]) -> str | None: ...


class CompositeGuard:
    """Une las barreras de cada conector; la primera que rechaza, gana."""

    def __init__(self, checkers: list[Checker], warners: list[Any] | None = None):
        self._checkers = checkers
        self._warners = warners or []

    async def check(self, tool_name: str, args: dict[str, Any]) -> str | None:
        for checker in self._checkers:
            reason = await checker.check(tool_name, args)
            if reason:
                return reason
        return None

    def warnings(self, tool_name: str, args: dict[str, Any]) -> list[str]:
        return [w for warner in self._warners for w in warner.warnings(tool_name, args)]
