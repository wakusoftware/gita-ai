"""Tableros clave de Monday (`config/monday_boards.yaml`): conocimiento para el prompt y
lista de tableros donde se permite escribir."""

from pathlib import Path

import yaml
from pydantic import BaseModel

FILE = "monday_boards.yaml"


class Board(BaseModel):
    key: str
    id: int
    name: str
    url: str | None = None
    writable: bool = False
    purpose: str = ""
    pending_rule: str | None = None
    columns: dict[str, str] = {}
    on_create: str | None = None


def load_boards(config_dir: Path) -> list[Board]:
    path = config_dir / FILE
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [Board(**b) for b in data.get("boards") or []]


def writable_board_ids(boards: list[Board]) -> frozenset[int]:
    return frozenset(b.id for b in boards if b.writable)


def render_boards(boards: list[Board]) -> str:
    if not boards:
        return "(sin tableros configurados)"
    parts = []
    for b in boards:
        mode = "lectura y escritura con aprobación" if b.writable else "solo lectura"
        lines = [f"### {b.name} (boardId {b.id}, {mode})", b.purpose.strip()]
        if b.url:
            lines.append(f"Enlace: {b.url}")
        if b.pending_rule:
            lines.append(f"Qué es pendiente: {b.pending_rule.strip()}")
        if b.columns:
            lines.append("Columnas (id: significado):")
            lines += [f"- `{cid}`: {desc}" for cid, desc in b.columns.items()]
        if b.on_create:
            lines.append(f"Al crear: {b.on_create.strip()}")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)
