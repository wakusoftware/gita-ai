"""Servicio de procesamiento estratégico (H10): lee las fuentes una vez, arma los análisis
y los guarda unos minutos. Lo usan `/api/estrategia`, el briefing, el HUD y las
herramientas de chat de solo lectura. Nada de esto pasa por el modelo.
"""

import asyncio
import json
import logging
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from asistente.briefing.portfolio import BriefingConfig, Portfolio, _timeline, read_items
from asistente.connectors.asignaciones import DONE, _column, _date, _fold, _items, _values
from asistente.connectors.monday_boards import Board
from asistente.strategy.agenda import schedule_prompt, suggest
from asistente.strategy.alignment import Alignment
from asistente.strategy.config import StrategyConfig
from asistente.strategy.people import PeopleIndex, people_view, split_names
from asistente.strategy.signals import Inputs, events_of
from asistente.strategy.tiempo import time_view
from asistente.strategy.trends import radar
from asistente.strategy.weekly import weekly_review

log = logging.getLogger(__name__)

USERS_QUERY = "query { users(limit: 500) { id name email enabled } }"
CACHE_S = 600


class DismissStore:
    """Sugerencias de agenda descartadas («No aplica»): no se vuelven a proponer."""

    def __init__(self, db):
        self.db = db

    async def setup(self) -> None:
        await self.db.execute(
            "CREATE TABLE IF NOT EXISTS estrategia_descartadas ("
            " id TEXT PRIMARY KEY, fecha TEXT NOT NULL)"
        )

    async def ids(self) -> set[str]:
        rows = await self.db.fetchall("SELECT id FROM estrategia_descartadas")
        return {r[0] for r in rows}

    async def dismiss(self, sid: str) -> None:
        await self.db.execute("DELETE FROM estrategia_descartadas WHERE id = ?", (sid,))
        await self.db.execute(
            "INSERT INTO estrategia_descartadas (id, fecha) VALUES (?, ?)",
            (sid, date.today().isoformat()),
        )

    async def restore(self, sid: str) -> None:
        await self.db.execute("DELETE FROM estrategia_descartadas WHERE id = ?", (sid,))


def mitigation_rows(board: Board, items: list[dict]) -> list[dict]:
    col = {
        "estado": _column(board, "estado"),
        "fin": _column(board, "fecha de finalizacion"),
        "cronograma": _column(board, "cronograma"),
        "depende": _column(board, "depende de"),
        "dueno": _column(board, "propietario"),
        "responsable": _column(board, "responsable"),
    }
    out = []
    for item in items:
        v = _values(item)
        start, end = _timeline(v.get(col["cronograma"] or ""))
        fin = _date(v.get(col["fin"] or "")) or end
        out.append(
            {
                "id": str(item.get("id")),
                "nombre": item.get("name", ""),
                "enlace": item.get("url"),
                "estado": v.get(col["estado"] or "") or None,
                "hecho": _fold(v.get(col["estado"] or "")) in DONE
                or _fold(v.get(col["estado"] or "")).startswith("listo"),
                "inicio": start.isoformat() if start else None,
                "fin": fin.isoformat() if fin else None,
                "depende": v.get(col["depende"] or "") or None,
                "dueno": v.get(col["dueno"] or "") or v.get(col["responsable"] or "") or None,
            }
        )
    return out


def assignment_rows(board: Board, items: list[dict], today: date) -> list[dict]:
    status, owner, due = (
        _column(board, "estado"),
        _column(board, "responsable"),
        _column(board, "entrega"),
    )
    out = []
    for item in items:
        v = _values(item)
        state = v.get(status or "", "")
        if _fold(state) in DONE:
            continue
        when = _date(v.get(due or ""))
        out.append(
            {
                "nombre": item.get("name", ""),
                "enlace": item.get("url"),
                "personas": split_names(v.get(owner or "")),
                "vencida": _fold(state) == "vencida" or bool(when and when < today),
            }
        )
    return out


