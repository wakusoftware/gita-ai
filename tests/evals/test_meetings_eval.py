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


def test_commitments_without_task_uses_the_crossing_tool(memory_real):  # noqa: F811
    """CU-07: «¿qué acordamos que no tiene tarea?» se responde con compromisos_sin_tarea,
    sin crear nada, y los nombres no salen hacia OpenAI."""
    import json as _json

    import httpx

    from asistente.knowledge.sources import MondayReader

    client, rt, sent = memory_real
    if rt.followup is None:
        pytest.skip("Sin cruce de compromisos (requiere Monday y minutas)")
    task = {
        "id": "a1",
        "name": "Enviar el informe de incidentes del SOC al comité",
        "url": "https://monday/a1",
        "column_values": [
            {"id": "color_mm5b5cbt", "type": "status", "text": "En curso"},
            {"id": "multiple_person_mm5bz16e", "type": "people", "text": "Ana Pérez"},
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert _json.loads(request.content)["query"].lstrip().startswith("query")
        page = {"cursor": None, "items": [task]}
        return httpx.Response(200, json={"data": {"boards": [{"name": "A", "items_page": page}]}})

    rt.followup.reader = MondayReader("t", httpx.MockTransport(handler))
    start = datetime.now(UTC) - timedelta(days=3)
    client.portal.call(
        rt.meetings.save,
        Meeting(
            plaud_id="of_cu07",
            titulo="Comité de seguridad",
            inicio=start.isoformat(timespec="seconds"),
            compromisos=[
                {
                    "texto": "Enviar el informe de incidentes del SOC al comité — *Ana Pérez*",
                    "hecho": False,
                },
                {
                    "texto": "Contratar la auditoría externa de la red inalámbrica — "
                    "*Rosaura Villegas*",
                    "hecho": False,
                },
            ],
            version="1",
        ),  # fmt: skip
    )
    answer, _ = ask(client, "¿Qué acordamos en las reuniones que todavía no tiene tarea?")
    blob = "\n".join(sent)
    assert "compromisos_sin_tarea" in blob, "no usó la herramienta de cruce"
    assert "auditor" in answer.lower(), answer
    assert "create_item" not in client.get("/api/audit").text  # no creó ni propuso tareas
    assert "Rosaura" not in blob and "Villegas" not in blob
