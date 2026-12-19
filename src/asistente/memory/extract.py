"""Extracción de recuerdos al final de cada turno (7.6), en segundo plano.

El modelo rápido propone hechos duraderos a partir del último intercambio. Todo lo que ve
pasa por la seudonimización (11.2). La decisión de guardar sin preguntar es determinista:
- solo si la fuente es el propio usuario y el texto no menciona a terceros;
- "menciona a terceros" = la propuesta contiene una ficha PERSONA/ORG/INTERNO (el
  detector local la marcó), sin contar al propio usuario (USUARIO).
Lo demás queda `pendiente` hasta que el usuario lo apruebe (protección contra contaminación).
"""

import asyncio
import json
import logging
import re

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from asistente.memory.bank import TYPES, MemoryBank
from asistente.privacy.engine import TOKEN_RE, PrivacyEngine, Vault

log = logging.getLogger(__name__)

THIRD_PARTY = re.compile(r"\b(?:PERSONA|ORG|INTERNO)_\d+\b")
MAX_CHARS = 4000

PROMPT = """Eres el módulo de memoria de un asistente ejecutivo. Del último intercambio, extrae
SOLO hechos duraderos que convenga recordar en conversaciones futuras:
- preferencias del usuario (cómo quiere las respuestas, horarios, formatos);
- datos personales del usuario y su forma de trabajar;
- decisiones que el usuario tomó;
- personas de su entorno y su rol; proyectos y su contexto estable.
NO extraigas: lo efímero (la agenda de hoy, el estado actual de una tarea, el contenido puntual
de un correo), preguntas, saludos, ni lo que ya está en los recuerdos existentes (salvo que lo
corrija: entonces indica su id en "reemplaza").
Escribe cada recuerdo como una frase breve en tercera persona sobre el usuario ("Prefiere…",
"Su asistente es…"). Copia las fichas (USUARIO, PERSONA_1, ORG_2…) tal cual.
"fuente": "usuario" si sale del mensaje del usuario; "contenido" si sale de correos, tareas,
documentos o resultados de herramientas.
Responde SOLO con JSON:
{"recuerdos": [{"texto": "...", "tipo": "<tipo>", "fuente": "usuario|contenido",
"reemplaza": null}]}. Si no hay nada: {"recuerdos": []}.
Tipos: """ + ", ".join(TYPES)


def last_exchange(messages: list) -> tuple[str, str, list[str]]:
    """Último mensaje del usuario, respuesta final y herramientas usadas en el turno."""
    user, answer, tools = "", "", []
    for msg in reversed(messages):
        if isinstance(msg, AIMessage) and not answer and msg.text and not msg.tool_calls:
            answer = msg.text
        elif isinstance(msg, ToolMessage):
            tools.append(msg.name or "")
        elif isinstance(msg, HumanMessage):
            user = msg.text
            break
    return user, answer, tools


def _json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return {}
    try:
        return json.loads(m.group(0))
    except ValueError:
        return {}


async def mentions_third_party(privacy: PrivacyEngine, text: str) -> bool:
    """¿El texto (en claro) nombra personas, organizaciones o nombres internos ajenos?"""
    if not privacy.enabled:
        return any(not TOKEN_RE.fullmatch(v) for v, _ in privacy.spacy.detect_sync(text))
    vault = Vault(privacy.config)  # bóveda descartable: solo interesa qué se detecta
    await privacy.aregister([text], vault)
    return bool(THIRD_PARTY.search(privacy.pseudonymize(text, vault, ner=False)))


class MemoryExtractor:
    def __init__(self, bank: MemoryBank, model: BaseChatModel, privacy: PrivacyEngine):
        self.bank = bank
        self.model = model  # modelo rápido SIN envolver: la seudonimización se hace aquí
        self.privacy = privacy
        self._tasks: set[asyncio.Task] = set()

    def schedule(self, thread_id: str, messages: list) -> None:
        task = asyncio.create_task(self._safe(thread_id, messages))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        """Espera las extracciones en curso (pruebas y apagado)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def _safe(self, thread_id: str, messages: list) -> None:
        try:
            await self.extract(thread_id, messages)
        except Exception:  # noqa: BLE001 - la memoria nunca debe romper el chat
            log.exception("Falló la extracción de recuerdos")

    async def extract(self, thread_id: str, messages: list) -> list:
        user, answer, tools = last_exchange(messages)
        if len(user.strip()) < 8:
            return []
        existing = await self.bank.similar(user + "\n" + answer[:500])
        known = "\n".join(f"- [{m.id}] {m.texto}" for m in existing) or "(ninguno)"
        text = (
            f"Mensaje del usuario:\n{user[:MAX_CHARS]}\n\n"
            f"Respuesta del asistente:\n{answer[:MAX_CHARS]}\n\n"
            f"Herramientas usadas: {', '.join(tools) or 'ninguna'}\n\n"
            f"Recuerdos existentes:\n{known}"
        )
        vault = self.privacy.vault(thread_id)
        await self.privacy.aregister([text], vault)
        hidden = self.privacy.pseudonymize(text, vault, ner=False)
        reply = await self.model.ainvoke([("system", PROMPT), ("user", hidden)])
        proposals = _json(reply.text).get("recuerdos") or []
        ids = {m.id for m in existing}
        saved = []
        for p in proposals:
            raw = str(p.get("texto") or "").strip()
            if len(raw) < 5:
                continue
            third = bool(THIRD_PARTY.search(raw)) if self.privacy.enabled else None
            texto = vault.rehydrate(raw)
            if third is None:
                third = await mentions_third_party(self.privacy, texto)
            fuente = "usuario" if p.get("fuente") == "usuario" else "contenido"
            if fuente == "usuario" and not third:
                estado, motivo = "activa", None
            else:
                estado = "pendiente"
                motivo = "menciona a terceros" if third else "sale de contenido leído"
            replaces = p.get("reemplaza") if p.get("reemplaza") in ids else None
            saved.append(
                await self.bank.add(
                    texto, str(p.get("tipo")), estado, fuente, thread_id, motivo, replaces
                )
            )
        return saved
