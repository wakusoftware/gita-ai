"""Reserva caliente de sandboxes (spec 7.8).

- Al arrancar borra los sandboxes huérfanos de una ejecución anterior y llena la reserva.
- Cada sesión (conversación o tarea) recibe su propio sandbox; al tomarlo se crea el reemplazo.
- Nunca se reutiliza entre sesiones: al liberar, el contenedor se destruye con sus archivos.
- Mantenimiento periódico: libera sesiones inactivas, recicla la reserva vieja o con imagen
  desactualizada y repone lo que falte.
"""

import asyncio
import base64
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from asistente.sandbox.docker_api import DockerAPI, DockerError

log = logging.getLogger(__name__)

RUNNER = "/opt/sandbox/run_cell.py"
PING_TIMEOUT_S = 150
CONVERT_TIMEOUT_S = 180
CONVERT_FORMATS = {"pdf", "png"}
NAME_RE = re.compile(r"^[\w][\w.\- ]{0,99}$")

DEFAULTS: dict[str, Any] = {
    "image": "gita-ai/sandbox:dev",
    "warm": 1,
    "recycle_idle_hours": 6,
    "assigned_idle_minutes": 30,
    "max_assigned": 4,
    "limits": {"cpus": 2, "memory_mb": 4096, "tmp_mb": 512, "pids": 256},
    "run": {"timeout_s": 600, "max_output_chars": 20000, "max_input_mb": 20, "max_output_mb": 40},
}


def load_config(config_dir: Path) -> dict[str, Any]:
    path = config_dir / "sandbox.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    data = data or {}
    out = {**DEFAULTS, **{k: v for k, v in data.items() if k not in ("limits", "run")}}
    out["limits"] = {**DEFAULTS["limits"], **(data.get("limits") or {})}
    out["run"] = {**DEFAULTS["run"], **(data.get("run") or {})}
    return out


class SandboxError(RuntimeError):
    pass


