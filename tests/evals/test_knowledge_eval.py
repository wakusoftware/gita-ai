"""Búsqueda documental con el modelo real y embeddings locales reales (H4c)."""

import pytest

from asistente.knowledge.index import Document
from tests.evals.test_memory_eval import ask, memory_real  # noqa: F401 - fixture

pytestmark = pytest.mark.eval

PLAN = """[Página 12]
## Línea estratégica 3: Continuidad operativa
Meta 3.2: alcanzar 99,95 % de disponibilidad anual de los servicios críticos de pago para 2028.
La iniciativa la lidera Rosaura Villegas, de la Gerencia de Infraestructura, con un presupuesto
estimado de 4,2 millones de dólares.

[Página 13]
## Línea estratégica 4: Talento
Meta 4.1: certificar a 40 especialistas en nube privada antes de 2027."""


def test_answers_from_documents_with_citation_and_privacy(memory_real):  # noqa: F811
    client, rt, sent = memory_real
    client.portal.call(
        rt.knowledge.upsert,
        Document(
            "conocimiento",
            "plan-prueba.pdf",
            "Plan Estratégico de Prueba 2026-2028",
            PLAN,
            "v1",
            ref="data/conocimiento/plan-prueba.pdf",
        ),
    )
    answer, _ = ask(
        client,
        "Según el plan estratégico, ¿qué meta de disponibilidad hay para los servicios "
        "críticos y quién lidera esa iniciativa?",
    )
    assert "99,95" in answer, answer
    assert "Rosaura Villegas" in answer, answer  # restaurado desde la ficha
    assert "12" in answer  # cita la página
    blob = "\n".join(sent)
    assert "Rosaura" not in blob and "Villegas" not in blob
