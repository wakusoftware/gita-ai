"""Tareas de larga duración (7.7): definiciones (una vez o recurrentes) y sus ejecuciones.

Una tarea es la definición: qué hacer y cuándo. Cada ejecución corre en su propio hilo de
LangGraph, con el checkpointer de Postgres: así sobrevive a reinicios y se retoma desde el
último paso. Una tarea de una vez tiene una sola ejecución; una recurrente, una por vez.
"""

import asyncio
import contextlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from croniter import croniter

from asistente.db import Database

# Estados de una ejecución (los que ve el usuario).
EN_COLA = "en_cola"
EN_CURSO = "en_curso"
ESPERANDO = "esperando_aprobacion"
TERMINADA = "terminada"
FALLIDA = "fallida"
CANCELADA = "cancelada"
ACTIVOS = (EN_COLA, EN_CURSO, ESPERANDO)


@dataclass
class JobConfig:
    plazo_horas: float = 24  # máximo de una ejecución (spec: hasta 24 h)
    max_pasos: int = 300  # pasos del grafo (llamadas al modelo y a herramientas)
    presupuesto_tokens: int = 3_000_000
    concurrentes: int = 2
    revisar_cada_s: float = 20

    @classmethod
    def load(cls, config_dir: Path) -> "JobConfig":
        path = config_dir / "jobs.yaml"
        data = yaml.safe_load(path.read_text()) if path.exists() else {}
        return cls(**(data or {}))


def now() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat(timespec="seconds") if dt else None