@dataclass
class Box:
    cid: str
    image_id: str | None
    created: float = field(default_factory=time.monotonic)
    last_used: float = field(default_factory=time.monotonic)
    session: str | None = None
    cells: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class SandboxPool:
    def __init__(self, docker: DockerAPI, config: dict[str, Any], clock=time.monotonic):
        self.docker = docker
        self.cfg = config
        self._clock = clock
        self._warm: list[Box] = []
        self._assigned: dict[str, Box] = {}
        self._creating = 0
        self._fill_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._image_id: str | None = None
        self.last_recycle: float | None = None
        self.error: str | None = None

    # --- ciclo de vida -----------------------------------------------------------------

    async def start(self, maintain_every_s: float = 30) -> None:
        for cid in await self.docker.sandboxes():
            await self.docker.remove(cid)  # huérfanos de una ejecución anterior
        self._image_id = await self.docker.image_id(self.cfg["image"])
        if self._image_id is None:
            self.error = (
                f"No existe la imagen {self.cfg['image']}: construir con docker compose build"
            )
        self._task = asyncio.create_task(self._loop(maintain_every_s))

    async def aclose(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        for box in [*self._warm, *self._assigned.values()]:
            await self._destroy(box)
        self._warm.clear()
        self._assigned.clear()

    async def _loop(self, every: float) -> None:
        while True:
            try:
                await self.maintain()
            except Exception as exc:  # noqa: BLE001 - el ciclo no debe morir
                self.error = str(exc)
                log.exception("Mantenimiento del sandbox")
            await asyncio.sleep(every)

    async def maintain(self) -> None:
        now = self._clock()
        idle = self.cfg["assigned_idle_minutes"] * 60
        for session, box in list(self._assigned.items()):
            if now - box.last_used > idle and not box.lock.locked():
                log.info("Sandbox de %s liberado por inactividad", session)
                await self.release(session)
        image_id = await self.docker.image_id(self.cfg["image"])
        if image_id != self._image_id:
            self._image_id = image_id
            self.error = None if image_id else self.error
        recycle = self.cfg["recycle_idle_hours"] * 3600
        for box in list(self._warm):
            stale = now - box.created > recycle or box.image_id != self._image_id
            if stale or not await self.docker.running(box.cid):
                self._warm.remove(box)
                await self._destroy(box)
                self.last_recycle = now
        await self.fill()

    async def fill(self) -> None:
        if self._image_id is None:
            return
        async with self._fill_lock:
            missing = self.cfg["warm"] - len(self._warm) - self._creating
            if missing <= 0:
                return
            self._creating += missing
        try:
            results = await asyncio.gather(
                *(self._create() for _ in range(missing)), return_exceptions=True
            )
        finally:
            self._creating -= missing
        for res in results:
            if isinstance(res, Box):
                self._warm.append(res)
                self.error = None
            else:
                self.error = f"No se pudo preparar un sandbox: {res}"
                log.warning(self.error)

    async def _create(self) -> Box:
        image_id = self._image_id
        cid = await self.docker.create(self.cfg["image"], self.cfg["limits"], {})
        try:
            await self.docker.start(cid)
            code = await self.docker.exec(cid, ["python", RUNNER, "--ping"], PING_TIMEOUT_S)
            if code != 0:
                raise SandboxError(f"el kernel no respondió (código {code})")
        except BaseException:
            await self.docker.remove(cid)
            raise
        return Box(cid, image_id, created=self._clock(), last_used=self._clock())

    async def _destroy(self, box: Box) -> None:
        try:
            await self.docker.remove(box.cid)
        except DockerError as exc:
            log.warning("No se pudo borrar el sandbox %s: %s", box.cid[:12], exc)

    # --- sesiones ----------------------------------------------------------------------

    async def acquire(self, session: str) -> Box:
        box = self._assigned.get(session)
        if box is not None:
            return box
        if len(self._assigned) >= self.cfg["max_assigned"]:
            raise SandboxError("Hay demasiados sandboxes en uso; espera a que termine alguno.")
        if self._image_id is None:
            raise SandboxError(self.error or "Imagen del sandbox no disponible.")
        box = self._warm.pop(0) if self._warm else await self._create()
        box.session = session
        box.last_used = self._clock()
        self._assigned[session] = box
        asyncio.create_task(self.fill())  # reemplazo en segundo plano
        return box

    async def release(self, session: str) -> bool:
        box = self._assigned.pop(session, None)
        if box is None:
            return False
        await self._destroy(box)
        return True

    def status(self) -> dict[str, Any]:
        now = self._clock()
        return {
            "imagen": self.cfg["image"],
            "listos": len(self._warm),
            "preparando": self._creating,
            "en_uso": len(self._assigned),
            "reserva_objetivo": self.cfg["warm"],
            "ultimo_reciclaje_hace_min": round((now - self.last_recycle) / 60)
            if self.last_recycle
            else None,
            "error": self.error,
        }

    # --- conversión de documentos (LibreOffice sin interfaz, 7.10) -----------------------

    async def convert(self, name: str, data: bytes, formats: list[str]) -> dict[str, bytes]:
        """Convierte un .docx a PDF o PNG (primera página) en un sandbox desechable."""
        if not NAME_RE.match(name):
            raise SandboxError(f"Nombre de archivo no permitido: {name!r}")
        if set(formats) - CONVERT_FORMATS:
            raise SandboxError("Formato de conversión no permitido.")
        session = f"conversion-{uuid.uuid4().hex[:12]}"
        box = await self.acquire(session)
        try:
            await self.docker.put_files(box.cid, "/work", {f"entrada/{name}": data})
            for fmt in formats:
                code = await self.docker.exec(
                    box.cid,
                    [
                        "soffice",
                        "--headless",
                        "--norestore",
                        "-env:UserInstallation=file:///tmp/libreoffice",
                        "--convert-to",
                        fmt,
                        "--outdir",
                        "/work/conversion",
                        f"/work/entrada/{name}",
                    ],
                    CONVERT_TIMEOUT_S,
                )
                if code != 0:
                    raise SandboxError(f"LibreOffice no pudo convertir a {fmt} (código {code}).")
            limit = self.cfg["run"]["max_output_mb"] * 1024 * 1024
            return await self.docker.get_dir(box.cid, "/work/conversion", limit)
        finally:
            await self.release(session)

    # --- ejecución ---------------------------------------------------------------------

    async def run(
        self, session: str, code: str, files: dict[str, bytes] | None = None
    ) -> dict[str, Any]:
        run_cfg = self.cfg["run"]
        files = files or {}
        for name in files:
            if not NAME_RE.match(name):
                raise SandboxError(f"Nombre de archivo no permitido: {name!r}")
        if sum(len(d) for d in files.values()) > run_cfg["max_input_mb"] * 1024 * 1024:
            raise SandboxError("Los datos de entrada superan el límite de tamaño.")
        box = await self.acquire(session)
        async with box.lock:
            box.cells += 1
            n = box.cells
            cell = f".celdas/celda-{n}.py"
            out = f"/work/.salida/celda-{n}"
            started = time.monotonic()
            await self.docker.put_files(box.cid, "/work", {**files, cell: code.encode("utf-8")})
            timeout = float(run_cfg["timeout_s"])
            exit_code = await self.docker.exec(
                box.cid,
                [
                    "python",
                    RUNNER,
                    f"/work/{cell}",
                    out,
                    str(timeout),
                    str(run_cfg["max_output_chars"]),
                ],
                timeout + 45,
            )
            box.last_used = self._clock()
            if exit_code != 0:
                await self.release(session)
                return {
                    "ok": False,
                    "error": {
                        "tipo": "SandboxReiniciado",
                        "mensaje": "El sandbox dejó de responder (tiempo o memoria agotados) y se "
                        "descartó; las variables anteriores se perdieron.",
                    },
                    "imagenes": [],
                    "archivos": [],
                }
            raw = await self.docker.get_dir(box.cid, out, run_cfg["max_output_mb"] * 1024 * 1024)
        result = json.loads(raw.pop("result.json", b"{}") or b"{}")
        result["imagenes"] = [
            {"nombre": n, "datos": base64.b64encode(raw[n]).decode()}
            for n in result.get("imagenes", [])
            if n in raw
        ]
        result["archivos"] = [
            {"nombre": n, "datos": base64.b64encode(raw[f"archivos/{n}"]).decode()}
            for n in result.get("archivos", [])
            if f"archivos/{n}" in raw
        ]
        result["celda"] = n
        result["duracion_ms"] = round((time.monotonic() - started) * 1000)
        return result
