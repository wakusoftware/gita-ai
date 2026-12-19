"""Memoria del usuario (7.6, D14): recuerdos con búsqueda semántica sobre el store de LangGraph.

Cada recuerdo lleva texto, tipo, estado (`activa` | `pendiente`), fuente, conversación de
origen y fechas. Solo los activos se usan como contexto; los pendientes esperan aprobación
del usuario (los que mencionan a terceros o salen de contenido leído, contra contaminación).
"""

import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

NAMESPACE = ("memoria", "usuario")
TYPES = ("preferencia", "dato_personal", "forma_de_trabajo", "decision", "persona", "proyecto")
# Umbrales medidos con Qwen3-Embedding-0.6B (2026-12-19): el mismo texto da ~0.82 (la
# consulta lleva instrucción y el documento no), una paráfrasis ~0.81, una contradicción ~0.67;
# un recuerdo relevante para una pregunta 0.66-0.73 y uno sin relación ≤ 0.46.
DUPLICATE_SCORE = 0.78  # más parecido que esto: se actualiza el recuerdo existente
MIN_SCORE = 0.55  # menos parecido que esto: no se considera relevante


@dataclass
class Memory:
    id: str
    texto: str
    tipo: str
    estado: str  # activa | pendiente
    fuente: str  # usuario | contenido | explicito
    hilo: str | None
    creado: str
    actualizado: str
    motivo: str | None = None  # por qué espera aprobación
    score: float | None = None

    @classmethod
    def from_item(cls, item: Any) -> "Memory":
        v = item.value
        return cls(
            id=item.key,
            texto=v["texto"],
            tipo=v.get("tipo", "preferencia"),
            estado=v.get("estado", "activa"),
            fuente=v.get("fuente", "usuario"),
            hilo=v.get("hilo"),
            creado=v.get("creado", ""),
            actualizado=v.get("actualizado", ""),
            motivo=v.get("motivo"),
            score=getattr(item, "score", None),
        )

    def value(self) -> dict:
        data = asdict(self)
        data.pop("id")
        data.pop("score")
        return data


def _fold(text: str) -> str:
    return " ".join(text.lower().split()).rstrip(".")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class MemoryBank:
    def __init__(self, store):
        self.store = store

    async def add(
        self,
        texto: str,
        tipo: str,
        estado: str,
        fuente: str,
        hilo: str | None = None,
        motivo: str | None = None,
        replaces: str | None = None,
    ) -> Memory:
        texto = " ".join(texto.split())
        tipo = tipo if tipo in TYPES else "preferencia"
        existing = await self.get(replaces) if replaces else await self._duplicate(texto)
        now = _now()
        if existing:
            # Actualizar el recuerdo existente: nunca se "activa" algo pendiente por esta vía.
            mem = existing
            mem.texto, mem.tipo, mem.actualizado = texto, tipo, now
            if existing.estado == "activa" and estado == "pendiente":
                mem.estado, mem.motivo = "pendiente", motivo
        else:
            mem = Memory(str(uuid.uuid4()), texto, tipo, estado, fuente, hilo, now, now, motivo)
        await self.store.aput(NAMESPACE, mem.id, mem.value())
        return mem

    async def _duplicate(self, texto: str) -> Memory | None:
        hits = await self.store.asearch(NAMESPACE, query=texto, limit=3)
        for h in hits:
            if _fold(h.value["texto"]) == _fold(texto) or (h.score or 0) >= DUPLICATE_SCORE:
                return Memory.from_item(h)
        return None

    async def get(self, memory_id: str) -> Memory | None:
        item = await self.store.aget(NAMESPACE, memory_id)
        return Memory.from_item(item) if item else None

    async def search(
        self, query: str, limit: int = 5, estado: str | None = "activa"
    ) -> list[Memory]:
        hits = await self.store.asearch(
            NAMESPACE, query=query, limit=limit, filter={"estado": estado} if estado else None
        )
        return [Memory.from_item(h) for h in hits if (h.score or 0) >= MIN_SCORE]

    async def similar(self, query: str, limit: int = 8) -> list[Memory]:
        """Activos y pendientes parecidos (para que el extractor no duplique)."""
        hits = await self.store.asearch(NAMESPACE, query=query, limit=limit)
        return [Memory.from_item(h) for h in hits if (h.score or 0) >= MIN_SCORE]

    async def list(self, estado: str | None = None, limit: int = 500) -> list[Memory]:
        items = await self.store.asearch(
            NAMESPACE, limit=limit, filter={"estado": estado} if estado else None
        )
        out = [Memory.from_item(i) for i in items]
        return sorted(out, key=lambda m: m.actualizado, reverse=True)

    async def update(self, memory_id: str, texto: str, tipo: str | None = None) -> Memory | None:
        mem = await self.get(memory_id)
        if not mem:
            return None
        mem.texto, mem.actualizado = " ".join(texto.split()), _now()
        if tipo in TYPES:
            mem.tipo = tipo
        await self.store.aput(NAMESPACE, mem.id, mem.value())
        return mem

    async def approve(self, memory_id: str) -> Memory | None:
        mem = await self.get(memory_id)
        if not mem:
            return None
        mem.estado, mem.motivo, mem.actualizado = "activa", None, _now()
        await self.store.aput(NAMESPACE, mem.id, mem.value())
        return mem

    async def delete(self, memory_id: str) -> bool:
        if not await self.get(memory_id):
            return False
        await self.store.adelete(NAMESPACE, memory_id)
        return True
