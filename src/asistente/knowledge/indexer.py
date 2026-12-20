"""Indexador en segundo plano (H4c): recorre cada fuente cada N minutos e indexa solo lo
nuevo o modificado; borra del índice lo que desapareció de la fuente."""

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import yaml

from asistente.knowledge.index import KnowledgeIndex
from asistente.knowledge.sources import (
    MondayReader,
    local_document,
    local_files,
    local_version,
    monday_document,
    recent_mail,
    tars_document,
    tars_files,
    tars_version,
)

log = logging.getLogger(__name__)
FILE = "knowledge.yaml"
FIRST_DELAY_S = 5  # deja arrancar la app antes del primer recorrido


@dataclass
class SourceConfig:
    enabled: bool = True
    every_min: float = 30
    dir: str | None = None
    days: int = 90


DEFAULTS = {
    "conocimiento": {"dir": "conocimiento", "every_min": 5},
    "correo": {"days": 90, "every_min": 30},
    "tars": {"every_min": 30},
    "monday": {"every_min": 30},
    "plaud": {"days": 90, "every_min": 15},
}


def load_config(config_dir: Path) -> dict[str, SourceConfig]:
    """config/knowledge.yaml; sin archivo, las cuatro fuentes con valores por defecto."""
    path = config_dir / FILE
    data = yaml.safe_load(path.read_text("utf-8")) if path.exists() else None
    raw = (data or {}).get("sources") if data else DEFAULTS
    return {name: SourceConfig(**(cfg or {})) for name, cfg in (raw or {}).items()}


@dataclass
class SourceState:
    estado: str = "en espera"  # en espera | indexando | ok | error | no disponible
    ultimo: str | None = None
    duracion_s: float | None = None
    nuevos: int = 0
    borrados: int = 0
    progreso: str | None = None
    error: str | None = None


@dataclass
class KnowledgeIndexer:
    index: KnowledgeIndex
    config: dict[str, SourceConfig]
    data_dir: Path
    carbonio: object | None = None  # CarbonioConnector
    monday: MondayReader | None = None
    boards: list = field(default_factory=list)
    meetings: object | None = None  # MeetingSync (H5)
    state: dict[str, SourceState] = field(default_factory=dict)
    _task: asyncio.Task | None = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _wake: asyncio.Event = field(default_factory=asyncio.Event)

    def __post_init__(self):
        for name, cfg in self.config.items():
            st = SourceState()
            if not cfg.enabled:
                st.estado = "desactivada"
            elif not self._available(name):
                st.estado = "no disponible"
            self.state[name] = st

    def _available(self, name: str) -> bool:
        if name in ("correo", "tars"):
            # Si el correo está caído, el recorrido falla y el panel lo muestra; se reintenta.
            return self.carbonio is not None
        if name == "monday":
            return self.monday is not None
        if name == "plaud":
            return self.meetings is not None
        return True

    # --- ciclo ------------------------------------------------------------------

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        if self.monday:
            await self.monday.aclose()

    def trigger(self) -> None:
        """Reindexa ya (botón o API): fuerza el recorrido de todas las fuentes."""
        for st in self.state.values():
            st.ultimo = None
        self._wake.set()

    async def _loop(self) -> None:
        await asyncio.sleep(FIRST_DELAY_S)
        last: dict[str, float] = {}
        while True:
            now = time.monotonic()
            for name, cfg in self.config.items():
                if not cfg.enabled or not self._available(name):
                    continue
                due = self.state[name].ultimo is None or now - last.get(name, 0) >= (
                    cfg.every_min * 60
                )
                if due:
                    await self.run(name)
                    last[name] = time.monotonic()
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=60)

    async def run(self, name: str) -> SourceState:
        st = self.state.setdefault(name, SourceState())
        async with self._lock:
            st.estado, st.error, st.nuevos, st.borrados = "indexando", None, 0, 0
            t0 = time.monotonic()
            try:
                await getattr(self, f"_index_{name}")(st)
                st.estado = "ok"
            except Exception as exc:  # noqa: BLE001 - se informa en el panel
                log.exception("Falló la indexación de %s", name)
                st.estado, st.error = "error", str(exc)[:300]
            st.progreso = None
            st.duracion_s = round(time.monotonic() - t0, 1)
            st.ultimo = datetime.now(UTC).isoformat(timespec="seconds")
        return st

    async def _sync(self, st: SourceState, fuente: str, current: dict[str, str], load) -> None:
        """Indexa lo que cambió (versión distinta) y borra lo que ya no está."""
        known = await self.index.versions(fuente)
        changed = [d for d, v in current.items() if known.get(d) != v]
        for i, doc_id in enumerate(changed, 1):
            st.progreso = f"{i}/{len(changed)}"
            try:
                doc = await load(doc_id)
            except Exception as exc:  # noqa: BLE001 - un documento malo no detiene el resto
                log.warning("No se pudo leer %s/%s: %s", fuente, doc_id, exc)
                continue
            await self.index.upsert(doc)
            st.nuevos += 1
        for doc_id in set(known) - set(current):
            await self.index.remove(fuente, doc_id)
            st.borrados += 1

    # --- fuentes ------------------------------------------------------------------

    async def _index_conocimiento(self, st: SourceState) -> None:
        cfg = self.config["conocimiento"]
        root = Path(cfg.dir or "conocimiento")
        if not root.is_absolute():
            root = self.data_dir / root
        files = local_files(root)
        current = {rel: local_version(p) for rel, p in files.items()}
        await self._sync(st, "conocimiento", current, lambda rel: local_document(root, rel))

    async def _index_correo(self, st: SourceState) -> None:
        mail = self.carbonio.mail
        known = await self.index.versions("correo")
        seen: set[str] = set()
        async for item in recent_mail(mail, self.config["correo"].days, set(known)):
            if isinstance(item, str):
                seen.add(item)
                continue
            st.progreso = f"{st.nuevos + 1} nuevos"
            await self.index.upsert(item)
            seen.add(item.doc_id)
            st.nuevos += 1
        # Lo que ya no está en la ventana de N días (o se borró) sale del índice.
        for doc_id in set(known) - seen:
            await self.index.remove("correo", doc_id)
            st.borrados += 1

    async def _index_tars(self, st: SourceState) -> None:
        files = self.carbonio.files
        nodes = {n["id"]: n async for n in tars_files(files)}
        current = {nid: tars_version(n) for nid, n in nodes.items()}
        await self._sync(st, "tars", current, lambda nid: tars_document(files, nodes[nid]))

    async def _index_monday(self, st: SourceState) -> None:
        docs = {}
        for board in self.boards:
            name, items = await self.monday.items(board.id)
            for item in items:
                doc = monday_document(board, name or board.name, item)
                docs[doc.doc_id] = doc
        current = {d: doc.version for d, doc in docs.items()}

        async def load(doc_id):
            return docs[doc_id]

        await self._sync(st, "monday", current, load)

    async def _index_plaud(self, st: SourceState) -> None:
        self.meetings.days = self.config["plaud"].days

        def progress(text: str) -> None:
            st.progreso = text

        result = await self.meetings.run(progress)
        st.nuevos, st.borrados = result.nuevos, result.borrados
        if result.en_proceso:
            st.progreso = None
            log.info("Plaud: %d grabaciones aún en proceso", result.en_proceso)

    async def status(self) -> dict:
        stats = await self.index.stats()
        return {
            name: {**vars(st), **stats.get(name, {"documentos": 0, "fragmentos": 0})}
            for name, st in self.state.items()
        }
