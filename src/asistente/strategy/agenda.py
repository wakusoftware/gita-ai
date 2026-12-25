"""Agenda sugerida (H10, función 1): qué conviene agendar en los próximos días hábiles.

Un motor de señales sin modelo. Cada sugerencia trae su motivo, la evidencia (enlaces a
Monday, Plaud o la agenda), los asistentes con su correo, un hueco libre propuesto dentro de
la jornada y un orden del día armado con los datos. Nada se agenda solo: «Agendar» abre una
conversación que termina en la tarjeta de aprobación de `create_event` (cuenta asistente).
"""

import hashlib
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from asistente.connectors.asignaciones import DONE, _fold
from asistente.strategy.config import StrategyConfig
from asistente.strategy.people import PeopleIndex
from asistente.strategy.signals import Event, Inputs, match_project, split_names

KIND_LABEL = {
    "seguimiento": "Seguimiento",
    "cierre": "Revisión de cierre",
    "coordinacion": "Coordinación",
    "compromisos": "Compromisos sin tarea",
    "preparacion": "Preparación",
    "foco": "Bloque de foco",
    "higiene": "Higiene de agenda",
}


def _id(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def _d(text) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10]) if text else None
    except ValueError:
        return None


class Slots:
    """Huecos libres de los próximos días hábiles, que se van ocupando al proponer."""

    def __init__(
        self,
        events: list[Event],
        start: datetime,
        days: int,
        jornada: tuple[str, str],
        tz: ZoneInfo,
    ):
        a, b = (time.fromisoformat(x) for x in jornada)
        self.free: list[tuple[datetime, datetime]] = []
        day, counted = start.date(), 0
        while counted < days:
            if day.weekday() < 5:
                counted += 1
                lo = max(datetime.combine(day, a, tz), start)
                hi = datetime.combine(day, b, tz)
                busy = sorted(
                    (e.inicio.astimezone(tz), e.fin.astimezone(tz))
                    for e in events
                    if e.inicio.astimezone(tz).date() == day
                )
                cursor = lo
                for s, e in busy:
                    if s > cursor:
                        self._add(cursor, min(s, hi))
                    cursor = max(cursor, e)
                self._add(cursor, hi)
            day += timedelta(days=1)

    def _add(self, s: datetime, e: datetime) -> None:
        # Se redondea el inicio al siguiente cuarto de hora.
        minute = (s.minute + 14) // 15 * 15
        s = s.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=minute)
        if e - s >= timedelta(minutes=30):
            self.free.append((s, e))

    def take(
        self,
        minutes: int,
        before: datetime | None = None,
        longest: bool = False,
        after: date | None = None,
    ) -> tuple[datetime, datetime] | None:
        """`before`: termina antes de esa hora (preparación); `after`: desde ese día (las
        reuniones con otros se proponen con al menos un día de aviso)."""
        need = timedelta(minutes=minutes)
        options = [
            (i, s, e)
            for i, (s, e) in enumerate(self.free)
            if e - s >= need
            and (before is None or s + need <= before)
            and (after is None or s.date() >= after)
        ]
        if not options:
            return None
        if longest:
            i, s, e = max(options, key=lambda o: o[2] - o[1])
        elif before is not None:
            i, s, e = options[-1]  # lo más cerca posible de la reunión
            s = min(e, before) - need
        else:
            i, s, e = options[0]
        start, end = s, s + need
        os, oe = self.free.pop(i)
        if start - os >= timedelta(minutes=30):
            self.free.append((os, start))
        if oe - end >= timedelta(minutes=30):
            self.free.append((end, oe))
        self.free.sort()
        return start, end


def _people(index: PeopleIndex | None, names: list[str]) -> list[dict]:
    out, seen = [], set()
    for n in names:
        if not n or (index and index.is_owner(n)):
            continue
        email = index.email_of(n) if index else None
        key = email or _fold(n)
        if key in seen:
            continue
        seen.add(key)
        out.append({"nombre": index.name_of(email) if (index and email) else n, "correo": email})
    return out


def _has_upcoming(project: dict, upcoming: list[Event], index) -> bool:
    return any(match_project(e, [project], index) for e in upcoming)


