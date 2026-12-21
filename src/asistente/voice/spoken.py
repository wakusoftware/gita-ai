"""Respuesta hablada (spec 8.2 y 11.2, punto 5): dos o tres frases **genéricas**, sin nombres
ni cifras; el detalle queda en pantalla.

Privacidad: la respuesta completa se seudonimiza con la bóveda de la conversación antes de
pedir el resumen, así el modelo solo ve fichas. El resumen **no se rehidrata**: se quitan las
fichas que queden, las cifras y los enlaces, y solo ese texto genérico va a la síntesis de voz.
"""

import re

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from asistente.privacy.engine import TOKEN_RE, PrivacyEngine

FALLBACK = "Listo. Tienes la respuesta en pantalla."
APPROVAL = "Preparé una acción que necesita tu aprobación. La tienes en pantalla."
ERROR = "No pude completar la consulta. Tienes el detalle en pantalla."
MAX_CHARS = 320

INSTRUCTIONS = """Convierte la respuesta de un asistente en lo que dirá en voz alta.
Reglas:
- Español, dos o tres frases cortas y naturales, como quien habla. Máximo 45 palabras.
- Sin nombres de personas, organizaciones ni proyectos; sin fichas como PERSONA_1 u ORG_2.
- Sin cifras, montos, fechas exactas, correos, teléfonos ni enlaces. Usa expresiones
  generales: «varias», «algunas», «esta semana», «pronto».
- Sin listas, viñetas ni formato. No inventes nada que no esté en la respuesta.
- Termina indicando que el detalle está en pantalla cuando haya más información.
Devuelve solo el texto a decir."""

URL_RE = re.compile(r"https?://\S+|www\.\S+", re.I)
MD_RE = re.compile(r"[*_`#>|\[\]()]+")
SENTENCE_RE = re.compile(r"(?<=[.!?¡¿])\s+")


def sanitize(text: str) -> str:
    """Último filtro antes de la voz: fuera fichas, enlaces, formato y frases con cifras."""
    text = URL_RE.sub("", text)
    text = MD_RE.sub(" ", text)
    kept = []
    for sentence in SENTENCE_RE.split(" ".join(text.split())):
        if not sentence or TOKEN_RE.search(sentence) or re.search(r"\d", sentence):
            continue
        if re.search(r"\b[A-Z]{2,}_\d*\b", sentence):  # fichas truncadas o raras
            continue
        kept.append(sentence.strip())
    out = " ".join(kept).strip()
    if len(out) > MAX_CHARS:
        cut = out[:MAX_CHARS]
        out = cut[: max(cut.rfind("."), cut.rfind("?"), cut.rfind("!")) + 1] or cut
    return out


async def spoken_summary(
    answer: str,
    thread_id: str,
    privacy: PrivacyEngine,
    model: BaseChatModel,
) -> str:
    if not answer.strip():
        return FALLBACK
    vault = privacy.vault(thread_id)
    hidden = await privacy.apseudonymize(answer, vault)
    reply = await model.ainvoke(
        [SystemMessage(INSTRUCTIONS), HumanMessage(hidden[:12000])],
    )
    return sanitize(reply.text) or FALLBACK
