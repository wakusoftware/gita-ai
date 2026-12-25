"""Credenciales de cada conector, resueltas al arrancar."""

import os

from pydantic import SecretStr

from asistente.connectors.registry import ConnectorSpec, EnvTokenAuth
from asistente.settings import Settings


class MissingCredential(Exception):
    pass


def _lookup(settings: Settings, var: str) -> str | None:
    # Primero la configuración (lee .env en local); luego el entorno (Docker, CI).
    value = getattr(settings, var.lower(), None)
    if isinstance(value, SecretStr):
        value = value.get_secret_value()
    return value or os.environ.get(var)


def server_env(spec: ConnectorSpec, settings: Settings) -> dict[str, str]:
    """Variables de entorno para el subproceso del servidor MCP (nunca en sus argumentos)."""
    auth = spec.auth
    if isinstance(auth, EnvTokenAuth):
        value = _lookup(settings, auth.var)
        if not value:
            raise MissingCredential(
                f"Falta {auth.var} (escríbela en .env y ejecuta `uv run asistente secrets import`)."
            )
        return {auth.pass_as or auth.var: value}
    # google_oauth (H2) y server_managed_oauth (H3) no pasan secretos por entorno.
    return {}
