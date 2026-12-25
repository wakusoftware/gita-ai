"""¿Dónde se va mi tiempo? (H10, función 4).

Cada reunión de los últimos días se asigna a un proyecto (por el título o por sus
asistentes ↔ responsables) y, a través de él, a su grupo o programa; lo que no se asocia
queda como «Operativo y otros». Se compara con las prioridades: proyectos críticos que no
recibieron tiempo, y la carga de reuniones frente a la jornada.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from asistente.strategy.config import StrategyConfig
from asistente.strategy.people import PeopleIndex
from asistente.strategy.signals import Inputs, match_project

OTHER = "Operativo y otros"


def _work_days(start: date, end: date) -> int:
    n, d = 0, start
    while d <= end:
        n += d.weekday() < 5
        d += timedelta(days=1)
    return n


def time_view(
    inputs: Inputs,
    index: PeopleIndex | None,
    cfg: StrategyConfig,
    jornada: tuple[str, str],
    tz: ZoneInfo,
) -> dict:
    days = int(cfg.get("tiempo", "dias", 7))
    since = datetime.combine(inputs.hoy - timedelta(days=days), time(0), tz)
    a, b = (time.fromisoformat(x) for x in jornada)
    day_hours = (datetime.combine(inputs.hoy, b) - datetime.combine(inputs.hoy, a)).seconds / 3600
    active = inputs.activos()

    by_project: dict[str, dict] = {}
    by_group: dict[str, float] = {}
    total = 0.0
    for e in inputs.pasado:
        if e.inicio < since or e.inicio > inputs.ahora:
            continue
        hours = e.minutos / 60
        total += hours
        p = match_project(e, active, index)
        group = (p.get("grupo") or OTHER) if p else OTHER
        by_group[group] = by_group.get(group, 0) + hours
        if p:
            row = by_project.setdefault(
                p["id"],
                {"nombre": p["nombre"], "enlace": p.get("enlace"), "horas": 0.0, "reuniones": 0},
            )
            row["horas"] += hours
            row["reuniones"] += 1

    capacity = _work_days(since.date(), inputs.hoy - timedelta(days=1)) * day_hours or day_hours
    upcoming_end = inputs.ahora + timedelta(days=7)
    next_hours = sum(
        e.minutos / 60 for e in inputs.proximo if inputs.ahora <= e.inicio <= upcoming_end
    )
    next_capacity = _work_days(inputs.hoy, upcoming_end.date()) * day_hours or day_hours
    critical = [p for p in active if p.get("nivel") == "alto"]  # en riesgo hoy
    no_time = [
        {"nombre": p["nombre"], "enlace": p.get("enlace"), "nivel": p.get("nivel"),
         "prioridad": p.get("prioridad"), "responsable": p.get("responsable")}
        for p in critical
        if p["id"] not in by_project
    ]  # fmt: skip
    high = float(cfg.get("tiempo", "carga_alta", 0.7))
    groups = sorted(
        ({"grupo": g, "horas": round(h, 1)} for g, h in by_group.items()), key=lambda x: -x["horas"]
    )
    other = by_group.get(OTHER, 0.0)
    return {
        "desde": since.date().isoformat(),
        "dias": days,
        "horas_reunion": round(total, 1),
        "capacidad_horas": round(capacity, 1),
        "fraccion_reuniones": round(total / capacity, 2) if capacity else None,
        "fraccion_operativo": round(other / total, 2) if total else None,
        "por_grupo": groups,
        "por_proyecto": sorted(
            ({**v, "horas": round(v["horas"], 1)} for v in by_project.values()),
            key=lambda x: -x["horas"],
        )[:10],
        "criticos_sin_tiempo": no_time,
        "criticos_total": len(critical),
        "proxima_semana": {
            "horas_reunion": round(next_hours, 1),
            "fraccion_reuniones": round(next_hours / next_capacity, 2) if next_capacity else None,
            "carga_alta": bool(next_capacity) and next_hours / next_capacity >= high,
        },
        "carga_alta": bool(capacity) and total / capacity >= high,
    }
