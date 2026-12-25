"""Revisión semanal ejecutiva (H10 entrega 2): el viernes, qué avanzó y qué se atrasó contra
la foto del cierre de la semana anterior, la semana en reuniones y acuerdos, las tres
prioridades propuestas y la agenda sugerida. Sin modelo; se exporta a Word sin modelo.
"""

from datetime import date, timedelta
from typing import Any

from asistente.documents.model import Bloque, Documento, Tabla
from asistente.strategy.signals import Inputs

RANK = {None: 0, "medio": 1, "alto": 2}
LEVEL = {None: "sin riesgo", "medio": "atención", "alto": "en riesgo"}


def week_start(today: date) -> date:
    return today - timedelta(days=today.weekday())


def _base(fotos: list[tuple[str, dict]], monday: date) -> tuple[str | None, dict | None]:
    """Foto de comparación: la última antes del lunes; si no hay, la primera de la semana."""
    before = [(f, s) for f, s in fotos if f < monday.isoformat()]
    if before:
        return before[-1]
    this_week = [(f, s) for f, s in fotos if f >= monday.isoformat()]
    return this_week[0] if this_week else (None, None)


def _num(x) -> float | None:
    try:
        return float(x) if x is not None else None
    except (TypeError, ValueError):
        return None


def _gap(p: dict) -> float | None:
    real, expected = _num(p.get("real")), _num(p.get("esperado"))
    return expected - real if real is not None and expected is not None else None


def project_changes(base: dict | None, projects: list[dict], min_delta: float = 1.0) -> dict:
    """Avanzaron, se atrasaron (brecha mayor o nivel peor) y cambios de nivel."""
    out: dict[str, list] = {"avanzaron": [], "se_atrasaron": [], "mejoraron": []}
    if not base:
        return out
    for p in projects:
        if not p.get("activo", True):
            continue
        old = base.get(str(p["id"]))
        if not old:
            continue
        row = {"nombre": p["nombre"], "enlace": p.get("enlace"), "tablero": p.get("tablero")}
        r0, r1 = _num(old.get("real")), _num(p.get("real"))
        delta = (r1 - r0) if r0 is not None and r1 is not None else None
        g0, g1 = _gap(old), _gap(p)
        worse_level = RANK.get(p.get("nivel"), 0) > RANK.get(old.get("nivel"), 0)
        better_level = RANK.get(p.get("nivel"), 0) < RANK.get(old.get("nivel"), 0)
        if delta is not None and delta >= min_delta:
            out["avanzaron"].append({**row, "de": r0, "a": r1, "puntos": round(delta, 1)})
        grew = g0 is not None and g1 is not None and g1 - g0 >= min_delta
        if worse_level or grew:
            why = []
            if worse_level:
                why.append(f"pasó de {LEVEL[old.get('nivel')]} a {LEVEL[p.get('nivel')]}")
            if grew:
                why.append(f"brecha de {g0:.0f} a {g1:.0f} puntos")
            out["se_atrasaron"].append({**row, "motivo": "; ".join(why), "nivel": p.get("nivel")})
        elif better_level:
            out["mejoraron"].append(
                {**row, "motivo": f"pasó de {LEVEL[old.get('nivel')]} a {LEVEL[p.get('nivel')]}"}
            )
    out["avanzaron"].sort(key=lambda r: -r["puntos"])
    out["se_atrasaron"].sort(key=lambda r: -RANK.get(r["nivel"], 0))
    return out


def _priorities(view: dict) -> list[dict]:
    """Tres prioridades para la próxima semana, cada una con su porqué y su enlace."""
    out: list[dict] = []
    for r in view.get("radar") or []:
        if r.get("nivel") == "alto" and len(out) < 2:
            first = (r.get("senales") or [{}])[0].get("texto", "")
            out.append(
                {"texto": f"Destrabar «{r['nombre']}»", "porque": first, "enlace": r.get("enlace")}
            )
    gaps = (view.get("alineacion") or {}).get("huecos") or []
    if gaps:
        g = gaps[0]
        out.append(
            {
                "texto": f"Decidir quién lleva la iniciativa #{g['num']} «{g['nombre']}» del plan",
                "porque": f"Vigente en el año {g.get('ano')} y sin proyecto en el portafolio",
                "enlace": None,
            }
        )
    for s in view.get("agenda") or []:
        if len(out) >= 3:
            break
        out.append({"texto": s["titulo"], "porque": s["motivo"], "enlace": None})
    return out[:3]


