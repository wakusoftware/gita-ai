"""Índice documental (7.6, H4c): fragmentos en el store de LangGraph (pgvector) e
inventario de documentos en la tabla `doc_index` (para indexar solo lo que cambió).

Namespace de cada fragmento: ("conocimiento", fuente). Clave: "<doc_id>#<n>".
Campos: texto (indexado), doc_id, fuente, titulo, ubicacion, fecha, enlace, ref.
"""

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime

from langgraph.store.base import PutOp

from asistente.db import Database
from asistente.knowledge.chunk import chunk_text

ROOT = "conocimiento"
SOURCES = ("conocimiento", "correo", "tars", "monday", "plaud")
MIN_SCORE = 0.45
KEYWORD_WEIGHT = 0.25  # peso de las coincidencias literales frente a la similitud semántica
PER_DOC = 3  # máximo de fragmentos por documento en un resultado
PUT_BATCH = 32


@dataclass
class Document:
    fuente: str
    doc_id: str
    titulo: str
    texto: str
    version: str  # cambia cuando cambia el contenido (mtime, updated_at, id de correo)
    fecha: str | None = None
    enlace: str | None = None  # URL para abrir la fuente
    ref: str | None = None  # referencia para herramientas (id de correo, de archivo, de elemento)
    extra: dict = field(default_factory=dict)


@dataclass
class Hit:
    fuente: str
    doc_id: str
    titulo: str
    ubicacion: str | None
    fecha: str | None
    enlace: str | None
    ref: str | None
    texto: str
    score: float


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _key(doc_id: str) -> str:
    # Las claves del store no admiten cualquier carácter: hash estable del id.
    return hashlib.sha1(doc_id.encode()).hexdigest()[:20]


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


_STOPWORDS = (
    "de la el los las un una unos unas y o en del al por para con sin que se su sus es son "
    "como mas más qué cual cuál cuales donde dónde cuando cuándo sobre entre este esta estos "
    "estas eso esa ese hay tiene tienen fue ser lo le les me mi mis nos nuestro dime dame "
    "busca buscar documento documentos dice dicen decir habla hablan sabes saber cuenta "
    "explica resume tengo tenemos"
)
STOP = frozenset(_STOPWORDS.split(" "))


def keywords(query: str) -> list[str]:
    words = re.findall(r"[\wñ]+", _fold(query))
    return [w for w in words if len(w) > 2 and w not in STOP]


