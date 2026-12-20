"""Reuniones de Plaud con el modelo real (H5): CU-04 resumir y CU-07 compromisos."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from asistente.meetings.plaud import parse_summary
from asistente.meetings.store import Meeting
from tests.evals.test_memory_eval import ask, memory_real  # noqa: F401 - fixture
from tests.fakes.fake_plaud import SUMMARY_ES

pytestmark = pytest.mark.eval


def test_summarizes_meeting_with_commitments_and_privacy(memory_real):  # noqa: F811
    client, rt, sent = memory_real
    # "Ayer" en la zona del usuario (en UTC puede ser otro día).
    local = datetime.now(ZoneInfo(rt.settings.timezone)) - timedelta(days=1)
    start = local.replace(hour=10, minute=0, second=0, microsecond=0).astimezone(UTC)
    parsed = parse_summary(SUMMARY_ES)
    meeting = Meeting(
        plaud_id="of_eval",
        titulo="Revisión de la propuesta de firewall",
        inicio=start.isoformat(timespec="seconds"),
        fin=(start + timedelta(minutes=50)).isoformat(timespec="seconds"),
        duracion_min=50,
        resumen=SUMMARY_ES,
        evento={
            "titulo": "Proveedor firewall",
            "asistentes": ["Rosaura Villegas", "Ana Pérez"],
            "calendarios": ["Personal"],
        },
        version="1",
        **parsed,
    )
    client.portal.call(rt.meetings.save, meeting)
    answer, _ = ask(
        client,
        "Resume la reunión de ayer sobre el firewall: ¿qué compromisos quedaron y quién asistió?",
    )
    assert "matriz de riesgos" in answer.lower(), answer
    assert "Rosaura Villegas" in answer, answer  # restaurado desde la ficha
    assert "Ana Pérez" in answer, answer  # invitada del evento aunque Plaud no la detectó
    blob = "\n".join(sent)
    assert "Rosaura" not in blob and "Villegas" not in blob
