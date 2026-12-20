"""Sincronización de reuniones (H5): Plaud → índice de reuniones + búsqueda documental.

Por cada grabación nueva o modificada de los últimos N días:
1. lee el resumen de Plaud (o la transcripción si aún no hay resumen);
2. extrae participantes, compromisos y pendientes de sus secciones (sin modelo);
3. la empareja con el evento de la agenda combinada que coincide en horario;
4. la guarda en `reuniones` y la indexa como fuente "plaud" en la búsqueda documental.
Las grabaciones sin contenido todavía (procesándose) se reintentan en la siguiente vuelta.
"""

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from asistente.knowledge.index import Document, KnowledgeIndex
from asistente.meetings.link import event_summary, match_event, parse_time
from asistente.meetings.plaud import PlaudReader, parse_summary
from asistente.meetings.store import Meeting, MeetingStore

log = logging.getLogger(__name__)

FUENTE = "plaud"
SYNC_VERSION = 2  # súbela si cambia cómo se arma la minuta: fuerza la reindexación


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat(timespec="seconds") if dt else None


def meeting_document(m: Meeting) -> Document:
    """Texto indexable de la minuta: cabecera con evento y asistentes + resumen de Plaud."""
    head = [f"Reunión grabada en Plaud: {m.titulo}", f"Fecha: {m.inicio}"]
    if m.evento:
        head.append(f"Evento de la agenda: {m.evento['titulo']}")
        if m.evento.get("asistentes"):
            head.append("Invitados: " + ", ".join(m.evento["asistentes"]))
    if m.participantes:
        names = ", ".join(m.participantes)
        head.append(f"Participantes detectados por Plaud (puede faltar gente): {names}")
    return Document(
        fuente=FUENTE,
        doc_id=m.plaud_id,
        titulo=m.titulo,
        texto="\n".join(head) + "\n\n" + m.resumen,
        version=m.version,
        fecha=(m.inicio or "")[:10] or None,
        ref=m.plaud_id,
    )


@dataclass
class SyncResult:
    nuevos: int = 0
    borrados: int = 0
    en_proceso: int = 0


class MeetingSync:
    def __init__(
        self,
        reader: PlaudReader,
        store: MeetingStore,
        index: KnowledgeIndex | None = None,
        agenda=None,  # herramienta agenda_combinada (opcional)
        days: int = 90,
    ):
        self.reader = reader
        self.store = store
        self.index = index
        self.agenda = agenda
        self.days = days

    async def run(self, progress=None) -> SyncResult:
        result = SyncResult()
        since = datetime.now(UTC) - timedelta(days=self.days)
        known = await self.store.versions()
        seen: set[str] = set()
        pending: list[dict] = []
        async for rec in self.reader.recordings(int(since.timestamp() * 1000)):
            fid = rec["file_id"]
            seen.add(fid)
            if known.get(fid) != self._version(rec):
                pending.append(rec)
        for i, rec in enumerate(pending, 1):
            if progress:
                progress(f"{i}/{len(pending)}")
            try:
                meeting = await self.load(rec)
            except Exception as exc:  # noqa: BLE001 - una grabación mala no detiene el resto
                log.warning("No se pudo leer la grabación %s: %s", rec.get("file_id"), exc)
                continue
            if meeting is None:
                result.en_proceso += 1
                continue
            await self.store.save(meeting)
            if self.index is not None:
                await self.index.upsert(meeting_document(meeting))
            result.nuevos += 1
        # Lo que salió de la ventana o se borró en Plaud deja de estar en el índice.
        for fid in set(known) - seen:
            await self.store.remove(fid)
            if self.index is not None:
                await self.index.remove(FUENTE, fid)
            result.borrados += 1
        return result

    @staticmethod
    def _version(rec: dict) -> str:
        return f"{rec.get('version_ms') or rec.get('updated_at_ms')}:{SYNC_VERSION}"

    async def load(self, rec: dict) -> Meeting | None:
        detail = await self.reader.recording(rec["file_id"])
        kind, text = await self.reader.content(detail)
        if not text:
            return None  # Plaud todavía procesa la grabación
        meta = {**rec, **(detail.get("metadata") or {})}
        start = parse_time(meta.get("start_at_ms") or meta.get("created_at_ms"))
        duration = (meta.get("duration_ms") or 0) / 60000 or None
        end = start + timedelta(minutes=duration) if start and duration else None
        parsed = parse_summary(text) if kind == "SUMMARY" else {}
        resumen = text if kind == "SUMMARY" else f"(Sin resumen de Plaud; transcripción)\n{text}"
        return Meeting(
            plaud_id=rec["file_id"],
            titulo=str(meta.get("name") or "(sin título)"),
            inicio=_iso(start),
            fin=_iso(end),
            duracion_min=round(duration, 1) if duration else None,
            resumen=resumen,
            participantes=parsed.get("participantes", []),
            compromisos=parsed.get("compromisos", []),
            pendientes=parsed.get("pendientes", []),
            evento=await self._event_for(start, end),
            version=self._version(rec),
        )

    async def _event_for(self, start: datetime | None, end: datetime | None) -> dict | None:
        if self.agenda is None or start is None:
            return None
        events = await self.events(start - timedelta(hours=2), (end or start) + timedelta(hours=2))
        event = match_event(start, end, events)
        return event_summary(event) if event else None

    async def events(self, desde: datetime, hasta: datetime) -> list[dict]:
        if self.agenda is None:
            return []
        try:
            raw = await self.agenda.ainvoke({"start_time": _iso(desde), "end_time": _iso(hasta)})
            return json.loads(raw).get("eventos") or []
        except Exception as exc:  # noqa: BLE001 - sin agenda, la minuta queda sin evento
            log.warning("No se pudo consultar la agenda: %s", exc)
            return []
