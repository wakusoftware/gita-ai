"""Briefing diario (spec 9.1, CU-08).

Se arma **sin el modelo**: agenda combinada (D12), Asignaciones y proyectos de Monday (GraphQL
de solo lectura) y minutas de Plaud del índice local. Cada punto lleva su enlace. Solo el
párrafo «Lo más importante» lo redacta el modelo, y pasa por la seudonimización como todo lo
que va a OpenAI (11.2): el modelo ve fichas y el texto vuelve rehidratado.

Se genera a `BRIEFING_TIME` los días de `config/briefing.yaml` y bajo demanda. Se guarda uno
por día (con la foto de los proyectos) para comparar con el anterior.
"""

import asyncio
import contextlib
import json
import logging
import re
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from langchain_core.messages import HumanMessage, SystemMessage

from asistente.briefing.portfolio import (
    BriefingConfig,
    Portfolio,
    at_risk,
    changes,
    snapshot_of,
)
from asistente.briefing.store import BriefingStore
from asistente.connectors.asignaciones import _fold, _items, classify_assignments
from asistente.connectors.monday_boards import Board
from asistente.meetings.link import event_summary, event_window

log = logging.getLogger(__name__)

CHECK_EVERY_S = 60
MAX_LIST = 8
STOPWORDS = {
    "reunion", "seguimiento", "sesion", "con", "para", "del", "las", "los", "una", "sobre",
    "semanal", "mensual", "revision", "punto", "control", "equipo", "piso", "sistema",
    "chequeo", "avance", "avances", "agenda", "trabajo", "meeting", "via", "zoom", "gte",
    "the", "and", "for", "por", "que", "nuevo", "nueva", "general",
}  # fmt: skip

HIGHLIGHT = """Eres el asistente ejecutivo del usuario. Con el briefing de hoy (abajo, en JSON),
escribe «Lo más importante»: dos o tres frases cortas en español (máximo 60 palabras) que
prioricen lo urgente (vencido, en riesgo, lo que hay que preparar). No repitas todo, no
inventes nada, no uses listas ni encabezados. Conserva tal cual los nombres que vengan
como fichas (PERSONA_1…)."""


def _title_words(text: str) -> set[str]:
    text = re.sub(r"^\d{1,2}-\d{1,2}\s+", "", text or "")  # Plaud antepone la fecha
    words = re.findall(r"\w+", _fold(text))
    return {w for w in words if len(w) >= 3 and not w.isdigit() and w not in STOPWORDS}


def _people(names: list[str]) -> set[str]:
    return {_fold(n) for n in names if n}