def suggest(
    inputs: Inputs,
    *,
    index: PeopleIndex | None,
    people: dict,
    radar: list[dict],
    tiempo: dict,
    cfg: StrategyConfig,
    jornada: tuple[str, str],
    tz: ZoneInfo,
    dismissed: set[str] | None = None,
) -> list[dict]:
    dismissed = dismissed or set()
    ag = lambda k, d: cfg.get("agenda", k, d)  # noqa: E731
    upcoming = inputs.proximo
    start = max(inputs.ahora, datetime.combine(inputs.hoy, time(0), tz))
    slots = Slots(upcoming, start, cfg.horizonte_dias + 1, jornada, tz)
    notice = inputs.hoy + timedelta(days=1)
    while notice.weekday() >= 5:  # siguiente día hábil
        notice += timedelta(days=1)
    per_kind: dict[str, int] = {}
    caps = {"seguimiento": 3, "cierre": 3, "coordinacion": 2, "compromisos": 2, "foco": 2}
    active = inputs.activos()
    by_id = {p["id"]: p for p in active}
    out: list[dict] = []

    def add(kind, key, title, motivo, *, score, minutes=None, asistentes=(), evidencia=(),
            orden=(), detalles=(), before=None, longest=False):  # fmt: skip
        sid = _id(kind, key)
        if sid in dismissed or per_kind.get(kind, 0) >= caps.get(kind, 99):
            return
        per_kind[kind] = per_kind.get(kind, 0) + 1
        after = None if before is not None else notice
        slot = slots.take(minutes, before, longest, after) if minutes else None
        out.append(
            {
                "id": sid,
                "tipo": kind,
                "etiqueta": KIND_LABEL[kind],
                "titulo": title,
                "motivo": motivo,
                "detalles": list(detalles),
                "evidencia": [e for e in evidencia if e.get("texto")],
                "duracion": minutes,
                "hueco": {
                    "inicio": slot[0].isoformat(timespec="minutes"),
                    "fin": slot[1].isoformat(timespec="minutes"),
                }
                if slot
                else None,
                "asistentes": list(asistentes),
                "orden_del_dia": list(orden),
                "puntaje": round(score, 2),
            }
        )

    # 1) Seguimiento con dueños de proyectos críticos con quienes no hay contacto reciente.
    radar_by_id = {r["id"]: r for r in radar}
    for c in people.get("enfriandose", []):
        projects = [by_id.get(_project_id(active, p["nombre"])) for p in c["proyectos"]]
        projects = [p for p in projects if p]
        if not projects:
            continue
        worst = min((0 if p.get("nivel") == "alto" else 1) for p in projects)
        signals = []
        for p in projects:
            r = radar_by_id.get(p["id"])
            reasons = (p.get("motivos") or []) + [s["texto"] for s in (r or {}).get("senales", [])]
            signals.append((p, reasons))
        main = projects[0]["nombre"]
        title = (
            f"Seguimiento: {main}"
            if len(projects) == 1
            else f"Seguimiento de {len(projects)} proyectos con {c['persona']}"
        )
        orden = [
            f"{p['nombre']}: {'; '.join(rs[:2]) or 'estado y próximos pasos'}" for p, rs in signals
        ]
        orden += ["Bloqueos y apoyos que necesita", "Próximos pasos con fecha y responsable"]
        add(
            "seguimiento",
            c["clave"],
            title,
            f"{c['motivo']} con {c['persona']}, responsable de "
            + (
                "un proyecto en riesgo"
                if len(projects) == 1
                else f"{len(projects)} proyectos críticos"
            ),
            score=(3 if worst == 0 else 2)
            + min((c["dias"] or 60) / 30, 2)
            + 0.3 * (len(projects) - 1),
            minutes=int(ag("seguimiento_minutos", 30)) + 15 * (len(projects) > 2),
            asistentes=[{"nombre": c["persona"], "correo": c["correo"]}],
            evidencia=[{"texto": p["nombre"], "enlace": p.get("enlace")} for p in projects],
            orden=orden,
            detalles=[f"{p['nombre']}: {', '.join(rs[:3])}" for p, rs in signals if rs],
        )

    # 2) Revisión de cierre: proyectos que cierran pronto con avance bajo y sin reunión próxima.
    horizon = int(ag("dias_para_cierre", 14))
    for p in active:
        fin = _d(p.get("fin"))
        if not fin or not (0 <= (fin - inputs.hoy).days <= horizon):
            continue
        if p.get("real") is not None and p["real"] >= 90:
            continue
        if _has_upcoming(p, upcoming, index):
            continue
        days = (fin - inputs.hoy).days
        progress = f"{p['real']:g} %" if p.get("real") is not None else "sin avance cargado"
        add(
            "cierre",
            p["id"],
            f"Revisión de cierre: {p['nombre']}",
            f"Cierra en {days} días ({fin.isoformat()}) con {progress}",
            score=2 + (1 - days / max(horizon, 1)),
            minutes=int(ag("revision_minutos", 45)),
            asistentes=_people(index, split_names(p.get("responsable"))),
            evidencia=[{"texto": p["nombre"], "enlace": p.get("enlace")}],
            orden=[
                "Qué falta para cerrar y si la fecha es realista",
                "Entregables y criterios de aceptación",
                "Decidir: cerrar, replanificar o escalar",
            ],
        )

    # 3) Coordinación: dependencias de mitigación con la predecesora atrasada.
    names = {_fold(m["nombre"]): m for m in inputs.mitigacion}
    for m in inputs.mitigacion:
        if m.get("hecho"):
            continue
        for dep_name in split_names(m.get("depende")):
            dep = names.get(_fold(dep_name))
            if not dep or dep.get("hecho"):
                continue
            dep_end, own_start = _d(dep.get("fin")), _d(m.get("inicio"))
            late = dep_end is not None and dep_end < inputs.hoy
            blocks = dep_end and own_start and dep_end > own_start
            if not (late or blocks):
                continue
            why = (
                f"«{dep['nombre']}» debía terminar el {dep_end.isoformat()} y sigue abierta"
                if late
                else f"«{dep['nombre']}» termina después de que empiece «{m['nombre']}»"
            )
            add(
                "coordinacion",
                f"{dep['id']}>{m['id']}",
                f"Coordinación: {dep['nombre']} → {m['nombre']}",
                why,
                score=2.2 if late else 1.8,
                minutes=int(ag("coordinacion_minutos", 30)),
                asistentes=_people(
                    index, split_names(dep.get("dueno")) + split_names(m.get("dueno"))
                ),
                evidencia=[
                    {"texto": dep["nombre"], "enlace": dep.get("enlace")},
                    {"texto": m["nombre"], "enlace": m.get("enlace")},
                ],
                orden=[
                    f"Estado real de «{dep['nombre']}» y nueva fecha",
                    f"Impacto en «{m['nombre']}» y en el plan de mitigación",
                    "Acordar fecha comprometida y responsable",
                ],
            )

    # 4) Compromisos sin tarea acumulados de una misma reunión.
    follow = inputs.seguimiento or {}
    groups: dict[str, list[dict]] = {}
    for c in follow.get("compromisos") or []:
        if c.get("clase") == "sin_tarea":
            groups.setdefault(c.get("plaud_id") or c.get("reunion") or "", []).append(c)
    meetings = {m.plaud_id: m for m in inputs.minutas}
    need = int(ag("compromisos_por_reunion", 3))
    ranked = sorted(
        groups.items(), key=lambda kv: (-len(kv[1]), kv[1][0].get("reunion_fecha") or "")
    )
    for key, items in ranked[:3]:
        if len(items) < need:
            continue
        m = meetings.get(key)
        attendees = list((m.evento or {}).get("asistentes") or []) if m else []
        add(
            "compromisos",
            key,
            f"Seguimiento de acuerdos: {items[0].get('reunion')}",
            f"{len(items)} compromisos de la reunión del {items[0].get('reunion_fecha')} "
            "siguen sin tarea en Asignaciones",
            score=1.5 + min(len(items), 10) / 10,
            minutes=int(ag("seguimiento_minutos", 30)),
            asistentes=_people(index, attendees),
            evidencia=[{"texto": f"Minuta: {items[0].get('reunion')}", "enlace": None}],
            orden=[c.get("que") or "" for c in items[:6]]
            + ["Asignar responsable y fecha a cada uno (se registran en Asignaciones)"],
        )

    # 5) Preparación: reuniones de los próximos 2 días hábiles sobre proyectos que preocupan.
    watch = {r["id"] for r in radar} | {p["id"] for p in active if p.get("nivel")}
    soon = inputs.hoy + timedelta(days=3 if inputs.hoy.weekday() >= 3 else 2)
    for e in upcoming:
        if not (inputs.ahora < e.inicio and e.inicio.date() <= soon):
            continue
        p = match_project(e, [by_id[i] for i in watch if i in by_id], index)
        if not p:
            continue
        local = e.inicio.astimezone(tz)
        reasons = (p.get("motivos") or []) + [
            s["texto"] for s in radar_by_id.get(p["id"], {}).get("senales", [])
        ]
        add(
            "preparacion",
            f"{e.titulo}|{e.inicio.isoformat()}",
            f"Preparar: {e.titulo}",
            f"Reunión del {local.strftime('%d/%m %H:%M')} sobre «{p['nombre']}», que está "
            + ("en riesgo" if p.get("nivel") == "alto" else "en observación"),
            score=1.6,
            minutes=int(ag("preparacion_minutos", 30)),
            before=e.inicio,
            evidencia=[
                {"texto": e.titulo, "enlace": e.enlace},
                {"texto": p["nombre"], "enlace": p.get("enlace")},
            ],
            orden=[f"Revisar: {r}" for r in reasons[:3]]
            + ["Última minuta y compromisos abiertos", "Qué decisión necesito llevarme"],
        )

    # 6) Foco: semana cargada de reuniones o proyectos críticos sin tiempo.
    nxt = tiempo.get("proxima_semana") or {}
    focus = int(cfg.get("tiempo", "foco_minutos", 90))
    if nxt.get("carga_alta"):
        add(
            "foco",
            f"carga|{inputs.hoy.isocalendar()[1]}",
            "Bloque de foco protegido",
            f"La próxima semana tiene {round((nxt.get('fraccion_reuniones') or 0) * 100)} % "
            "de la jornada en reuniones",
            score=1.4,
            minutes=focus,
            longest=True,
            orden=["Trabajo estratégico sin reuniones"],
        )
    for p in (tiempo.get("criticos_sin_tiempo") or [])[:2]:
        add(
            "foco",
            f"critico|{p['nombre']}",
            f"Foco: {p['nombre']}",
            f"Proyecto {'en riesgo' if p.get('nivel') == 'alto' else 'prioritario'} sin "
            f"ninguna reunión en los últimos {tiempo.get('dias', 7)} días",
            score=1.3 + (p.get("nivel") == "alto") * 0.5,
            minutes=60,
            longest=True,
            evidencia=[{"texto": p["nombre"], "enlace": p.get("enlace")}],
            orden=["Revisar estado y riesgos", "Decidir si requiere reunión con el responsable"],
        )

    # 7) Higiene: recurrentes sin grabación ni compromisos en las últimas veces.
    k = int(ag("recurrente_min_veces", 3))
    recorded = {
        ((m.evento or {}).get("titulo"), str((m.evento or {}).get("inicio"))[:16])
        for m in inputs.minutas
        if m.evento
    }
    series: dict[str, list[Event]] = {}
    for e in inputs.pasado:
        series.setdefault(e.serie or _fold(e.titulo), []).append(e)
    upcoming_keys = {e.serie or _fold(e.titulo) for e in upcoming}
    for key, occ in series.items():
        if len(occ) < k or key not in upcoming_keys:
            continue
        last = occ[-k:]
        if any((e.titulo, e.inicio.isoformat()[:16]) in recorded for e in last):
            continue
        hours = sum(e.minutos for e in occ) / 60
        add(
            "higiene",
            key,
            f"Revisar recurrente: {occ[-1].titulo}",
            f"Se repitió {len(occ)} veces en {cfg.historia_dias} días ({hours:.1f} h) sin "
            "grabación ni compromisos registrados",
            score=1.0 + min(hours / 10, 1),
            evidencia=[{"texto": occ[-1].titulo, "enlace": occ[-1].enlace}],
            orden=[
                "¿Sigue haciendo falta?",
                "Acortarla, espaciarla o cambiarla por un resumen escrito",
            ],
        )

    out.sort(key=lambda s: -s["puntaje"])
    return out