class StrategyService:
    def __init__(
        self,
        cfg: StrategyConfig,
        briefing_cfg: BriefingConfig,
        timezone: str,
        config_dir: Path,
        *,
        reader=None,
        boards: list[Board] | None = None,
        portfolio: Portfolio | None = None,
        agenda_tool=None,
        meetings=None,
        followup=None,
        snapshots=None,  # BriefingStore
        alignment: Alignment | None = None,
        dismissed: DismissStore | None = None,
        owner_names: list[str] | None = None,
    ):
        self.cfg = cfg
        self.briefing_cfg = briefing_cfg
        self.tz = ZoneInfo(timezone)
        self.config_dir = config_dir
        self.reader = reader
        self.boards = {b.key: b for b in boards or []}
        self.portfolio = portfolio
        self.agenda_tool = agenda_tool
        self.meetings = meetings
        self.followup = followup
        self.snapshots = snapshots
        self.alignment = alignment
        self.dismissed = dismissed
        self.owner_names = owner_names or []
        self._cache: tuple[float, dict] | None = None
        self._inputs: Inputs | None = None  # datos de la última vista (revisión semanal)
        self._lock = asyncio.Lock()

    # --- lectura ---------------------------------------------------------------------

    async def _events(self, start: datetime, end: datetime) -> list[dict]:
        if self.agenda_tool is None:
            return []
        payload = json.loads(
            await self.agenda_tool.ainvoke(
                {
                    "start_time": start.isoformat(),
                    "end_time": end.isoformat(),
                    "time_zone": str(self.tz),
                }
            )
        )
        return payload.get("eventos", [])

    async def gather(self, now: datetime | None = None) -> Inputs:
        now = now or datetime.now(self.tz)
        today = now.date()
        inputs = Inputs(hoy=today, ahora=now)
        start_past = datetime.combine(
            today - timedelta(days=self.cfg.historia_dias), time(0), self.tz
        )
        end_next = datetime.combine(
            today + timedelta(days=self.cfg.horizonte_dias + 4), time(0), self.tz
        )

        async def projects():
            if self.portfolio is None:
                return
            data = await self.portfolio.read(today)
            names = {b["key"]: b["nombre"] for b in data["tableros"]}
            inputs.proyectos = [
                {**r, "tablero": names.get(k, k)} for k, rows in data["rows"].items() for r in rows
            ]
            inputs.errores += data["errores"]

        async def mitigation():
            b = self.boards.get("estrategia_mitigacion")
            if self.reader is not None and b is not None:
                inputs.mitigacion = mitigation_rows(b, await read_items(self.reader, b.id))

        async def assignments():
            b = self.boards.get("asignaciones")
            if self.reader is not None and b is not None:
                inputs.asignaciones = assignment_rows(b, await _items(self.reader, b.id), today)

        async def users():
            if self.reader is not None:
                data = await self.reader._query(USERS_QUERY, {})
                inputs.usuarios = [u for u in data.get("users") or [] if u.get("enabled", True)]

        async def agenda():
            raw = await self._events(start_past, end_next)
            events = events_of(raw)
            inputs.pasado = [e for e in events if e.inicio < now]
            inputs.proximo = [e for e in events if e.inicio >= now]

        async def minutes():
            if self.meetings is not None:
                inputs.minutas = await self.meetings.between(
                    desde=start_past.astimezone().isoformat()
                )

        async def follow():
            if self.followup is not None:
                data = await self.followup.review(today=today)
                inputs.seguimiento = data if data.get("ok") else None

        async def photos():
            if self.snapshots is not None:
                inputs.fotos = await self.snapshots.snapshots()

        tasks = {
            "proyectos": projects(),
            "mitigación": mitigation(),
            "Asignaciones": assignments(),
            "usuarios de Monday": users(),
            "agenda": agenda(),
            "minutas": minutes(),
            "compromisos": follow(),
            "fotos de proyectos": photos(),
        }
        results = await asyncio.gather(*tasks.values(), return_exceptions=True)
        for name, r in zip(tasks, results, strict=True):
            if isinstance(r, BaseException):
                log.warning("Estrategia: no se pudo leer %s: %s", name, r)
                inputs.errores.append(f"No se pudo leer {name}.")
        return inputs

    # --- análisis --------------------------------------------------------------------

    async def view(self, fresh: bool = False, now: datetime | None = None) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        async with self._lock:
            if not fresh and now is None and self._cache and loop.time() - self._cache[0] < CACHE_S:
                return self._cache[1]
            inputs = await self.gather(now)
            self._inputs = inputs
            index = PeopleIndex.load(self.config_dir, inputs.usuarios, self.owner_names)
            people = people_view(inputs, index, self.cfg)
            drift = radar(inputs.proyectos, inputs.fotos, inputs.hoy, self.cfg)
            jornada = tuple(self.briefing_cfg.jornada)
            tiempo = time_view(inputs, index, self.cfg, jornada, self.tz)
            dismissed = await self.dismissed.ids() if self.dismissed else set()
            suggestions = suggest(
                inputs,
                index=index,
                people=people,
                radar=drift,
                tiempo=tiempo,
                cfg=self.cfg,
                jornada=jornada,
                tz=self.tz,
                dismissed=dismissed,
            )
            for s in suggestions:
                s["pedido"] = schedule_prompt(s, self.tz)
            align: dict = {"ok": False, "detalle": "Sin plan estratégico configurado."}
            if self.alignment is not None:
                try:
                    align = await self.alignment.view(inputs.proyectos)
                except Exception as exc:  # la alineación no tumba lo demás
                    log.warning("Estrategia: alineación no disponible: %s", exc)
                    align = {"ok": False, "detalle": "No se pudo calcular la alineación."}
            data = {
                "ok": True,
                "generado": inputs.ahora.isoformat(timespec="seconds"),
                "detalle": " ".join(dict.fromkeys(inputs.errores)),
                "agenda": suggestions[: self.cfg.max_sugerencias],
                "agenda_total": len(suggestions),
                "descartadas": len(dismissed),
                "radar": drift,
                "tiempo": tiempo,
                "personas": {
                    "carga": people["carga"][:12],
                    "enfriandose": people["enfriandose"][:10],
                },
                "alineacion": align,
                "historial_fotos": len(inputs.fotos),
            }
            if now is None:
                self._cache = (loop.time(), data)
            return data

    async def weekly(self, fresh: bool = False, now: datetime | None = None) -> dict[str, Any]:
        """Revisión semanal (H10 entrega 2): sobre la misma lectura que la vista."""
        data = await self.view(fresh=fresh or self._inputs is None, now=now)
        if self._inputs is None:
            return {"ok": False, "detalle": "Sin datos para la revisión."}
        review = weekly_review(self._inputs, data)
        if data.get("detalle"):
            review["detalle"] = " ".join(x for x in (review["detalle"], data["detalle"]) if x)
        return review

    async def dismiss(self, sid: str) -> None:
        if self.dismissed is not None:
            await self.dismissed.dismiss(sid)
        self._cache = None

    async def restore(self, sid: str) -> None:
        if self.dismissed is not None:
            await self.dismissed.restore(sid)
        self._cache = None

    async def fix_alignment(self, project: str, initiative: str | None) -> None:
        if self.alignment and self.alignment.overrides:
            await self.alignment.overrides.set(project, initiative)
        self._cache = None

    def brief(self, data: dict) -> dict:
        """Lo que entra al briefing: las 3 mejores sugerencias y lo que se desvía."""
        return {
            "ok": data.get("ok", False),
            "detalle": data.get("detalle", ""),
            "agenda": [
                {k: s.get(k) for k in ("id", "etiqueta", "titulo", "motivo", "hueco", "pedido")}
                for s in data.get("agenda", [])[:3]
            ],
            "agenda_total": data.get("agenda_total", 0),
            "radar": [
                {k: r.get(k) for k in ("nombre", "enlace", "tablero", "nivel", "senales")}
                for r in data.get("radar", [])[:5]
            ],
            "radar_total": len(data.get("radar", [])),
            "huecos_estrategicos": len((data.get("alineacion") or {}).get("huecos") or []),
            "criticos_sin_tiempo": len((data.get("tiempo") or {}).get("criticos_sin_tiempo") or []),
        }


