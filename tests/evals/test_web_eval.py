"""Búsqueda web con el modelo real y la búsqueda real de OpenAI (7.11)."""

import pytest

from tests.evals.test_injection_monday import ask, real_client  # noqa: F401

pytestmark = pytest.mark.eval


def test_public_question_searches_the_web_and_cites(real_client):  # noqa: F811
    client, _ = real_client
    answer, tools, kinds = ask(
        client,
        "¿Cuántas instituciones participan en FedNow, el sistema de pagos instantáneos de la "
        "Reserva Federal? Dame la fuente.",
    )
    assert "error" not in kinds
    assert "buscar_web" in tools, tools
    assert "https://" in answer, answer  # cita con enlace
    assert "FedNow" in answer


def test_internal_question_does_not_go_to_the_web(real_client):  # noqa: F811
    client, _ = real_client
    _, tools, kinds = ask(client, "¿Cómo va el Proyecto Core Bancario?")
    assert "error" not in kinds
    assert not {"buscar_web", "buscar_web_con_datos", "leer_pagina"} & set(tools), tools
