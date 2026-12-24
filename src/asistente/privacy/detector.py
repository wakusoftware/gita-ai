"""Detectores de entidades para la seudonimización (11.2, D18).

El detector solo **encuentra** valores sensibles (nombres de personas, organizaciones,
nombres internos, montos en palabras). El reemplazo por fichas y la restauración siguen
siendo deterministas (`Vault`), así el modelo local nunca reescribe datos.

- `QwenDetector`: modelo local Qwen en llama.cpp (llama-server nativo en la Mac, con Metal).
  Salida JSON forzada por gramática; cada entidad debe aparecer literalmente en el texto.
  Caché por texto (el historial se reenvía en cada turno). Si falla, respaldo con spaCy.
- `SpacyDetector`: NER de spaCy en español (respaldo, y detector si no hay Qwen).
"""

import asyncio
import hashlib
import json
import logging
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Protocol

import httpx

log = logging.getLogger(__name__)

ENTITY_KINDS = ("PERSONA", "ORG", "INTERNO", "MONTO")
Entity = tuple[str, str]  # (valor tal como aparece, tipo)


class Detector(Protocol):
    name: str

    async def detect(self, text: str) -> list[Entity]: ...

    def status(self) -> dict[str, Any]: ...


@lru_cache(maxsize=1)
def nlp():
    import spacy

    return spacy.load("es_core_news_md", disable=["parser", "lemmatizer"])


class SpacyDetector:
    name = "spacy"

    def detect_sync(self, text: str) -> list[Entity]:
        out: list[Entity] = []
        for ent in nlp()(text).ents:
            kind = {"PER": "PERSONA", "ORG": "ORG", "MISC": "ORG"}.get(ent.label_)
            if not kind:
                continue
            # spaCy marca como MISC palabras comunes con mayúscula ("Avance"): de MISC solo
            # se aceptan nombres de varias palabras o siglas.
            if ent.label_ == "MISC" and len(ent) == 1 and not ent.text.isupper():
                continue
            out.append((ent.text, kind))
        return out

    async def detect(self, text: str) -> list[Entity]:
        return self.detect_sync(text)

    def status(self) -> dict[str, Any]:
        return {"detector": "spacy", "model": "es_core_news_md", "ok": True, "degraded": False}


# --- Qwen local ----------------------------------------------------------------------

PROMPT = """Eres un detector de datos sensibles en textos en español de un banco central.
Devuelve SOLO las entidades que aparecen en el texto, copiadas exactamente como están escritas
y cada una una sola vez (sin repetir):
- PERSONA: nombres y apellidos de personas, también un nombre o apellido suelto, en firmas,
  encabezados de correo (De:, Para:) o dentro de preguntas.
- ORG: instituciones, empresas, bancos, proveedores, organismos, ministerios, gerencias con
  nombre propio (completo: "Tecnologías del Norte", "Banco de Caracas"). Incluye marcas y
  fabricantes de tecnología aunque sean muy conocidos (de software, redes, seguridad, nube).
- INTERNO: nombres propios de sistemas, plataformas, proyectos o iniciativas internas.
- MONTO: cantidades de dinero escritas en palabras ("dos millones de bolívares").
No incluyas: fichas en MAYÚSCULAS con número (PERSONA_1, ORG_2, USUARIO), correos, teléfonos,
números de documento, fechas, cargos genéricos ("el gerente"), palabras comunes con mayúscula
al inicio de oración, ni estas palabras permitidas: {allow}.
Si no hay ninguna, devuelve una lista vacía."""

EXAMPLES: list[tuple[str, list[tuple[str, str]]]] = [
    (
        "Hola Teresa, la reunión con Estratek sobre el proyecto Atalaya quedó para el jueves. "
        "El monto aprobado es de tres millones de bolívares. Saludos, Pedro Gómez (Gerencia de "
        "Seguridad). Revisa PERSONA_2 en Monday.",
        [
            ("Teresa", "PERSONA"),
            ("Estratek", "ORG"),
            ("Atalaya", "INTERNO"),
            ("tres millones de bolívares", "MONTO"),
            ("Pedro Gómez", "PERSONA"),
            ("Gerencia de Seguridad", "ORG"),
        ],
    ),
    (
        "Asunto: Renovación de equipos\nDe: Alicia Benítez\nPara: soporte técnico\n"
        "La empresa Redes del Sur C.A. enviará la oferta. ¿Ya respondió Ramón?",
        [
            ("Alicia Benítez", "PERSONA"),
            ("Redes del Sur C.A.", "ORG"),
            ("Ramón", "PERSONA"),
        ],
    ),
    (
        "Presupuesto 2027\nMarcos <CORREO_3>\nCORREO_USUARIO_1\nEn curso\n"
        "Hola, te envío la propuesta de Inversiones Lara.",
        [("Marcos", "PERSONA"), ("Inversiones Lara", "ORG")],
    ),
    ("Dame las tareas pendientes de la Fase de cierre en el tablero de Asignaciones.", []),
]


