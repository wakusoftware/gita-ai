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
    origen: str  # sandbox | documento
    hilo: str | None
    creado: str

    @property
    def inline(self) -> bool:
        return self.mime in INLINE

    def public(self) -> dict:
        return {**asdict(self), "inline": self.inline}


class FileStore:
    def __init__(self, root: Path, ttl_days: int = 30):
        self.root = root
        self.ttl_days = ttl_days

    def save(self, name: str, data: bytes, origen: str, hilo: str | None) -> GeneratedFile:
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
        )
        folder = self.root / meta.id
        folder.mkdir(parents=True, mode=0o700)
        (folder / "contenido").write_bytes(data)
        (folder / "meta.json").write_text(json.dumps(asdict(meta), ensure_ascii=False))
        return meta

    def get(self, file_id: str) -> tuple[GeneratedFile, Path] | None:
        if not ID_RE.match(file_id):
            return None
        folder = self.root / file_id
        try:
            meta = GeneratedFile(**json.loads((folder / "meta.json").read_text()))
        except (OSError, ValueError, TypeError):
            return None
        return meta, folder / "contenido"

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
