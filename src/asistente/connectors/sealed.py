"""Archivos de credenciales cifrados en disco (11.1): clientes y tokens OAuth de Google.

Con `GOOGLE_TOKEN_KEY` (clave Fernet que vive en el Llavero) se leen y escriben cifrados.
Un archivo antiguo en claro se sigue leyendo y queda cifrado en la siguiente escritura.
"""

import json
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

MAGIC = b"gAAAA"  # prefijo de todo token Fernet


class SealedFileError(Exception):
    pass


def _fernet(key: str | None) -> Fernet | None:
    return Fernet(key.encode()) if key else None


def read_json(path: Path, key: str | None) -> dict:
    raw = path.read_bytes()
    if raw.startswith(MAGIC):
        f = _fernet(key)
        if f is None:
            raise SealedFileError(f"{path.name} está cifrado y falta GOOGLE_TOKEN_KEY.")
        try:
            raw = f.decrypt(raw)
        except InvalidToken as exc:
            raise SealedFileError(f"No se pudo descifrar {path.name}: clave incorrecta.") from exc
    return json.loads(raw)


def write_json(path: Path, data: dict, key: str | None) -> None:
    payload = json.dumps(data).encode()
    f = _fernet(key)
    if f is not None:
        payload = f.encrypt(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    # El modo de os.open solo aplica al crear: un archivo que ya existía (p. ej. el cliente
    # descargado de Google, 0644, cifrado en el lugar) conservaría sus permisos.
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(payload)


def is_sealed(path: Path) -> bool:
    return path.exists() and path.read_bytes().startswith(MAGIC)


def new_key() -> str:
    return Fernet.generate_key().decode()