class BriefingService:
    def __init__(
        self,
        store: BriefingStore,
        cfg: BriefingConfig,
        timezone: str,
        briefing_time: time,
        *,
        agenda_tool=None,
        meetings=None,
        followup=None,
        reader=None,
        boards: list[Board] | None = None,
        portfolio: Portfolio | None = None,
        strategy=None,
        model=None,
        privacy=None,
        enabled: bool = True,
    ):
        self.store = store
        self.cfg = cfg
        self.tz = ZoneInfo(timezone)
        self.time = briefing_time
        self.agenda_tool = agenda_tool
        self.meetings = meetings
        self.followup = followup
        self.reader = reader
        self.assignments = next((b for b in boards or [] if b.key == "asignaciones"), None)
        self.portfolio = portfolio
        self.strategy = strategy
        # Día de la revisión semanal (H10 entrega 2): `semana.dia` en config/strategy.yaml.
        self.weekly_day = int(strategy.cfg.get("semana", "dia", 4)) if strategy else 4
        self.model = model
        self.privacy = privacy
        self.enabled = enabled
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self.last_error: str | None = None

    # --- programación ----------------------------------------------------------------

    def start(self) -> None:
        if self.enabled and self._task is None:
            self._task = asyncio.create_task(self._loop(), name="briefing")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    def due(self, now: datetime, has_today: bool) -> bool:
        """Toca generar: día configurado, ya pasó la hora y aún no hay briefing de hoy.
        Si el asistente estaba apagado a esa hora, se genera al arrancar."""
        return not has_today and self.cfg.weekday_on(now.date()) and now.time() >= self.time

    async def _loop(self) -> None:
        while True:
            try:
                now = datetime.now(self.tz)
                if self.due(now, await self.store.get(now.date().isoformat()) is not None):
                    await self.generate()
            except Exception:  # noqa: BLE001 - un fallo no detiene el programador
                log.exception("Fallo al generar el briefing")
            await asyncio.sleep(CHECK_EVERY_S)

    # --- generar ---------------------------------------------------------------------

    async def generate(self, now: datetime | None = None) -> dict:
        async with self._lock:
            now = now or datetime.now(self.tz)
            today = now.date()
            agenda, assignments, prepare_src, recent, projects, follow = await asyncio.gather(
                self._agenda(today),
                self._assignments(today),
                self._meetings_since(today - timedelta(days=self.cfg.minutas_relacionadas_dias)),
                self._recent(now),
                self._projects(today),
                self._followup(today),
            )
            content: dict[str, Any] = {
                "fecha": today.isoformat(),
                "generado": now.isoformat(timespec="seconds"),
                "destacado": None,
                "dia": {"agenda": agenda, "asignaciones": assignments},
                "preparar": self._prepare(agenda.get("_raw", []), prepare_src),
                "proyectos": projects["resumen"],
                "reuniones": recent,
                "seguimiento": follow,
                # Después de los proyectos: la foto de hoy aún no está guardada; el radar usa
                # las anteriores y Monday (updated_at).
                "estrategia": await self._strategy(now),
            }
            if today.weekday() == self.weekly_day:  # viernes: revisión de la semana (H10)
                content["semana"] = await self._weekly(now)
            agenda.pop("_raw", None)
            content["destacado"] = await self._highlight(content)
            await self.store.save(today.isoformat(), content, projects["foto"])
            self.last_error = None
            log.info("Briefing del %s generado", today.isoformat())
            return content

    async def _agenda(self, today: date) -> dict:
        if self.agenda_tool is None:
            return {
                "ok": False,
                "detalle": "Sin calendarios conectados.",
                "eventos": [],
                "_raw": [],
            }
        start = datetime.combine(today, time(0), self.tz)
        try:
            payload = json.loads(
                await self.agenda_tool.ainvoke(
                    {
                        "start_time": start.isoformat(),
                        "end_time": (start + timedelta(days=1)).isoformat(),
                        "time_zone": str(self.tz),
                    }
                )
            )
        except Exception as exc:  # un calendario caído no tumba el briefing
            log.warning("Briefing: no se pudo leer la agenda: %s", exc)
            return {"ok": False, "detalle": "No se pudo leer la agenda.", "eventos": [], "_raw": []}
        raw = payload.get("eventos", [])
        events, windows = [], []
        for e in raw:
            s = event_summary(e)
            window = event_window(e)
            events.append(
                {
                    "titulo": s["titulo"],
                    "inicio": s["inicio"],
                    "fin": s["fin"],
                    "dia_completo": window is None,
                    "lugar": e.get("location") or "",
                    "enlace": s["enlace"],
                    "asistentes": len(s["asistentes"]),
                    "solapa": False,
                }
            )
            windows.append(window)
        for i, wi in enumerate(windows):
            for j, wj in enumerate(windows):
                if i != j and wi and wj and wi[0] < wj[1] and wj[0] < wi[1]:
                    events[i]["solapa"] = True
        problems = payload.get("cuentas_con_problemas") or {}
        return {
            "ok": True,
            "eventos": events,
            "huecos": self._gaps(today, [w for w in windows if w]),
            "detalle": f"Sin respuesta de: {', '.join(problems)}." if problems else "",
            "_raw": raw,
        }

    def _gaps(self, today: date, windows: list[tuple[datetime, datetime]]) -> list[dict]:
        """Huecos de 30 min o más dentro de la jornada."""
        a, b = (time.fromisoformat(x) for x in self.cfg.jornada)
        cursor = datetime.combine(today, a, self.tz)
        end_day = datetime.combine(today, b, self.tz)
        gaps = []
        for s, e in sorted(windows):
            s, e = s.astimezone(self.tz), e.astimezone(self.tz)
            if s > cursor and (min(s, end_day) - cursor) >= timedelta(minutes=30):
                gaps.append((cursor, min(s, end_day)))
            cursor = max(cursor, e)
            if cursor >= end_day:
                break
        if end_day - cursor >= timedelta(minutes=30):
            gaps.append((cursor, end_day))
        return [
            {
                "inicio": s.isoformat(timespec="minutes"),
                "fin": e.isoformat(timespec="minutes"),
                "minutos": int((e - s).total_seconds() // 60),
            }
            for s, e in gaps
        ]

    async def _assignments(self, today: date) -> dict:
        board = self.assignments
        if self.reader is None or board is None:
            return {"ok": False, "detalle": "Monday no está conectado."}
        try:
            items = await _items(self.reader, board.id)
        except Exception as exc:
            log.warning("Briefing: no se pudo leer Asignaciones: %s", exc)
            return {"ok": False, "detalle": "No se pudo leer Asignaciones."}
        data = classify_assignments(board, items, today, today, today)
        return {
            "ok": True,
            "tablero": board.name,
            "enlace": board.url,
            "pendientes_total": data["pendientes_total"],
            "vencidas_total": data["vencidas_total"],
            "vencidas": data["vencidas"][:MAX_LIST],
            "vencen_hoy": data["vencen_en_el_periodo"][:MAX_LIST],
            "bloqueadas": data["bloqueadas"][:MAX_LIST],
            "detalle": "",
        }

    async def _meetings_since(self, since: date) -> list:
        if self.meetings is None:
            return []
        start = datetime.combine(since, time(0), self.tz).astimezone()
        try:
            return await self.meetings.between(desde=start.isoformat())
        except Exception as exc:
            log.warning("Briefing: no se pudieron leer las minutas: %s", exc)
            return []

    def _prepare(self, raw_events: list[dict], meetings: list) -> list[dict]:
        """Por cada reunión de hoy, la última minuta relacionada y sus compromisos abiertos.
        Relación: dos o más asistentes en común (uno si la reunión es pequeña) o el mismo
        tema en el título del evento o de la minuta. Las minutas de Plaud casi nunca traen
        asistentes, así que en la práctica decide el título."""
        out = []
        for e in raw_events:
            if event_window(e) is None:
                continue
            s = event_summary(e)
            people, words = _people(s["asistentes"]), _title_words(s["titulo"])
            for m in meetings:  # de la más reciente a la más antigua
                ev = m.evento or {}
                if ev.get("titulo") == s["titulo"] and ev.get("inicio") == s["inicio"]:
                    continue  # la grabación de esta misma reunión
                common = people & _people(ev.get("asistentes") or [])
                other = _title_words(ev.get("titulo") or m.titulo) | _title_words(m.titulo)
                shared = words & other
                needed = 1 if 0 < len(people) <= 3 else 2
                # Tema: la mitad de las palabras significativas del evento (al menos dos si el
                # título tiene tres o más; las siglas como GSI o GITA cuentan).
                same_topic = (
                    bool(words)
                    and len(shared) / len(words) >= 0.5
                    and len(shared) >= (1 if len(words) <= 2 else 2)
                )
                if len(common) >= needed or same_topic:
                    open_items = [
                        " ".join(str(c.get("texto", "")).replace("**", "").split())
                        for c in m.compromisos
                        if not c.get("hecho")
                    ]
                    out.append(
                        {
                            "evento": s["titulo"],
                            "inicio": s["inicio"],
                            "minuta": re.sub(r"^\d{1,2}-\d{1,2}\s+", "", m.titulo),
                            "minuta_fecha": m.inicio,
                            "minuta_id": m.plaud_id,
                            "motivo": "mismos asistentes"
                            if len(common) >= needed
                            else "mismo tema",
                            "compromisos": open_items[:5],
                            "pendientes": list(m.pendientes)[:3],
                        }
                    )
                    break
        return out

    async def _recent(self, now: datetime) -> list[dict]:
        since = now - timedelta(hours=self.cfg.reuniones_recientes_horas)
        if self.meetings is None:
            return []
        try:
            found = await self.meetings.between(desde=since.astimezone().isoformat())
        except Exception as exc:
            log.warning("Briefing: no se pudieron leer las minutas recientes: %s", exc)
            return []
        return [
            {
                "titulo": re.sub(r"^\d{1,2}-\d{1,2}\s+", "", m.titulo),
                "fecha": m.inicio,
                "id": m.plaud_id,
                "compromisos": [
                    " ".join(str(c.get("texto", "")).replace("**", "").split())
                    for c in m.compromisos
                    if not c.get("hecho")
                ][:5],
                "pendientes": list(m.pendientes)[:3],
            }
            for m in found[:5]
        ]

    async def _followup(self, today: date) -> dict:
        """Sin seguimiento (9.2): compromisos de reuniones sin tarea en Asignaciones."""
        if self.followup is None:
            return {"ok": False, "detalle": "Sin minutas o sin Monday."}
        try:
            data = await self.followup.review(today=today)
        except Exception as exc:
            log.warning("Briefing: no se pudo cruzar compromisos: %s", exc)
            return {"ok": False, "detalle": "No se pudieron cruzar los compromisos."}
        if not data["ok"]:
            return {"ok": False, "detalle": data.get("detalle", "")}
        top = self.followup.cfg.max_lista
        keep = ("id", "que", "quien", "cuando", "vencido", "reunion", "reunion_fecha",
                "certeza", "tarea")  # fmt: skip
        rows = [c for c in data["compromisos"] if c["clase"] != "con_tarea"]
        return {
            "ok": True,
            "detalle": data.get("detalle", ""),
            "totales": data["totales"],
            "sin_tarea": [{k: c.get(k) for k in keep} for c in rows if c["clase"] == "sin_tarea"][
                :top
            ],
            "dudosos": [{k: c.get(k) for k in keep} for c in rows if c["clase"] == "dudoso"][:top],
        }

    async def _strategy(self, now: datetime) -> dict:
        """Estrategia (H10): las mejores sugerencias de agenda y lo que se desvía."""
        if self.strategy is None:
            return {"ok": False, "detalle": "Sin procesamiento estratégico."}
        try:
            return self.strategy.brief(await self.strategy.view(fresh=True))
        except Exception as exc:
            log.warning("Briefing: no se pudo armar la estrategia: %s", exc)
            return {"ok": False, "detalle": "No se pudieron calcular las sugerencias."}

    async def _weekly(self, now: datetime) -> dict:
        """Revisión semanal sobre la lectura que acaba de hacer `_strategy` (sin otra vuelta)."""
        if self.strategy is None:
            return {"ok": False, "detalle": "Sin procesamiento estratégico."}
        try:
            return await self.strategy.weekly()
        except Exception as exc:
            log.warning("Briefing: no se pudo armar la revisión semanal: %s", exc)
            return {"ok": False, "detalle": "No se pudo armar la revisión de la semana."}

    async def _projects(self, today: date) -> dict:
        if self.portfolio is None:
            return {"resumen": {"ok": False, "detalle": "Monday no está conectado."}, "foto": None}
        try:
            data = await self.portfolio.read(today, fresh=True)
        except Exception as exc:
            log.warning("Briefing: no se pudieron leer los proyectos: %s", exc)
            return {
                "resumen": {"ok": False, "detalle": "No se pudieron leer los proyectos."},
                "foto": None,
            }
        if not data["rows"]:
            detalle = " ".join(data["errores"]) or "Sin tableros de proyectos."
            return {"resumen": {"ok": False, "detalle": detalle}, "foto": None}
        board_names = {b["key"]: b["nombre"] for b in data["tableros"]}
        flagged = [
            {**r, "tablero": board_names.get(key, key)}
            for key, rows in data["rows"].items()
            for r in rows
        ]
        risky = at_risk(flagged)
        foto = snapshot_of(data["rows"])
        previous = await self.store.previous_snapshot(today.isoformat())
        diff = changes(previous, foto)
        for c in diff:
            c["tablero"] = board_names.get(c["tablero"], c["tablero"])
        keep = ("nombre", "enlace", "tablero", "nivel", "motivos", "fase", "responsable")
        return {
            "resumen": {
                "ok": True,
                "detalle": " ".join(data["errores"]),
                "en_riesgo": [{k: r[k] for k in keep} for r in risky[: self.cfg.max_en_riesgo]],
                "en_riesgo_total": len(risky),
                "cambios": diff,
                "primera_foto": previous is None,
                "tableros": data["tableros"],
            },
            "foto": foto,
        }

    async def _highlight(self, content: dict) -> str | None:
        """«Lo más importante»: lo redacta el modelo sobre los datos seudonimizados."""
        if self.model is None or self.privacy is None:
            return None
        brief = {
            "agenda": [
                {k: e[k] for k in ("titulo", "inicio", "solapa")}
                for e in content["dia"]["agenda"].get("eventos", [])
            ],
            "asignaciones": {
                k: content["dia"]["asignaciones"].get(k)
                for k in ("vencidas_total", "vencidas", "vencen_hoy", "bloqueadas")
            },
            "preparar": content["preparar"],
            "proyectos_en_riesgo": (content["proyectos"] or {}).get("en_riesgo"),
            "cambios_en_proyectos": (content["proyectos"] or {}).get("cambios"),
            "reuniones_recientes": content["reuniones"],
            "sugerencias_de_agenda": [
                {k: s.get(k) for k in ("titulo", "motivo")}
                for s in (content.get("estrategia") or {}).get("agenda", [])
            ],
            "se_estan_desviando": [
                {"nombre": r["nombre"], "senales": [x["texto"] for x in r.get("senales", [])]}
                for r in (content.get("estrategia") or {}).get("radar", [])[:3]
            ],
            "semana": {
                k: (content.get("semana") or {}).get("proyectos", {}).get(k)
                for k in ("avanzaron_total", "se_atrasaron_total")
            }
            if (content.get("semana") or {}).get("ok")
            else None,
            "compromisos_sin_tarea": {
                "total": ((content.get("seguimiento") or {}).get("totales") or {}).get("sin_tarea"),
                "mas_recientes": [
                    c["que"] for c in (content.get("seguimiento") or {}).get("sin_tarea", [])[:3]
                ],
            },
        }
        text = json.dumps(_strip_links(brief), ensure_ascii=False)[:20000]
        try:
            vault = self.privacy.vault(f"briefing:{content['fecha']}")
            hidden = await self.privacy.apseudonymize(text, vault)
            reply = await self.model.ainvoke([SystemMessage(HIGHLIGHT), HumanMessage(hidden)])
            out = vault.rehydrate(reply.text).strip()
            return out or None
        except Exception as exc:  # sin párrafo, el briefing sigue
            log.warning("Briefing: no se pudo redactar «Lo más importante»: %s", exc)
            return None

    # --- consultas -------------------------------------------------------------------

    async def latest(self) -> dict | None:
        return await self.store.latest()

    async def portfolio_view(self, fresh: bool = False) -> dict:
        if self.portfolio is None:
            return {"ok": False, "detalle": "Monday no está conectado.", "tableros": []}
        today = datetime.now(self.tz).date()
        data = await self.portfolio.read(today, fresh)
        board_names = {b["key"]: b["nombre"] for b in data["tableros"]}
        risky = at_risk(
            [
                {**r, "tablero": board_names.get(key, key)}
                for key, rows in data["rows"].items()
                for r in rows
            ]
        )
        keep = ("nombre", "enlace", "tablero", "nivel", "motivos", "fase", "responsable")
        trend: list[dict] = []
        with contextlib.suppress(Exception):  # sin historial, los gráficos de tendencia esperan
            trend = await self.store.trend()
        return {
            "ok": bool(data["tableros"]),
            "detalle": " ".join(data["errores"]),
            "generado": datetime.now(self.tz).isoformat(timespec="seconds"),
            "tableros": data["tableros"],
            "en_riesgo": [{k: r[k] for k in keep} for r in risky],
            "tendencia": trend,
        }


def _strip_links(obj):
    """Sin enlaces ni ids hacia el modelo: no aportan al párrafo."""
    if isinstance(obj, dict):
        return {
            k: _strip_links(v) for k, v in obj.items() if k not in ("enlace", "id", "minuta_id")
        }
    if isinstance(obj, list):
        return [_strip_links(v) for v in obj]
    return obj
