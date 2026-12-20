import os
import sys
from pathlib import Path

# Las pruebas no leen el Llavero real; las evaluaciones lo habilitan con real_env_settings().
os.environ["ASISTENTE_KEYCHAIN"] = "0"

import pytest
import yaml

from asistente.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
FAKE_MONDAY = ROOT / "tests" / "fakes" / "fake_monday.py"


def write_registry(config_dir: Path, connectors: dict) -> None:
    (config_dir / "policies").mkdir(parents=True, exist_ok=True)
    (config_dir / "connectors.yaml").write_text(yaml.safe_dump({"connectors": connectors}))


def fake_monday_spec(**overrides) -> dict:
    spec = {
        "enabled": True,
        "zone": "external",
        "transport": "stdio",
        "command": sys.executable,
        "args": [str(FAKE_MONDAY)],
        "auth": {"type": "env_token", "var": "MONDAY_API_TOKEN", "pass_as": "MONDAY_TOKEN"},
        "policy": "policies/monday.yaml",
    }
    return spec | overrides


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    """Configuración temporal con el servidor Monday falso y la política real de Monday."""
    cfg = tmp_path / "config"
    write_registry(cfg, {"monday": fake_monday_spec()})
    real_policy = ROOT / "config" / "policies" / "monday.yaml"
    (cfg / "policies" / "monday.yaml").write_text(real_policy.read_text())
    # Tablero 1001 del Monday simulado habilitado para escritura; el 2002, no.
    (cfg / "monday_boards.yaml").write_text(
        yaml.safe_dump(
            {
                "boards": [
                    {
                        "key": "asignaciones",
                        "id": 1001,
                        "name": "Proyecto Core Bancario",
                        "writable": True,
                        "purpose": "Tareas de prueba.",
                        "pending_rule": "Todo lo que no esté Completada.",
                        "columns": {
                            "status": "Estado (status): En curso | Bloqueado | Completada",
                            "priority": "Prioridad (status): Alta | Media | Baja",
                            "person": "Responsable (people)",
                            "date": "Entrega (date)",
                        },
                    },
                    {"key": "otro", "id": 2002, "name": "Otro", "writable": False},
                ]
            }
        )
    )
    return cfg


@pytest.fixture
def settings(tmp_path: Path, config_dir: Path) -> Settings:
    return Settings(
        _env_file=None,
        llm_provider="openai",
        llm_model="fake",
        llm_model_fast="fake-fast",
        llm_api_key="k",
        monday_api_token="tok",
        config_dir=config_dir,
        data_dir=tmp_path / "data",
        database_url=f"sqlite:///{tmp_path / 'data' / 'test.db'}",
        web_dist=tmp_path / "web",
        # Sin servidor de embeddings real: las pruebas de memoria usan uno simulado.
        embeddings_base_url="http://127.0.0.1:9",
        knowledge_indexing=False,
    )


def real_env_settings():
    """Configuración real (.env + Llavero) para las evaluaciones con el modelo real."""
    from asistente.settings import Settings

    previous = os.environ.pop("ASISTENTE_KEYCHAIN", None)
    try:
        return Settings()
    finally:
        if previous is not None:
            os.environ["ASISTENTE_KEYCHAIN"] = previous
