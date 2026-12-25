"""Radar de desvío (H10, función 3): lo que se está desviando antes de que esté en rojo.

- **Estancado:** proyecto activo sin cambios en Monday (`updated_at`) en N días.
- **Fin proyectado:** al ritmo medido entre fotos del briefing (al menos una semana de
  historial), ¿cuándo llegaría al 100 %? Si es después del fin planificado, avisa. No se
  proyecta desde el inicio: el avance de Monday es el de la fase, no el del proyecto.
- **Brecha que crece:** el desvío (avance esperado − real) aumenta entre fotos.

Complementa la regla de «en riesgo» del briefing, que mira solo el estado de hoy.
"""

from datetime import date, datetime, timedelta

from asistente.strategy.config import StrategyConfig

RANK = {"alto": 0, "medio": 1}


def _d(text: str | None) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10]) if text else None
    except ValueError:
        return None


def _age_days(updated: str | None, today: date) -> int | None:
    if not updated:
        return None
    try:
        dt = datetime.fromisoformat(str(updated).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (today - dt.date()).days


def _history(pid: str, fotos: list[tuple[str, dict]], today: date, min_days: int):
    """La foto más antigua (hasta 60 días) con al menos `min_days` de separación."""
    for fecha, foto in fotos:  # de la más antigua a la más reciente
        day = _d(fecha)
        if not day or (today - day).days > 60 or (today - day).days < min_days:
            continue
        prev = (foto or {}).get(pid)
        if prev and prev.get("real") is not None:
            return day, prev
    return None


def radar(projects: list[dict], fotos: list[tuple[str, dict]], today: date, cfg: StrategyConfig):
    min_days = int(cfg.get("radar", "min_dias_historial", 7))
    stale_days = int(cfg.get("radar", "dias_sin_movimiento", 21))
    late_hi = int(cfg.get("radar", "retraso_alto_dias", 30))
    late_mid = int(cfg.get("radar", "retraso_medio_dias", 10))
    gap_up = float(cfg.get("radar", "brecha_crece_puntos", 5))
    out = []
    for p in projects:
        if not p.get("activo"):
            continue
        signals, level = [], None
        late_days, projected, method = None, None, None
        age = _age_days(p.get("actualizado"), today)
        if age is not None and age >= stale_days:
            signals.append({"tipo": "estancado", "texto": f"Sin cambios en Monday hace {age} días"})
            level = "alto" if p.get("nivel") == "alto" else "medio"

        real, fin, inicio = p.get("real"), _d(p.get("fin")), _d(p.get("inicio"))
        hist = _history(p["id"], fotos, today, min_days)
        if real is not None and real < 100 and fin:
            speed = None
            if hist:
                day, prev = hist
                elapsed = (today - day).days
                speed = (real - prev["real"]) / elapsed if elapsed else None
                method = "entre fotos"
                if (
                    speed is not None
                    and speed <= 0
                    and not any(s["tipo"] == "estancado" for s in signals)
                ):
                    signals.append(
                        {"tipo": "sin_avance", "texto": f"Sin avance en los últimos {elapsed} días"}
                    )
                    level = level or "medio"
            elif inicio and (today - inicio).days >= 14 and real == 0:
                signals.append(
                    {
                        "tipo": "sin_avance",
                        "texto": f"Sin avance cargado y empezó hace {(today - inicio).days} días",
                    }
                )
                level = level or "medio"
            if speed and speed > 0:
                projected = today + timedelta(days=round((100 - real) / speed))
                late_days = (projected - fin).days
                if late_days >= late_mid:
                    weeks = max(1, round(late_days / 7))
                    span = "más de un año" if late_days > 365 else f"unas {weeks} semanas"
                    signals.append(
                        {
                            "tipo": "retraso",
                            "texto": (
                                f"Al ritmo actual ({method}) terminaría el "
                                f"{projected.isoformat()}, {span} después del plan "
                                f"({fin.isoformat()})"
                            ),
                        }
                    )
                    level = "alto" if late_days >= late_hi else (level or "medio")

        if hist and p.get("esperado") is not None and real is not None:
            day, prev = hist
            if prev.get("esperado") is not None:
                before = prev["esperado"] - prev["real"]
                now = p["esperado"] - real
                if now - before >= gap_up:
                    signals.append(
                        {
                            "tipo": "brecha",
                            "texto": (
                                f"La brecha con el avance esperado creció de {before:g} a "
                                f"{now:g} puntos desde el {day.isoformat()}"
                            ),
                        }
                    )
                    level = level or "medio"

        if signals:
            out.append(
                {
                    "id": p["id"],
                    "nombre": p["nombre"],
                    "enlace": p.get("enlace"),
                    "tablero": p.get("tablero"),
                    "responsable": p.get("responsable"),
                    "nivel": level or "medio",
                    "nivel_hoy": p.get("nivel"),
                    "senales": signals,
                    "fin": p.get("fin"),
                    "fin_proyectado": projected.isoformat() if projected else None,
                    "retraso_dias": late_days,
                    "metodo": method,
                    "sin_cambios_dias": age,
                }
            )
    out.sort(key=lambda r: (RANK.get(r["nivel"], 2), -(r["retraso_dias"] or 0), -len(r["senales"])))
    return out
