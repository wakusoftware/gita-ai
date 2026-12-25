"""«Escúchalo» (spec 9.1, CU-08): el briefing en voz, **solo con conteos**.

Se arma sin el modelo a partir del briefing guardado. No lleva nombres, títulos, montos ni
fechas: solo cuántas reuniones, vencidas, proyectos en riesgo y compromisos sin tarea hay,
con los números escritos en palabras. Así cumple la regla de la voz (8.2, 11.2): a la
síntesis no va texto con datos del usuario, ni rehidratado. El detalle queda en pantalla.
"""

from datetime import datetime

UNITS = ["cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve",
         "diez", "once", "doce", "trece", "catorce", "quince", "dieciséis", "diecisiete",
         "dieciocho", "diecinueve", "veinte", "veintiuno", "veintidós", "veintitrés",
         "veinticuatro", "veinticinco", "veintiséis", "veintisiete", "veintiocho",
         "veintinueve"]  # fmt: skip
TENS = {3: "treinta", 4: "cuarenta", 5: "cincuenta", 6: "sesenta", 7: "setenta",
        8: "ochenta", 9: "noventa"}  # fmt: skip
HUNDREDS = {1: "ciento", 2: "doscientos", 3: "trescientos", 4: "cuatrocientos",
            5: "quinientos", 6: "seiscientos", 7: "setecientos", 8: "ochocientos",
            9: "novecientos"}  # fmt: skip


MAX_CHARS = 700  # unos 35 s de audio


def words(n: int, fem: bool = False) -> str:
    """Número en palabras (0–999; más, «más de novecientos noventa y nueve»)."""
    if n > 999:
        return "más de novecientas noventa y nueve" if fem else "más de novecientos noventa y nueve"
    if n == 100:
        return "cien"
    out = []
    if n >= 100:
        h = HUNDREDS[n // 100]
        out.append(h.replace("ientos", "ientas") if fem and n // 100 > 1 else h)
        n %= 100
        if n == 0:
            return " ".join(out)
    w = UNITS[n] if n < 30 else TENS[n // 10] + (f" y {UNITS[n % 10]}" if n % 10 else "")
    if w.endswith("uno"):  # «un proyecto», «una reunión», «veintiún», «treinta y un»
        w = w[:-3] + ("una" if fem else "ún" if w == "veintiuno" else "un")
    out.append(w)
    return " ".join(out)


def count(n: int, singular: str, plural: str, fem: bool = False, pron: bool = False) -> str:
    """`pron`: el número va solo, sin sustantivo («uno cambió», no «un cambió»)."""
    w = words(n, fem)
    if pron and not fem and (w == "un" or w.endswith((" un", "veintiún"))):
        w = w[:-2] + "uno" if w.endswith("ún") else w + "o"
    return f"{w} {singular if n == 1 else plural}"


def _join(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " y " + parts[-1]


def spoken_briefing(content: dict, now: datetime) -> str:
    greet = (
        "Buenos días" if now.hour < 12 else "Buenas tardes" if now.hour < 19 else "Buenas noches"
    )
    lines = [f"{greet}. Este es tu resumen."]

    agenda = (content.get("dia") or {}).get("agenda") or {}
    if agenda.get("ok"):
        events = [e for e in agenda.get("eventos", []) if not e.get("dia_completo")]
        overlaps = sum(1 for e in events if e.get("solapa"))
        if not events:
            lines.append("Hoy no tienes reuniones.")
        else:
            text = f"Hoy tienes {count(len(events), 'reunión', 'reuniones', fem=True)}"
            if overlaps:
                text += f", y {count(overlaps, 'se solapa', 'se solapan', fem=True)} con otra"
            lines.append(text + ".")

    a = (content.get("dia") or {}).get("asignaciones") or {}
    if a.get("ok"):
        parts = []
        if a.get("vencidas_total"):
            parts.append(count(a["vencidas_total"], "vencida", "vencidas", fem=True))
        if a.get("vencen_hoy"):
            parts.append(f"{words(len(a['vencen_hoy']), fem=True)} que vence"
                         f"{'' if len(a['vencen_hoy']) == 1 else 'n'} hoy")  # fmt: skip
        if a.get("bloqueadas"):
            parts.append(count(len(a["bloqueadas"]), "bloqueada", "bloqueadas", fem=True))
        lines.append(
            f"En Asignaciones hay {_join(parts)}." if parts
            else "En Asignaciones no hay nada vencido ni que venza hoy."
        )  # fmt: skip

    prep = content.get("preparar") or []
    if prep:
        lines.append(
            f"Para preparar: {count(len(prep), 'reunión tiene', 'reuniones tienen', fem=True)} "
            "minutas anteriores con compromisos."
        )

    p = content.get("proyectos") or {}
    if p.get("ok"):
        risky = p.get("en_riesgo_total") or 0
        changed = len(p.get("cambios") or [])
        if risky:
            text = f"{count(risky, 'proyecto está', 'proyectos están')} en riesgo o con atención"
            text = text[0].upper() + text[1:]
        else:
            text = "Ningún proyecto está en riesgo"
        if changed:
            text += (
                f", y {count(changed, 'cambió', 'cambiaron', pron=True)} desde el último resumen"
            )
        lines.append(text + ".")

    s = content.get("seguimiento") or {}
    if s.get("ok"):
        totals = s.get("totales") or {}
        missing, doubtful = totals.get("sin_tarea") or 0, totals.get("dudoso") or 0
        if missing:
            text = f"Hay {count(missing, 'compromiso', 'compromisos')} de reuniones sin tarea"
            if doubtful:
                text += f", y {words(doubtful)} dudoso{'' if doubtful == 1 else 's'}"
            lines.append(text + ".")
        else:
            lines.append("Todos los compromisos de reuniones tienen tarea.")

    e = content.get("estrategia") or {}
    if e.get("ok"):
        parts = []
        if e.get("agenda_total"):
            parts.append(
                f"{count(e['agenda_total'], 'sugerencia', 'sugerencias', fem=True)} para tu agenda"
            )
        if e.get("radar_total"):
            parts.append(
                f"{count(e['radar_total'], 'proyecto que se está', 'proyectos que se están')} "
                "desviando"
            )
        if parts:
            lines.append(f"Además, tengo {_join(parts)}.")

    w = content.get("semana") or {}
    if w.get("ok"):
        p = w.get("proyectos") or {}
        up, down = p.get("avanzaron_total") or 0, p.get("se_atrasaron_total") or 0
        lines.append(
            f"Es día de revisión semanal: {count(up, 'proyecto avanzó', 'proyectos avanzaron')} "
            f"y {count(down, 'se atrasó', 'se atrasaron', pron=True)}."
        )

    lines.append("El detalle está en pantalla.")
    return " ".join(lines)