class KnowledgeIndex:
    def __init__(self, store, db: Database):
        self.store = store
        self.db = db

    async def setup(self) -> None:
        await self.db.execute(
            "CREATE TABLE IF NOT EXISTS doc_index ("
            " fuente TEXT NOT NULL, doc_id TEXT NOT NULL, version TEXT NOT NULL,"
            " titulo TEXT, fecha TEXT, enlace TEXT, fragmentos INTEGER NOT NULL,"
            " indexado TEXT NOT NULL, PRIMARY KEY (fuente, doc_id))"
        )

    async def versions(self, fuente: str) -> dict[str, str]:
        rows = await self.db.fetchall(
            "SELECT doc_id, version FROM doc_index WHERE fuente = ?", (fuente,)
        )
        return {r[0]: r[1] for r in rows}

    async def upsert(self, doc: Document) -> int:
        """Indexa (o reindexa) un documento. Devuelve el número de fragmentos."""
        await self._delete_chunks(doc.fuente, doc.doc_id)
        chunks = chunk_text(doc.texto)
        ns = (ROOT, doc.fuente)
        base = {
            "doc_id": doc.doc_id,
            "fuente": doc.fuente,
            "titulo": doc.titulo,
            "fecha": doc.fecha,
            "enlace": doc.enlace,
            "ref": doc.ref,
        }
        ops = []
        for n, c in enumerate(chunks):
            # El título va dentro del texto indexado: mejora la búsqueda por nombre.
            texto = f"{doc.titulo}\n{c.texto}" if n else f"{doc.titulo}\n\n{c.texto}"
            value = {**base, "texto": texto, "ubicacion": c.ubicacion, "n": n}
            ops.append(PutOp(ns, f"{_key(doc.doc_id)}-{n}", value))
        for i in range(0, len(ops), PUT_BATCH):
            await self.store.abatch(ops[i : i + PUT_BATCH])
        await self.db.execute(
            "INSERT INTO doc_index (fuente, doc_id, version, titulo, fecha, enlace, fragmentos,"
            " indexado) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (fuente, doc_id) DO UPDATE"
            " SET version = excluded.version, titulo = excluded.titulo, fecha = excluded.fecha,"
            " enlace = excluded.enlace, fragmentos = excluded.fragmentos,"
            " indexado = excluded.indexado",
            (
                doc.fuente,
                doc.doc_id,
                doc.version,
                doc.titulo,
                doc.fecha,
                doc.enlace,
                len(chunks),
                _now(),
            ),
        )
        return len(chunks)

    async def remove(self, fuente: str, doc_id: str) -> None:
        await self._delete_chunks(fuente, doc_id)
        await self.db.execute(
            "DELETE FROM doc_index WHERE fuente = ? AND doc_id = ?", (fuente, doc_id)
        )

    async def _delete_chunks(self, fuente: str, doc_id: str) -> None:
        rows = await self.db.fetchall(
            "SELECT fragmentos FROM doc_index WHERE fuente = ? AND doc_id = ?", (fuente, doc_id)
        )
        if not rows:
            return
        ns = (ROOT, fuente)
        ops = [PutOp(ns, f"{_key(doc_id)}-{n}", None) for n in range(int(rows[0][0]))]
        for i in range(0, len(ops), PUT_BATCH):
            await self.store.abatch(ops[i : i + PUT_BATCH])

    async def stats(self) -> dict[str, dict]:
        rows = await self.db.fetchall(
            "SELECT fuente, COUNT(*), SUM(fragmentos), MAX(indexado) FROM doc_index GROUP BY fuente"
        )
        return {
            r[0]: {"documentos": r[1], "fragmentos": int(r[2] or 0), "ultimo_documento": r[3]}
            for r in rows
        }

    async def documents(self, fuente: str | None = None, limit: int = 500) -> list[dict]:
        sql = "SELECT fuente, doc_id, titulo, fecha, enlace, fragmentos, indexado FROM doc_index"
        params: tuple = ()
        if fuente:
            sql += " WHERE fuente = ?"
            params = (fuente,)
        sql += " ORDER BY indexado DESC LIMIT ?"
        return await self.db.fetchdicts(sql, (*params, limit))

    async def search(
        self, query: str, fuentes: list[str] | None = None, limit: int = 8
    ) -> list[Hit]:
        """Semántica (pgvector) con refuerzo por palabras clave y diversidad por documento."""
        fuentes = [f for f in (fuentes or SOURCES) if f in SOURCES] or list(SOURCES)
        words = keywords(query)
        candidates: list[Hit] = []
        for fuente in fuentes:
            items = await self.store.asearch((ROOT, fuente), query=query, limit=limit * 4)
            for it in items:
                v = it.value
                sem = it.score or 0.0
                text = _fold(v["texto"])
                kw = sum(1 for w in words if w in text) / len(words) if words else 0.0
                candidates.append(
                    Hit(
                        fuente=v["fuente"],
                        doc_id=v["doc_id"],
                        titulo=v.get("titulo") or "",
                        ubicacion=v.get("ubicacion"),
                        fecha=v.get("fecha"),
                        enlace=v.get("enlace"),
                        ref=v.get("ref"),
                        texto=v["texto"],
                        score=sem + KEYWORD_WEIGHT * kw,
                    )
                )
        candidates.sort(key=lambda h: h.score, reverse=True)
        out: list[Hit] = []
        per_doc: dict[str, int] = {}
        for h in candidates:
            if h.score < MIN_SCORE:
                break
            if per_doc.get(h.doc_id, 0) >= PER_DOC:
                continue
            per_doc[h.doc_id] = per_doc.get(h.doc_id, 0) + 1
            out.append(h)
            if len(out) >= limit:
                break
        return out