def weekly_review(inputs: Inputs, view: dict) -> dict[str, Any]:
    today = inputs.hoy
    monday = week_start(today)
    base_date, base = _base(inputs.fotos, monday)
    changes = project_changes(base, inputs.proyectos)
    since = monday.isoformat()
    minutes = [m for m in inputs.minutas if (m.inicio or "")[:10] >= since]
    week_events = [e for e in inputs.pasado if e.inicio.date() >= monday]
    pending = [
        c
        for c in (inputs.seguimiento or {}).get("compromisos", [])
        if c.get("clase") == "sin_tarea" and (c.get("reunion_fecha") or "") >= since
    ]
    hours = round(sum(e.minutos for e in week_events) / 60, 1)
    return {
        "ok": True,
        "desde": since,
        "hasta": today.isoformat(),
        "base": base_date,
        "detalle": ""
        if base_date
        else "Todavía no hay foto anterior de los proyectos para comparar.",
        "proyectos": {k: v[:10] for k, v in changes.items()}
        | {k + "_total": len(v) for k, v in changes.items()},
        "reuniones": {
            "eventos": len(week_events),
            "horas": hours,
            "grabadas": len(minutes),
            "compromisos_nuevos": sum(len(m.compromisos or []) for m in minutes),
            "sin_tarea": len(pending),
        },
        "asignaciones": {
            "pendientes": len(inputs.asignaciones),
            "vencidas": sum(1 for a in inputs.asignaciones if a.get("vencida")),
        },
        "radar_alto": sum(1 for r in view.get("radar") or [] if r.get("nivel") == "alto"),
        "prioridades": _priorities(view),
        "proxima_semana": [
            {k: s.get(k) for k in ("id", "etiqueta", "titulo", "motivo", "hueco", "pedido")}
            for s in (view.get("agenda") or [])[:5]
        ],
    }


def _fecha(iso: str) -> str:
    from asistente.documents.docx_render import fecha_es

    return fecha_es(date.fromisoformat(iso[:10]))


def _pl(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def _h(hours: float) -> str:
    return f"{hours:g}".replace(".", ",")


def as_document(review: dict, tz_name: str = "") -> Documento:
    """La revisión como documento para el comité (Word), sin pasar por el modelo."""
    p, r = review["proyectos"], review["reuniones"]
    up, down = p["avanzaron_total"], p["se_atrasaron_total"]
    blocks: list[Bloque] = [
        Bloque(tipo="titulo", texto="Resumen", nivel=1),
        Bloque(
            tipo="vinetas",
            items=[
                f"**{up}** {_pl(up, 'proyecto avanzó', 'proyectos avanzaron')} y **{down}** "
                f"{_pl(down, 'se atrasó', 'se atrasaron')} frente a la semana anterior.",
                f"**{r['eventos']}** {_pl(r['eventos'], 'reunión', 'reuniones')} "
                f"({_h(r['horas'])} h); **{r['grabadas']}** "
                f"{_pl(r['grabadas'], 'grabada', 'grabadas')}, con **{r['compromisos_nuevos']}** "
                f"compromisos, **{r['sin_tarea']}** sin tarea.",
                f"Asignaciones: **{review['asignaciones']['pendientes']}** pendientes, "
                f"**{review['asignaciones']['vencidas']}** vencidas.",
                f"**{review['radar_alto']}** "
                f"{_pl(review['radar_alto'], 'proyecto', 'proyectos')} "
                "con desvío alto en el radar.",
            ],
        ),
    ]
    if review.get("detalle"):
        blocks.append(Bloque(tipo="parrafo", texto=f"*{review['detalle']}*"))
    if review["prioridades"]:
        blocks += [
            Bloque(tipo="titulo", texto="Prioridades propuestas para la próxima semana", nivel=1),
            Bloque(
                tipo="numerada",
                items=[f"**{x['texto']}**. {x['porque']}" for x in review["prioridades"]],
            ),
        ]
    if p["avanzaron"]:
        blocks += [
            Bloque(tipo="titulo", texto="Qué avanzó", nivel=1),
            Bloque(
                tipo="tabla",
                tabla=Tabla(
                    columnas=["Proyecto", "Tablero", "Avance", "Puntos"],
                    filas=[
                        [
                            x["nombre"],
                            x["tablero"],
                            f"{x['de']:.0f} % → {x['a']:.0f} %",
                            f"+{x['puntos']}",
                        ]
                        for x in p["avanzaron"]
                    ],  # fmt: skip
                ),
            ),
        ]
    if p["se_atrasaron"]:
        blocks += [
            Bloque(tipo="titulo", texto="Qué se atrasó", nivel=1),
            Bloque(
                tipo="tabla",
                tabla=Tabla(
                    columnas=["Proyecto", "Tablero", "Motivo"],
                    filas=[[x["nombre"], x["tablero"], x["motivo"]] for x in p["se_atrasaron"]],
                ),
            ),
        ]
    if review["proxima_semana"]:
        blocks += [
            Bloque(tipo="titulo", texto="Agenda sugerida para la próxima semana", nivel=1),
            Bloque(
                tipo="vinetas",
                items=[f"**{s['titulo']}**: {s['motivo']}" for s in review["proxima_semana"]],
            ),
        ]
    return Documento(
        formato="docx",
        titulo="Revisión semanal",
        subtitulo=f"Del {_fecha(review['desde'])} al {_fecha(review['hasta'])}",
        bloques=blocks,
        fuentes=["Monday (Proyectos GITA y GSI, Asignaciones)", "Agenda combinada", "Plaud"],
        nombre_archivo=f"revision-semanal-{review['hasta']}",
    )