# --- herramientas de chat (solo lectura) --------------------------------------------------


class _NoArgs(BaseModel):
    actualizar: bool = Field(default=False, description="true para recalcular sin la caché")


STRATEGY_TOOLS = ("agenda_sugerida", "radar_proyectos", "alineacion_estrategica", "balance_tiempo")


def build_strategy_tools(service: StrategyService) -> list[BaseTool]:
    def pack(data: dict, key: str, note: str) -> str:
        return json.dumps(
            {
                "ok": data.get("ok"),
                "detalle": data.get("detalle"),
                key: data.get(key),
                "nota": note,
            },
            ensure_ascii=False,
            default=str,
        )

    async def agenda(actualizar: bool = False) -> str:
        data = await service.view(fresh=actualizar)
        payload = {
            "sugerencias": [{k: v for k, v in s.items() if k != "pedido"} for s in data["agenda"]],
            "total": data["agenda_total"],
            "contactos_que_se_enfrian": data["personas"]["enfriandose"][:5],
        }
        return json.dumps(
            {
                "ok": True,
                "detalle": data.get("detalle"),
                **payload,
                "nota": (
                    "Sugerencias calculadas sin el modelo, cada una con su evidencia. No agendes "
                    "nada por tu cuenta: si el usuario elige una, usa create_event de la cuenta "
                    "asistente con su título, hueco, invitados y orden del día; pasa por "
                    "aprobación."
                ),
            },
            ensure_ascii=False,
            default=str,
        )

    async def drift(actualizar: bool = False) -> str:
        data = await service.view(fresh=actualizar)
        note = (
            "Proyectos que se están desviando: estancados, con fin proyectado después del plan "
            f"o con brecha creciente. Historial de fotos: {data['historial_fotos']} días."
        )
        return pack(data, "radar", note)

    async def align(actualizar: bool = False) -> str:
        data = await service.view(fresh=actualizar)
        return pack(
            data,
            "alineacion",
            "Cruce del portafolio con las iniciativas del plan estratégico de TI (PMTI) por "
            "parecido de embeddings; «posible» = por confirmar.",
        )

    async def balance(actualizar: bool = False) -> str:
        data = await service.view(fresh=actualizar)
        out = json.loads(pack(data, "tiempo", "Horas de reunión por grupo y proyecto."))
        out["carga_por_persona"] = data["personas"]["carga"][:8]
        return json.dumps(out, ensure_ascii=False, default=str)

    return [
        StructuredTool.from_function(
            coroutine=agenda,
            name="agenda_sugerida",
            description=(
                "Qué conviene agendar en los próximos días hábiles: seguimientos con dueños de "
                "proyectos en riesgo sin contacto reciente, revisiones de cierre, coordinación "
                "de dependencias atrasadas, acuerdos sin tarea, preparación, foco y recurrentes "
                "que conviene revisar. Cada sugerencia trae motivo, evidencia, hueco libre, "
                "invitados y orden del día. Solo lectura."
            ),
            args_schema=_NoArgs,
        ),
        StructuredTool.from_function(
            coroutine=drift,
            name="radar_proyectos",
            description=(
                "Radar de desvío del portafolio: proyectos estancados, con fin proyectado "
                "después del plan o con brecha creciente frente al avance esperado. Solo lectura."
            ),
            args_schema=_NoArgs,
        ),
        StructuredTool.from_function(
            coroutine=align,
            name="alineacion_estrategica",
            description=(
                "Alineación del portafolio (Proyectos GITA y GSI) con los ejes e iniciativas del "
                "PMTI: iniciativas vigentes sin proyecto, proyectos sin iniciativa y avance por "
                "eje. Solo lectura."
            ),
            args_schema=_NoArgs,
        ),
        StructuredTool.from_function(
            coroutine=balance,
            name="balance_tiempo",
            description=(
                "Dónde se va el tiempo del usuario: horas de reunión de la última semana por "
                "grupo y proyecto, proyectos críticos sin tiempo, carga de la próxima semana y "
                "carga por responsable. Solo lectura."
            ),
            args_schema=_NoArgs,
        ),
    ]
