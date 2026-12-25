"""Registro de conectores: `config/connectors.yaml` convertido a modelos tipados."""

from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from asistente.settings import Zone


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EnvTokenAuth(_Strict):
    """Token leído de una variable de entorno y entregado al servidor como otra variable."""

    type: Literal["env_token"]
    var: str
    pass_as: str | None = None  # nombre de la variable que espera el servidor


class GoogleOAuth(_Strict):
    type: Literal["google_oauth"]
    scopes: list[str]


class ServerManagedOAuth(_Strict):
    """El servidor hace su propio OAuth y guarda tokens en `$HOME/<home_subdir>`.

    Esa carpeta se guarda sellada en `secrets/<bundle>` y se abre en un HOME temporal.
    """

    type: Literal["server_managed_oauth"]
    bundle: str | None = None  # p. ej. plaud.json
    home_subdir: str | None = None  # p. ej. .plaud


class CarbonioAuth(_Strict):
    """Usuario y contraseña de Carbonio desde la configuración (6.6)."""

    type: Literal["carbonio_password"]


class NoAuth(_Strict):
    """Sin credenciales (servidores simulados en pruebas)."""

    type: Literal["none"]


Auth = Annotated[
    EnvTokenAuth | GoogleOAuth | ServerManagedOAuth | CarbonioAuth | NoAuth,
    Field(discriminator="type"),
]


class Account(_Strict):
    id: str
    label: str
    calendars: list[str] = ["primary"]
    # Escritura (CU-11): solo las cuentas marcadas exponen las herramientas `write` de la
    # política, y piden además los permisos de `write_scopes` al iniciar sesión.
    write: bool = False
    write_scopes: list[str] = []


class ConnectorSpec(_Strict):
    """Un servidor MCP. Con `accounts`, una conexión por cuenta; en stdio, `{account}` en
    los argumentos se reemplaza por el id de la cuenta."""

    name: str
    enabled: bool = True
    zone: Zone
    transport: Literal["stdio", "http", "native"]  # native: conector propio, sin MCP
    command: str | None = None
    args: list[str] = []
    env: dict[str, str] = {}  # variables sin secretos para el subproceso
    url: str | None = None
    auth: Auth
    policy: Path
    accounts: list[Account] = []


class ZoneViolation(Exception):
    """Un conector interno no puede usarse con un modelo externo."""


def load_registry(config_dir: Path) -> list[ConnectorSpec]:
    path = config_dir / "connectors.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    specs = []
    for name, body in (raw.get("connectors") or {}).items():
        spec = ConnectorSpec(name=name, **body)
        spec.policy = config_dir / spec.policy
        specs.append(spec)
    return specs


def check_zone(spec: ConnectorSpec, model_zone: Zone) -> None:
    """Regla de zonas (4.2.4): datos internos nunca viajan a un modelo externo."""
    if spec.zone is Zone.INTERNAL and model_zone is not Zone.INTERNAL:
        raise ZoneViolation(
            f"El conector '{spec.name}' es de zona interna y el modelo es externo: no se carga."
        )
