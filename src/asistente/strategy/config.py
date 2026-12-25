"""Umbrales del procesamiento estratégico (`config/strategy.yaml`)."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class StrategyConfig:
    horizonte_dias: int = 5
    historia_dias: int = 28
    max_sugerencias: int = 6
    personas: dict[str, Any] = field(default_factory=dict)
    radar: dict[str, Any] = field(default_factory=dict)
    tiempo: dict[str, Any] = field(default_factory=dict)
    agenda: dict[str, Any] = field(default_factory=dict)
    alineacion: dict[str, Any] = field(default_factory=dict)
    semana: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, config_dir: Path) -> "StrategyConfig":
        path = config_dir / "strategy.yaml"
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
        return cls(**{k: v for k, v in (raw or {}).items() if k in cls.__dataclass_fields__})

    def get(self, section: str, key: str, default):
        return (getattr(self, section) or {}).get(key, default)