def parse(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def next_run(cron: str, timezone: str, after: datetime) -> datetime:
    """Próxima hora del cron, interpretado en la zona del usuario."""
    local = after.astimezone(ZoneInfo(timezone))
    return croniter(cron, local).get_next(datetime).astimezone(UTC)


def valid_cron(cron: str) -> bool:
    return croniter.is_valid(cron) and len(cron.split()) == 5


class JobStore:
    def __init__(self, db: Database, timezone: str):
        self.db = db
        self.timezone = timezone
        self.changed = asyncio.Event()  # despierta al ejecutor cuando se crea una tarea
        # Versión de los datos: la interfaz espera un cambio (sondeo largo) en vez de
        # preguntar con un temporizador, que Chrome congela en pestañas de fondo.
        self.version = 0
        self._updated: asyncio.Condition | None = None

    def _bump(self) -> None:
        self.version += 1
        if self._updated is not None:
            cond = self._updated

            async def notify() -> None:
                async with cond:
                    cond.notify_all()

            asyncio.get_running_loop().create_task(notify())

    async def wait_change(self, since: int, timeout: float) -> int:
        """Espera hasta que la versión pase de `since` (o se agote el tiempo)."""
        if self._updated is None:
            self._updated = asyncio.Condition()
        if self.version != since:
            return self.version
        async with self._updated:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    self._updated.wait_for(lambda: self.version != since), timeout
                )
        return self.version

    async def setup(self) -> None:
        await self.db.execute(
            "CREATE TABLE IF NOT EXISTS tareas ("
            " id TEXT PRIMARY KEY, titulo TEXT NOT NULL, instruccion TEXT NOT NULL,"
            " hilo_origen TEXT, recurrencia TEXT, recurrencia_texto TEXT,"
            " plazo_horas REAL NOT NULL, activa INTEGER NOT NULL, proxima TEXT,"
            " creado TEXT NOT NULL)"
        )
        await self.db.execute(
            "CREATE TABLE IF NOT EXISTS tarea_ejecuciones ("
            " id TEXT PRIMARY KEY, tarea_id TEXT NOT NULL, hilo TEXT NOT NULL,"
            " estado TEXT NOT NULL, creado TEXT NOT NULL, inicio TEXT, fin TEXT,"
            " vence TEXT, pasos INTEGER NOT NULL DEFAULT 0, tokens INTEGER NOT NULL DEFAULT 0,"
            " resultado TEXT, error TEXT)"
        )
        # Columnas añadidas con la investigación profunda (H6b): tipo y límites propios.
        for column, ddl in (
            ("tipo", "TEXT NOT NULL DEFAULT 'tarea'"),
            ("limites", "TEXT"),
        ):
            try:
                await self.db.fetchall(f"SELECT {column} FROM tareas LIMIT 1")
            except Exception:  # noqa: BLE001 - la columna aún no existe
                await self.db.execute(f"ALTER TABLE tareas ADD COLUMN {column} {ddl}")

    # --- definiciones -----------------------------------------------------------------

    async def create(
        self,
        titulo: str,
        instruccion: str,
        hilo_origen: str | None,
        plazo_horas: float,
        recurrencia: str | None = None,
        recurrencia_texto: str | None = None,
        tipo: str = "tarea",
        limites: dict | None = None,
    ) -> dict:
        when = next_run(recurrencia, self.timezone, now()) if recurrencia else now()
        job = {
            "id": uuid.uuid4().hex,
            "titulo": titulo,
            "instruccion": instruccion,
            "hilo_origen": hilo_origen,
            "recurrencia": recurrencia,
            "recurrencia_texto": recurrencia_texto,
            "plazo_horas": plazo_horas,
            "activa": 1,
            "proxima": iso(when),
            "creado": iso(now()),
            "tipo": tipo,
            "limites": json.dumps(limites) if limites else None,
        }
        await self.db.execute(
            "INSERT INTO tareas (id, titulo, instruccion, hilo_origen, recurrencia,"
            " recurrencia_texto, plazo_horas, activa, proxima, creado, tipo, limites)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            tuple(job.values()),
        )
        self._bump()
        return job

    async def get(self, job_id: str) -> dict | None:
        rows = await self.db.fetchdicts("SELECT * FROM tareas WHERE id = ?", (job_id,))
        return rows[0] if rows else None

    async def due(self) -> list[dict]:
        return await self.db.fetchdicts(
            "SELECT * FROM tareas WHERE activa = 1 AND proxima IS NOT NULL AND proxima <= ?",
            (iso(now()),),
        )

    async def scheduled(self) -> list[dict]:
        return await self.db.fetchdicts(
            "SELECT * FROM tareas WHERE activa = 1 AND recurrencia IS NOT NULL ORDER BY proxima"
        )

    async def advance(self, job: dict) -> None:
        """Tras lanzar una ejecución: la recurrente pasa a su próxima hora; la de una vez,
        queda sin próxima."""
        if job["recurrencia"]:
            when = iso(next_run(job["recurrencia"], self.timezone, now()))
            await self.db.execute("UPDATE tareas SET proxima = ? WHERE id = ?", (when, job["id"]))
        else:
            await self.db.execute(
                "UPDATE tareas SET proxima = NULL, activa = 0 WHERE id = ?", (job["id"],)
            )

    async def deactivate(self, job_id: str) -> bool:
        job = await self.get(job_id)
        if not job or not job["activa"]:
            return False
        await self.db.execute(
            "UPDATE tareas SET activa = 0, proxima = NULL WHERE id = ?", (job_id,)
        )
        self._bump()
        return True

    # --- ejecuciones -------------------------------------------------------------------

    async def new_run(self, job: dict) -> dict:
        # La investigación profunda corre en la conversación donde se pidió (decisión del
        # dueño, 2026-12-20); las tareas, cada ejecución en su propia conversación.
        same = job.get("tipo") == "investigacion" and job.get("hilo_origen")
        run = {
            "id": uuid.uuid4().hex,
            "tarea_id": job["id"],
            "hilo": job["hilo_origen"] if same else str(uuid.uuid4()),
            "estado": EN_COLA,
            "creado": iso(now()),
        }
        await self.db.execute(
            "INSERT INTO tarea_ejecuciones (id, tarea_id, hilo, estado, creado)"
            " VALUES (?, ?, ?, ?, ?)",
            tuple(run.values()),
        )
        self._bump()
        return run

    async def run(self, run_id: str) -> dict | None:
        rows = await self.db.fetchdicts(
            f"{RUN_SELECT} WHERE e.id = ?",
            (run_id,),
        )
        return rows[0] if rows else None

    async def run_by_thread(self, hilo: str) -> dict | None:
        """La ejecución más reciente de la conversación (puede haber varias: investigaciones
        en la conversación original)."""
        rows = await self.db.fetchdicts(
            f"{RUN_SELECT} WHERE e.hilo = ? ORDER BY e.creado DESC", (hilo,)
        )
        return rows[0] if rows else None

    async def active_run_by_thread(self, hilo: str) -> dict | None:
        """La ejecución en marcha (o esperando aprobación) de la conversación, si la hay."""
        run = await self.run_by_thread(hilo)
        return run if run and run["estado"] in ACTIVOS else None

    async def runs(self, estados: tuple[str, ...] | None = None, limit: int = 50) -> list[dict]:
        if estados:
            marks = ", ".join("?" for _ in estados)
            return await self.db.fetchdicts(
                f"{RUN_SELECT} WHERE e.estado IN ({marks}) ORDER BY e.creado", estados
            )
        return await self.db.fetchdicts(f"{RUN_SELECT} ORDER BY e.creado DESC LIMIT ?", (limit,))

    async def update_run(self, run_id: str, **fields) -> None:
        if not fields:
            return
        unknown = set(fields) - RUN_COLUMNS
        if unknown:  # los nombres de columna van al SQL: solo los conocidos
            raise ValueError(f"Columnas no permitidas en update_run: {sorted(unknown)}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        await self.db.execute(
            f"UPDATE tarea_ejecuciones SET {sets} WHERE id = ?", (*fields.values(), run_id)
        )
        self._bump()

    async def start_run(self, run: dict) -> datetime:
        """Marca el inicio (solo la primera vez) y devuelve el vencimiento."""
        if run.get("vence"):
            return parse(run["vence"])
        started = now()
        vence = started + timedelta(hours=float(run["plazo_horas"]))
        await self.update_run(run["id"], estado=EN_CURSO, inicio=iso(started), vence=iso(vence))
        return vence


RUN_COLUMNS = frozenset(
    {"estado", "inicio", "fin", "vence", "pasos", "tokens", "resultado", "error"}
)

RUN_SELECT = (
    "SELECT e.*, t.titulo, t.instruccion, t.plazo_horas, t.recurrencia, t.hilo_origen,"
    " t.tipo, t.limites"
    " FROM tarea_ejecuciones e JOIN tareas t ON t.id = e.tarea_id"
)


def limits_of(run: dict) -> dict:
    """Límites propios de la tarea (investigación profunda), si los tiene."""
    raw = run.get("limites")
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        return {}
