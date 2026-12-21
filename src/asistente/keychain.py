"""Secretos en el Llavero de macOS (11.1, D17). Solo se usa en la Mac, nunca en el contenedor.

Cada secreto es un elemento genérico del servicio `gita-ai` con la cuenta = nombre de la
variable (`OPENAI_API_KEY`, …). Se lee y escribe con `keyring`, que usa el framework de
seguridad de macOS: los valores no pasan por la línea de comandos.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

SERVICE = "gita-ai"
SECRET_VARS = (
    "LLM_API_KEY",
    "OPENAI_API_KEY",
    "MONDAY_API_TOKEN",
    "CARBONIO_USER_NAME",
    "CARBONIO_PASSWORD",
    "GOOGLE_TOKEN_KEY",
    "PRIVACY_LLM_API_KEY",
    "POSTGRES_PASSWORD",
    "SANDBOX_API_KEY",
    "WHISPER_API_KEY",
    "ELEVEN_API_KEY",
)
# Claves que genera el propio asistente (no vienen de ningún proveedor).
GENERATED = (
    "GOOGLE_TOKEN_KEY",
    "PRIVACY_LLM_API_KEY",
    "POSTGRES_PASSWORD",
    "SANDBOX_API_KEY",
    "WHISPER_API_KEY",
)


def _new_value(var: str) -> str:
    if var == "GOOGLE_TOKEN_KEY":
        from asistente.connectors.sealed import new_key

        return new_key()
    import secrets

    return secrets.token_urlsafe(32)


def ensure_generated() -> list[str]:
    """Crea en el Llavero las claves internas que falten. Devuelve las creadas."""
    created = []
    for var in GENERATED:
        if not get(var):
            put(var, _new_value(var))
            created.append(var)
    return created


def available() -> bool:
    if sys.platform != "darwin" or os.environ.get("ASISTENTE_KEYCHAIN") == "0":
        return False
    try:
        import keyring  # noqa: F401
    except ImportError:
        return False
    return True


def get(var: str) -> str | None:
    import keyring

    return keyring.get_password(SERVICE, var)


def put(var: str, value: str) -> None:
    import keyring

    keyring.set_password(SERVICE, var, value)


def read_all() -> dict[str, str]:
    """Secretos presentes en el Llavero (sin los vacíos)."""
    if not available():
        return {}
    out = {}
    for var in SECRET_VARS:
        value = get(var)
        if value:
            out[var] = value
    return out


# --- migración desde .env ---------------------------------------------------------

_LINE = re.compile(r"^(?P<name>[A-Z_]+)=(?P<value>.*)$")


def _value(raw: str) -> str:
    value = raw.split(" #", 1)[0].strip() if not raw.lstrip().startswith("#") else ""
    return value.strip().strip('"').strip("'")


def import_from_env(env_path: Path) -> tuple[list[str], list[str]]:
    """Copia al Llavero los secretos de .env, verifica cada uno y lo borra de .env.

    Devuelve (importados, ya_vacíos). Si una verificación falla, no se toca .env.
    """
    lines = env_path.read_text(encoding="utf-8").splitlines()
    found: dict[str, str] = {}
    for line in lines:
        m = _LINE.match(line)
        if m and m["name"] in SECRET_VARS and _value(m["value"]):
            found[m["name"]] = _value(m["value"])

    for var in GENERATED:
        if not get(var) and var not in found:
            found[var] = _new_value(var)

    for var, value in found.items():
        put(var, value)
        if get(var) != value:
            raise RuntimeError(f"No se pudo verificar {var} en el Llavero; .env no se modificó.")

    out = []
    for line in lines:
        m = _LINE.match(line)
        if m and m["name"] in found:
            # Línea comentada entera: un "VAR=  # …" lo leería Docker Compose como valor.
            out.append(f"# {m['name']}: en el Llavero de macOS (servicio {SERVICE})")
        else:
            out.append(line)
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
    empty = [v for v in SECRET_VARS if v not in found and not get(v)]
    return sorted(found), empty


# --- lanzador ------------------------------------------------------------------------


def compose(args: list[str], cwd: Path | None = None) -> int:
    """Ejecuta `docker compose <args>` con los secretos del Llavero en su entorno.

    `compose.yaml` los declara como Docker secrets con origen `environment`: llegan al
    contenedor como archivos en /run/secrets y no como variables de entorno.
    """
    env = dict(os.environ)
    secrets = read_all()
    for var in SECRET_VARS:
        env[var] = secrets.get(var, "")
    return subprocess.call(["docker", "compose", *args], env=env, cwd=cwd)
