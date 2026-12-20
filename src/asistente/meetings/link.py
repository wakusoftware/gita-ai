"""Enlace grabación ↔ evento de la agenda combinada (6.4).

Una grabación corresponde al evento con el que más se solapa en el tiempo. Se tolera que la
grabación empiece un poco antes o termine después (se enciende el Plaud al entrar a la sala).
Los eventos de día completo no cuentan.
"""

from datetime import UTC, datetime, timedelta

from asistente.connectors.agenda import _end, _start

TOLERANCE = timedelta(minutes=15)
MIN_OVERLAP = 0.25  # fracción mínima de la grabación (o del evento) que debe solaparse


def parse_time(value) -> datetime | None:
    """ISO 8601, epoch (s o ms) → datetime con zona (UTC si no trae)."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, int | float) or (isinstance(value, str) and value.isdigit()):
            n = float(value)
            return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, UTC)
        text = str(value)
        if "T" not in text:
            return None  # fecha sin hora (día completo)
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (ValueError, OverflowError, OSError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def event_window(event: dict) -> tuple[datetime, datetime] | None:
    start, end = parse_time(_start(event)), parse_time(_end(event))
    if start is None:
        return None
    return start, end or start + timedelta(hours=1)


def match_event(start: datetime, end: datetime | None, events: list[dict]) -> dict | None:
    """Evento que mejor coincide con la grabación [start, end], o None."""
    end = end or start + timedelta(minutes=30)
    best, best_score = None, 0.0
    for event in events:
        window = event_window(event)
        if window is None:
            continue
        ev_start, ev_end = window
        if start > ev_end + TOLERANCE or end < ev_start - TOLERANCE:
            continue
        overlap = (min(end, ev_end) - max(start, ev_start)).total_seconds()
        rec_len = max((end - start).total_seconds(), 60)
        ev_len = max((ev_end - ev_start).total_seconds(), 60)
        score = max(overlap / rec_len, overlap / ev_len)
        if overlap <= 0:
            # Sin solape pero dentro de la tolerancia: cuenta poco, por cercanía del inicio.
            gap = abs((start - ev_start).total_seconds())
            score = MIN_OVERLAP * (1 - gap / TOLERANCE.total_seconds())
        if score > best_score:
            best, best_score = event, score
    return best if best_score >= MIN_OVERLAP * 0.5 else None


def event_summary(event: dict) -> dict:
    """Lo que la minuta toma del evento: título, horario, asistentes y calendarios."""
    attendees = []
    for a in event.get("attendees") or []:
        if isinstance(a, dict):
            name = a.get("displayName") or a.get("name") or a.get("email")
            if name and not a.get("self") and not a.get("resource"):
                attendees.append(str(name))
        elif a:
            attendees.append(str(a))
    return {
        "titulo": event.get("summary") or event.get("title") or "(sin título)",
        "inicio": _start(event),
        "fin": _end(event),
        "asistentes": attendees,
        "calendarios": event.get("cuentas") or [],
        "enlace": event.get("htmlLink") or event.get("link"),
    }
