"""Política de herramientas por conector: read, write o blocked. Lo no listado se bloquea."""

from collections.abc import Iterable
from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel, model_validator


class Level(StrEnum):
    READ = "read"
    WRITE = "write"
    BLOCKED = "blocked"


class Policy(BaseModel):
    read: frozenset[str] = frozenset()
    write: frozenset[str] = frozenset()
    blocked: frozenset[str] = frozenset()

    @model_validator(mode="after")
    def _no_overlap(self) -> "Policy":
        # Una herramienta en blocked y en otra lista se trata como bloqueada (más restrictivo).
        clash = self.read & self.write
        if clash:
            raise ValueError(f"Herramientas en read y write a la vez: {sorted(clash)}")
        return self

    @classmethod
    def load(cls, path: Path) -> "Policy":
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls(**{k: frozenset(v or []) for k, v in data.items()})

    def level_for(self, tool_name: str) -> Level:
        if tool_name in self.blocked:
            return Level.BLOCKED
        if tool_name in self.write:
            return Level.WRITE
        if tool_name in self.read:
            return Level.READ
        return Level.BLOCKED

    def is_classified(self, tool_name: str) -> bool:
        return tool_name in self.read | self.write | self.blocked

    def unclassified(self, tool_names: Iterable[str]) -> list[str]:
        return sorted(n for n in tool_names if not self.is_classified(n))

    def allowed(self, tool_name: str, exposed: frozenset[Level]) -> bool:
        level = self.level_for(tool_name)
        return level is not Level.BLOCKED and level in exposed