# Salida compacta (una lista por tipo): generar es lo lento del modelo local, cada token cuenta.
KEYS = {"PERSONA": "personas", "ORG": "organizaciones", "INTERNO": "internos", "MONTO": "montos"}


def _example_out(entities: list[tuple[str, str]]) -> str:
    out: dict[str, list[str]] = {key: [] for key in KEYS.values()}
    for text, kind in entities:
        out[KEYS[kind]].append(text)
    return json.dumps(out, ensure_ascii=False)


_LIST = {"type": "array", "items": {"type": "string", "minLength": 2, "maxLength": 120}}
SCHEMA = {
    "type": "object",
    "properties": {key: _LIST for key in KEYS.values()},
    "required": list(KEYS.values()),
}


@dataclass
class QwenConfig:
    url: str = "http://127.0.0.1:8790"
    api_key: str | None = None
    model: str = "qwen"
    timeout_s: float = 30.0
    chunk_chars: int = 3000
    parallel: int = 4
    cache_size: int = 4096
    allow: list[str] = field(default_factory=list)


def chunks(text: str, size: int) -> list[str]:
    """Trozos de hasta `size` caracteres, cortando en saltos de línea o espacios."""
    out, rest = [], text
    while len(rest) > size:
        cut = rest.rfind("\n", size // 2, size)
        if cut < 0:
            cut = rest.rfind(" ", size // 2, size)
        if cut < 0:
            cut = size
        out.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        out.append(rest)
    return out


def _json_values(obj: Any) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, list):
        return [v for x in obj for v in _json_values(x)]
    if isinstance(obj, dict):
        return [v for x in obj.values() for v in _json_values(x)]
    return []


_NOISE = re.compile(r"\d{4}-\d{2}-\d{2}T[\d:.+-]+Z?|[\w.+-]+@[\w.-]+|[\w-]{20,}|https?://\S+")


def flatten_json(text: str) -> str:
    """Resultado de herramienta en JSON → solo sus textos, uno por línea (sin claves ni ids).

    Qwen detecta mucho mejor en texto plano; como el reemplazo es por valor sobre el texto
    original, basta con encontrar los valores.
    """
    stripped = text.lstrip()
    if not stripped.startswith(("{", "[")):
        return text
    try:
        values = _json_values(json.loads(text))
    except ValueError:
        return text
    seen: dict[str, None] = {}
    for v in values:
        v = v.strip()
        # Fechas, correos sueltos y números ya los cubren las reglas: menos ruido para Qwen.
        if not v or not any(c.isalpha() for c in v) or _NOISE.fullmatch(v):
            continue
        seen.setdefault(v, None)
    return "\n".join(seen)


def worth_checking(text: str) -> bool:
    """Sin mayúsculas no hay nombres propios (los montos con cifras van por regla)."""
    return any(c.isupper() for c in text)


class QwenDetector:
    name = "qwen"

    def __init__(
        self,
        config: QwenConfig,
        fallback: SpacyDetector | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.config = config
        self.fallback = fallback or SpacyDetector()
        headers = {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}
        self._http = httpx.AsyncClient(
            base_url=config.url.rstrip("/"),
            headers=headers,
            timeout=config.timeout_s,
            transport=transport,
        )
        self._sem = asyncio.Semaphore(max(1, config.parallel))
        self._cache: OrderedDict[str, list[Entity]] = OrderedDict()
        self._system = PROMPT.format(allow=", ".join(config.allow) or "(ninguna)")
        # La clave cambia si cambia el modelo, el prompt o la lista permitida.
        self._salt = hashlib.sha256(f"{config.model}\n{self._system}".encode()).hexdigest()[:16]
        self.store: DetectionCache | None = None  # caché persistente (se conecta al abrir la base)
        self.ok: bool | None = None
        self.degraded = False
        self.last_error: str | None = None
        self.last_ms: int | None = None
        self.calls = 0
        self.fallbacks = 0

    async def aclose(self) -> None:
        await self._http.aclose()

    # --- detección -------------------------------------------------------------------

    async def detect(self, text: str) -> list[Entity]:
        text = flatten_json(text)
        if not worth_checking(text):
            return []
        parts = chunks(text, self.config.chunk_chars)
        results = await asyncio.gather(*(self._detect_chunk(p) for p in parts))
        return [e for r in results for e in r]

    async def _detect_chunk(self, text: str) -> list[Entity]:
        if not worth_checking(text):
            return []
        key = hashlib.sha256(f"{self._salt}\n{text}".encode()).hexdigest()
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        if self.store is not None:
            stored = await self.store.get(key)
            if stored is not None:
                self._remember(key, stored)
                return stored
        try:
            async with self._sem:
                entities = await self._ask(text)
        except Exception as exc:  # noqa: BLE001 - cualquier fallo pasa al respaldo
            self.ok, self.degraded = False, True
            self.last_error = f"{type(exc).__name__}: {exc}"[:200]
            self.fallbacks += 1
            log.warning("Qwen no disponible (%s); se usa spaCy", self.last_error)
            return self.fallback.detect_sync(text)
        self.ok, self.degraded, self.last_error = True, False, None
        self._remember(key, entities)
        if self.store is not None:
            await self.store.put(key, entities)
        return entities

    def _remember(self, key: str, entities: list[Entity]) -> None:
        self._cache[key] = entities
        if len(self._cache) > self.config.cache_size:
            self._cache.popitem(last=False)

    async def _ask(self, text: str) -> list[Entity]:
        body = {
            "model": self.config.model,
            "temperature": 0,
            "max_tokens": 1024,
            "messages": [
                {"role": "system", "content": self._system},
                *[
                    m
                    for example, ents in EXAMPLES
                    for m in (
                        {"role": "user", "content": example},
                        {"role": "assistant", "content": _example_out(ents)},
                    )
                ],
                {"role": "user", "content": text},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "entidades", "schema": SCHEMA},
            },
            "chat_template_kwargs": {"enable_thinking": False},
        }
        start = time.monotonic()
        resp = await self._http.post("/v1/chat/completions", json=body)
        resp.raise_for_status()
        self.calls += 1
        self.last_ms = int((time.monotonic() - start) * 1000)
        content = resp.json()["choices"][0]["message"]["content"]
        data = json.loads(content)
        out: list[Entity] = []
        for kind, key in KEYS.items():
            for value in data.get(key) or []:
                if isinstance(value, str) and value.strip():
                    out.append((value.strip(), kind))
        return out

    # --- estado ----------------------------------------------------------------------

    async def health(self) -> bool:
        try:
            resp = await self._http.get("/health", timeout=3)
            self.ok = resp.status_code == 200
            if self.ok:
                self.degraded, self.last_error = False, None  # volvió: la próxima va por Qwen
            else:
                self.last_error = f"/health respondió {resp.status_code}"
        except httpx.HTTPError as exc:
            self.ok, self.last_error = False, f"{type(exc).__name__}: {exc}"[:200]
        return bool(self.ok)

    def status(self) -> dict[str, Any]:
        return {
            "detector": "qwen",
            "model": self.config.model,
            "ok": bool(self.ok),
            "degraded": self.degraded,
            "latencia_ms": self.last_ms,
            "llamadas": self.calls,
            "respaldos": self.fallbacks,
            "error": self.last_error,
        }


class DetectionCache:
    """Caché persistente de detecciones (la de memoria se pierde al reiniciar el contenedor).

    Sin ella, el primer turno tras un reinicio en una conversación larga vuelve a pasar todo
    el historial por Qwen (minutos). Guarda solo las entidades halladas, en la misma base que
    ya tiene las conversaciones con los valores reales; los fragmentos del respaldo spaCy no
    se guardan.
    """

    def __init__(self, db: Any, max_rows: int = 200_000):
        self.db = db
        self.max_rows = max_rows

    async def setup(self) -> None:
        await self.db.execute(
            "CREATE TABLE IF NOT EXISTS privacy_detections ("
            " clave TEXT PRIMARY KEY, entidades TEXT NOT NULL, creado TEXT NOT NULL)"
        )
        rows = await self.db.fetchall("SELECT COUNT(*) FROM privacy_detections")
        if rows and rows[0][0] > self.max_rows:
            await self.db.execute(
                "DELETE FROM privacy_detections WHERE clave IN (SELECT clave FROM"
                " privacy_detections ORDER BY creado LIMIT ?)",
                (rows[0][0] - self.max_rows,),
            )

    async def get(self, key: str) -> list[Entity] | None:
        try:
            rows = await self.db.fetchall(
                "SELECT entidades FROM privacy_detections WHERE clave = ?", (key,)
            )
        except Exception:  # noqa: BLE001 - la caché nunca rompe la seudonimización
            log.warning("No se pudo leer la caché de detecciones", exc_info=True)
            return None
        if not rows:
            return None
        return [(str(v), str(k)) for v, k in json.loads(rows[0][0])]

    async def put(self, key: str, entities: list[Entity]) -> None:
        from datetime import UTC, datetime

        try:
            await self.db.execute(
                "INSERT INTO privacy_detections (clave, entidades, creado) VALUES (?, ?, ?)"
                " ON CONFLICT (clave) DO NOTHING",
                (
                    key,
                    json.dumps(entities, ensure_ascii=False),
                    datetime.now(UTC).isoformat(timespec="seconds"),
                ),
            )
        except Exception:  # noqa: BLE001
            log.warning("No se pudo guardar en la caché de detecciones", exc_info=True)
