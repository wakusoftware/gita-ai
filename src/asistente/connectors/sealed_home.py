"""Sesión de un servidor MCP que guarda sus tokens en su propia carpeta (p. ej. `~/.plaud`).

El servidor de Plaud escribe sus tokens OAuth en `$HOME/.plaud/*.json`. Para no dejarlos en
claro en la carpeta personal del dueño (11.1):

- `asistente login plaud` corre el inicio de sesión con un `HOME` temporal y sella todos los
  archivos de esa carpeta en un solo archivo cifrado (`secrets/plaud.json`, clave Fernet
  `GOOGLE_TOKEN_KEY` del Llavero).
- Al arrancar el conector se abre la sesión en un `HOME` temporal privado (0700), se le pasa
  al subproceso y, cada vez que el servidor renueva sus tokens, se vuelve a sellar. Al cerrar,
  la carpeta temporal se borra.
"""

import asyncio
import contextlib
import logging
import os
import shutil
import tempfile
from pathlib import Path

from asistente.connectors import sealed

log = logging.getLogger(__name__)

MAX_FILE_BYTES = 1_000_000


class SealedHome:
    def __init__(self, bundle: Path, subdir: str, key: str | None):
        self.bundle = bundle  # p. ej. secrets/plaud.json
        self.subdir = subdir  # p. ej. ".plaud"
        self._key = key
        self.home: Path | None = None
        self._snapshot: dict[str, str] = {}
        self._task: asyncio.Task | None = None

    # --- Contenido ----------------------------------------------------------------------

    def exists(self) -> bool:
        return self.bundle.exists()

    def _read_dir(self, home: Path) -> dict[str, str]:
        folder = home / self.subdir
        files: dict[str, str] = {}
        if not folder.is_dir():
            return files
        for path in sorted(folder.iterdir()):
            if path.is_file() and path.stat().st_size <= MAX_FILE_BYTES:
                files[path.name] = path.read_text(encoding="utf-8")
        return files

    def seal_from(self, home: Path) -> int:
        """Sella los archivos de `home/<subdir>`. Devuelve cuántos guardó."""
        files = self._read_dir(home)
        if files:
            sealed.write_json(self.bundle, {"files": files}, self._key)
            self._snapshot = files
        return len(files)

    def _write_dir(self, home: Path, files: dict[str, str]) -> None:
        folder = home / self.subdir
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        for name, text in files.items():
            if "/" in name or name.startswith("."):
                continue  # el paquete solo contiene archivos sueltos
            fd = os.open(folder / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)

    # --- Uso en ejecución ---------------------------------------------------------------

    def open(self) -> Path:
        """Crea el HOME temporal con la sesión descifrada y lo devuelve."""
        if not self.exists():
            raise FileNotFoundError(self.bundle)
        files = sealed.read_json(self.bundle, self._key).get("files", {})
        self.home = Path(tempfile.mkdtemp(prefix="home-"))
        os.chmod(self.home, 0o700)
        self._write_dir(self.home, files)
        self._snapshot = dict(files)
        return self.home

    def sync(self) -> bool:
        """Vuelve a sellar si el servidor cambió sus archivos (renovación de tokens)."""
        if self.home is None:
            return False
        files = self._read_dir(self.home)
        if not files or files == self._snapshot:
            return False
        self.seal_from(self.home)
        log.info("Sesión de %s renovada y sellada de nuevo.", self.subdir)
        return True

    def watch(self, every_s: float = 30.0) -> None:
        async def loop() -> None:
            while True:
                await asyncio.sleep(every_s)
                try:
                    self.sync()
                except Exception:  # noqa: BLE001 - no detener al asistente por esto
                    log.exception("No se pudo sellar la sesión de %s", self.subdir)

        self._task = asyncio.create_task(loop())

    async def aclose(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        with contextlib.suppress(Exception):
            self.sync()
        if self.home is not None:
            shutil.rmtree(self.home, ignore_errors=True)
            self.home = None
