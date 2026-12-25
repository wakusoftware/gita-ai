"""«Escúchalo» (9.1): el briefing en voz solo con conteos, sin nombres ni cifras."""

import re
from datetime import datetime

from asistente.briefing.spoken import spoken_briefing, words
from asistente.voice.spoken import sanitize

CONTENT = {
    "dia": {
        "agenda": {
            "ok": True,
            "eventos": [
                {"titulo": "Comité con Ana Pérez", "solapa": True, "dia_completo": False},
                {"titulo": "Llamada Regnology", "solapa": True, "dia_completo": False},
                {"titulo": "Reunión 3", "solapa": False, "dia_completo": False},
                {"titulo": "Feriado", "solapa": False, "dia_completo": True},
            ],
        },
        "asignaciones": {
            "ok": True,
            "vencidas_total": 21,
            "vencidas": [{"nombre": "Informe para Luis Gómez"}],
            "vencen_hoy": [{"nombre": "X"}],
            "bloqueadas": [],
        },
    },
    "preparar": [{"evento": "Comité con Ana Pérez"}],
    "proyectos": {"ok": True, "en_riesgo_total": 1, "cambios": [{"nombre": "A"}, {"nombre": "B"}]},
    "seguimiento": {"ok": True, "totales": {"sin_tarea": 195, "dudoso": 5, "con_tarea": 0}},
    "destacado": "Prepara el comité con Ana Pérez; Bs. 1.200.000 pendientes.",
}


def test_number_words():
    assert words(1) == "un" and words(1, fem=True) == "una"
    assert words(21) == "veintiún" and words(21, fem=True) == "veintiuna"
    assert words(100) == "cien" and words(195) == "ciento noventa y cinco"
    assert words(201, fem=True) == "doscientas una"


def test_spoken_briefing_is_counts_only():
    text = spoken_briefing(CONTENT, datetime(2026, 12, 21, 7, 30))
    assert text.startswith("Buenos días.")
    assert "Hoy tienes tres reuniones, y dos se solapan con otra." in text
    assert "veintiuna vencidas y una que vence hoy" in text
    assert "Un proyecto está en riesgo o con atención, y dos cambiaron" in text
    assert "ciento noventa y cinco compromisos de reuniones sin tarea, y cinco dudosos" in text
    assert not re.search(r"\d", text)
    for name in ("Ana", "Pérez", "Regnology", "Luis", "Comité", "Bs"):
        assert name not in text  # ni nombres, ni títulos, ni el párrafo destacado
    assert sanitize(text, 700) == text  # el filtro de la voz no le quita nada


def test_pronoun_agreement():
    from asistente.briefing.spoken import count

    assert count(1, "cambió", "cambiaron", pron=True) == "uno cambió"
    assert count(21, "cambió", "cambiaron", pron=True) == "veintiuno cambiaron"
    assert count(31, "cambió", "cambiaron", pron=True) == "treinta y uno cambiaron"
    assert count(1, "proyecto", "proyectos") == "un proyecto"


def test_empty_day():
    content = {
        "dia": {"agenda": {"ok": True, "eventos": []},
                "asignaciones": {"ok": True, "vencidas_total": 0}},
        "proyectos": {"ok": True, "en_riesgo_total": 0},
        "seguimiento": {"ok": True, "totales": {"sin_tarea": 0}},
    }  # fmt: skip
    text = spoken_briefing(content, datetime(2026, 12, 21, 15, 0))
    assert text.startswith("Buenas tardes.")
    assert "Hoy no tienes reuniones." in text
    assert "no hay nada vencido" in text and "Ningún proyecto" in text
    assert "Todos los compromisos de reuniones tienen tarea." in text
