"""Archivos generados por el asistente (gráficos, tablas, documentos): `data/generados/`.

Cada archivo vive en `data/generados/<id>/` con su `meta.json`. Se sirven solo por
`GET /api/files/{id}` con la sesión, y se borran pasado el plazo (por defecto 30 días).
"""

import json
import mimetypes
import re
import shutil
import time
import uuid
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

ID_RE = re.compile(r"^[0-9a-f]{32}$")
SAFE_NAME = re.compile(r"[^\w.\- ]+")
# Tipos que se muestran en línea en la interfaz; el resto se descarga.
INLINE = {"image/png", "image/jpeg"}
MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".csv": "text/csv",
    ".txt": "text/plain",
    ".json": "application/json",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".pdf": "application/pdf",
}


@dataclass
class GeneratedFile:
    id: str
    nombre: str
    mime: str
    bytes: int
    origen: str  # sandbox | documento | vista_previa | pdf_visor
    hilo: str | None
    creado: str
    version: int = 1
    serie: str | None = None  # documentos: nombre base común a todas sus versiones
    turno: str | None = None  # turno del asistente que lo generó

    @property
    def inline(self) -> bool:
        return self.mime in INLINE

    def public(self) -> dict:
        data = asdict(self)
        data.pop("turno", None)
        return {**data, "inline": self.inline}


# Turno en curso (lo fija el registro de turnos): sirve para saber si un documento se generó
# en este mismo turno y evitar que el modelo lo regenere por su cuenta.
current_turn: ContextVar[str | None] = ContextVar("current_turn", default=None)


class FileStore:
    def __init__(self, root: Path, ttl_days: int = 30):
        self.root = root
        self.ttl_days = ttl_days

    def save(
        self,
        name: str,
        data: bytes,
        origen: str,
        hilo: str | None,
        version: int = 1,
        serie: str | None = None,
        estructura: dict | None = None,
    ) -> GeneratedFile:
        name = SAFE_NAME.sub("_", Path(name).name).strip(" .") or "archivo"
        suffix = Path(name).suffix.lower()
        mime = MIMES.get(suffix) or mimetypes.guess_type(name)[0] or "application/octet-stream"
        meta = GeneratedFile(
            id=uuid.uuid4().hex,
            nombre=name[:120],
            mime=mime,
            bytes=len(data),
            origen=origen,
            hilo=hilo,
            creado=datetime.now(UTC).isoformat(timespec="seconds"),
            version=version,
            serie=serie,
            turno=current_turn.get(),
        )
        folder = self.root / meta.id
        folder.mkdir(parents=True, mode=0o700)
        (folder / "contenido").write_bytes(data)
        (folder / "meta.json").write_text(json.dumps(asdict(meta), ensure_ascii=False))
        if estructura is not None:
            # Estructura del documento (valores reales), para modificarlo después (7.10).
            (folder / "estructura.json").write_text(json.dumps(estructura, ensure_ascii=False))
        return meta

    def remove_version(self, hilo: str | None, serie: str, version: int, turno: str) -> int:
        """Borra una versión de documento (archivo, PDF del visor y vista previa) generada en
        ese turno: el asistente la corrigió antes de terminar y la reemplaza."""
        removed = 0
        for meta, path in list(self._all()):
            same = (meta.hilo, meta.serie, meta.version, meta.turno) == (
                hilo,
                serie,
                version,
                turno,
            )
            if same:
                shutil.rmtree(path.parent, ignore_errors=True)
                removed += 1
        return removed

    def structure(self, file_id: str) -> dict | None:
        path = self.root / file_id / "estructura.json"
        if not ID_RE.match(file_id) or not path.exists():
            return None
        return json.loads(path.read_text())

    def latest_in_series(self, hilo: str | None, serie: str) -> GeneratedFile | None:
        best = None
        for meta, _ in self._all():
            same = meta.hilo == hilo and meta.serie == serie and meta.origen == "documento"
            if same and (best is None or meta.version > best.version):
                best = meta
        return best

    def _all(self):
        if not self.root.is_dir():
            return
        for folder in self.root.iterdir():
            found = self.get(folder.name)
            if found:
                yield found

    def get(self, file_id: str) -> tuple[GeneratedFile, Path] | None:
        if not ID_RE.match(file_id):
            return None
        folder = self.root / file_id
        try:
            meta = GeneratedFile(**json.loads((folder / "meta.json").read_text()))
        except (OSError, ValueError, TypeError):
            return None
        return meta, folder / "contenido"

    def find(self, hilo: str | None, nombre: str) -> tuple[GeneratedFile, Path] | None:
        """El archivo más reciente con ese nombre en la conversación."""
        best = None
        for found in self._all():
            match = found[0].nombre == nombre and found[0].hilo == hilo
            if match and (best is None or found[0].creado > best[0].creado):
                best = found
        return best

    def purge(self) -> int:
        """Borra lo que superó el plazo. Devuelve cuántos archivos borró."""
        if not self.root.is_dir():
            return 0
        limit = time.time() - self.ttl_days * 86400
        removed = 0
        for folder in self.root.iterdir():
            if folder.is_dir() and ID_RE.match(folder.name) and folder.stat().st_mtime < limit:
                shutil.rmtree(folder, ignore_errors=True)
                removed += 1
        return removed