def _project_id(active: list[dict], name: str) -> str | None:
    return next((p["id"] for p in active if p["nombre"] == name), None)


def schedule_prompt(s: dict, tz: ZoneInfo) -> str:
    """Pedido para el chat: termina en la tarjeta de aprobación de `create_event`."""
    when = ""
    if s.get("hueco"):
        a = datetime.fromisoformat(s["hueco"]["inicio"]).astimezone(tz)
        b = datetime.fromisoformat(s["hueco"]["fin"]).astimezone(tz)
        when = f" el {a.strftime('%d/%m/%Y')} de {a.strftime('%H:%M')} a {b.strftime('%H:%M')}"
    who = [p["correo"] for p in s.get("asistentes", []) if p.get("correo")]
    missing = [p["nombre"] for p in s.get("asistentes", []) if not p.get("correo")]
    lines = [
        f"Agenda en el calendario de la cuenta asistente «{s['titulo']}»{when} (hora local).",
        f"Invitados: {', '.join(who)}." if who else "Sin invitados.",
    ]
    if missing:
        lines.append(f"No tengo el correo de: {', '.join(missing)}; pregúntame antes de invitar.")
    lines.append(f"Motivo: {s['motivo']}.")
    if s.get("orden_del_dia"):
        lines.append("Orden del día: " + "; ".join(s["orden_del_dia"]) + ".")
    lines.append(
        "Usa create_event de la cuenta asistente con ese título, horario, invitados y el orden "
        "del día en la descripción. Si el hueco ya no está libre, propón otro antes de crear."
    )
    return "\n".join(lines)


def is_done(status: str | None) -> bool:
    return _fold(status or "") in DONE
