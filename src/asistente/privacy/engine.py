"""Seudonimización reversible (11.2, D18).

Antes de enviar texto al modelo, los datos sensibles se reemplazan por fichas consistentes
(`PERSONA_3`, `ORG_2`, `CORREO_1`, `MONTO_5`…). Al volver, las fichas se restauran.

- La tabla de equivalencias (`Vault`) es por conversación y vive **solo en memoria**: el
  estado de LangGraph guarda los valores reales y el historial se vuelve a seudonimizar en
  cada llamada, con numeración estable por orden de aparición.
- Detección: listas configurables (dueño, organizaciones, nombres internos), reglas propias
  (correo, cédula, RIF, cuenta, teléfono, montos) y un detector de entidades: Qwen local en
  llama.cpp (`detector.py`), con spaCy en español como respaldo.
"""

import asyncio
import re
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from asistente.privacy.detector import SpacyDetector, nlp

OWNER = "USUARIO"
KINDS = ("PERSONA", "ORG", "INTERNO", "CORREO", "TELEFONO", "CEDULA", "RIF", "CUENTA", "MONTO")
TOKEN_RE = re.compile(r"\b(USUARIO|CORREO_USUARIO_\d+|(?:" + "|".join(KINDS) + r")_\d+)\b")
PARTIAL_TOKEN_RE = re.compile(r"(?:U(?:S(?:U(?:A(?:R(?:I(?:O(?:_\w*)?)?)?)?)?)?)?|[A-Z]{2,}_?\d*)$")

CURRENCY = r"(?:Bs\.?S?|BsF|VES|VEF|USD|US\$|EUR|€|\$)"
NUMBER = r"\d{1,3}(?:[.,\s]\d{3})*(?:[.,]\d+)?|\d+(?:[.,]\d+)?"
SCALE = r"(?:\s?(?:MM|millones|millón|mil millones|M|K|mil))?"
REGEX_RULES: list[tuple[str, re.Pattern]] = [
    ("CORREO", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")),
    ("RIF", re.compile(r"\b[JGVEPC]-?\d{8}-?\d\b", re.I)),
    ("CEDULA", re.compile(r"\b[VE]-?\d{1,2}\.?\d{3}\.?\d{3}\b", re.I)),
    ("CUENTA", re.compile(r"\b\d{4}[- ]?\d{4}[- ]?\d{2}[- ]?\d{10}\b")),
    (
        "TELEFONO",
        re.compile(r"(?:\+58[\s-]?|\b0)(?:2\d{2}|4\d{2})[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}\b"),
    ),
    (
        "MONTO",
        re.compile(
            # Límites de palabra: «jueves 24» no es «VES 24».
            rf"(?<![^\W\d_]){CURRENCY}\s?(?:{NUMBER}){SCALE}"
            rf"|(?:{NUMBER}){SCALE}\s?{CURRENCY}(?![^\W\d_])"
            rf"|\b(?:{NUMBER})\s?(?:MM|millones|millón)\b",
            re.I,
        ),
    ),
]
# Remitente con nombre visible: "Teresa Rodríguez <teresa@…>" → el nombre es una persona.
DISPLAY_NAME = re.compile(
    r"(?P<name>[A-ZÁÉÍÓÚÑ][\wÁÉÍÓÚÑáéíóúñ'.-]+(?:\s+[A-ZÁÉÍÓÚÑ][\wÁÉÍÓÚÑáéíóúñ'.-]+){0,3})"
    r"\"?\s*<[^<>@\s]+@[^<>\s]+>"
)


def display_names(text: str) -> list[tuple[str, str]]:
    return [(m["name"], "PERSONA") for m in DISPLAY_NAME.finditer(text)]


GREETINGS = {
    "hola",
    "atte",
    "estimado",
    "estimada",
    "sr",
    "sra",
    "dr",
    "dra",
    "lic",
    "ing",
    "querido",
}
MAX_VAULTS = 200
CONNECTORS = {"de", "del", "la", "el", "los", "las", "en", "y", "e", "a", "con", "para", "por"}


def _fold(text: str) -> str:
    """Clave de comparación: minúsculas, sin tildes, espacios simples."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(text.lower().split())


@dataclass
class PrivacyConfig:
    enabled: bool = True
    owner_names: list[str] = field(default_factory=list)
    owner_emails: list[str] = field(default_factory=list)
    owner_aliases: list[str] = field(default_factory=list)
    organizations: list[str] = field(default_factory=list)
    internal_names: list[str] = field(default_factory=list)
    allow: list[str] = field(default_factory=list)
    detector: str = "spacy"  # "qwen" (modelo local en llama.cpp) o "spacy"
    qwen: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, config_dir: Path) -> "PrivacyConfig":
        path = config_dir / "privacy.yaml"
        if not path.exists():
            return cls(enabled=False)
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        owner = data.get("owner") or {}
        return cls(
            enabled=bool(data.get("enabled", True)),
            owner_names=list(owner.get("names") or []),
            owner_emails=list(owner.get("emails") or []),
            owner_aliases=list(owner.get("aliases") or []),
            organizations=list(data.get("organizations") or []),
            internal_names=list(data.get("internal_names") or []),
            allow=list(data.get("allow") or []),
            detector=str(data.get("detector") or "spacy"),
            qwen=dict(data.get("qwen") or {}),
        )


class Vault:
    """Equivalencias valor real ↔ ficha de una conversación (solo en memoria)."""

    def __init__(self, config: PrivacyConfig):
        self._by_key: dict[str, str] = {}
        self.real: dict[str, str] = {}
        self._counters: dict[str, int] = {}
        # Fichas que aparecieron por primera vez en contenido de la web pública (7.11): un
        # nombre así no viene de los datos del usuario y puede ir en una búsqueda sin aprobación.
        self.public: set[str] = set()
        self.public_mode = False
        for i, email in enumerate(config.owner_emails, 1):
            self._bind(email, f"CORREO_USUARIO_{i}")
        for name in config.owner_names + config.owner_aliases:
            self._bind(name, OWNER)

    def _bind(self, value: str, token: str) -> str:
        self._by_key.setdefault(_fold(value), token)
        self.real.setdefault(token, value)
        return self._by_key[_fold(value)]

    def token_for(self, value: str, kind: str) -> str:
        key = _fold(value)
        if key in self._by_key:
            return self._by_key[key]
        self._counters[kind] = self._counters.get(kind, 0) + 1
        token = self._bind(value, f"{kind}_{self._counters[kind]}")
        if self.public_mode:
            self.public.add(token)
        return token

    def known_values(self) -> list[tuple[str, str]]:
        """(valor, ficha) conocidos, del más largo al más corto."""
        return sorted(self._by_key.items(), key=lambda p: -len(p[0]))

    def rehydrate(self, text: str) -> str:
        return TOKEN_RE.sub(lambda m: self.real.get(m.group(0), m.group(0)), text)


class PrivacyEngine:
    def __init__(self, config: PrivacyConfig, observer=None, detector=None):
        self.config = config
        self.enabled = config.enabled
        self._vaults: OrderedDict[str, Vault] = OrderedDict()
        self._allow = {_fold(a) for a in config.allow}
        self.observer = observer  # pruebas: recibe cada texto que sale hacia el modelo
        self.spacy = SpacyDetector()
        # Detector de entidades para la vía asíncrona (Qwen local o spaCy).
        self.detector = detector or self.spacy

    def vault(self, thread_id: str | None) -> Vault:
        key = thread_id or "_sin_hilo"
        if key not in self._vaults:
            self._vaults[key] = Vault(self.config)
            if len(self._vaults) > MAX_VAULTS:
                self._vaults.popitem(last=False)
        self._vaults.move_to_end(key)
        return self._vaults[key]

    def status(self) -> dict[str, Any]:
        return {"enabled": self.enabled, **self.detector.status()}

    # --- seudonimizar ------------------------------------------------------------
    #
    # 1) listas conocidas, 2) reglas, 3) entidades del detector (sobre el texto original),
    # 4) otra vez las listas: todas las apariciones de lo detectado pasan a ficha.

    def pseudonymize(self, text: str, vault: Vault, ner: bool = True) -> str:
        """Vía síncrona (spaCy). `ner=False`: solo listas y reglas (prompt de sistema)."""
        if not self.enabled or not text:
            return text
        entities = self.spacy.detect_sync(text) if ner else []
        return self._apply(text, vault, entities)

    async def apseudonymize(self, text: str, vault: Vault, ner: bool = True) -> str:
        """Vía asíncrona con el detector configurado (Qwen local, con respaldo en spaCy)."""
        if not self.enabled or not text:
            return text
        entities = await self.detector.detect(text) if ner else []
        return self._apply(text, vault, entities)

    async def aregister(
        self, texts: list[str], vault: Vault, public: list[bool] | None = None
    ) -> None:
        """Detecta entidades en todos los textos a la vez (en paralelo) y las registra.

        Luego `pseudonymize(..., ner=False)` reemplaza lo registrado: un nombre detectado en
        un mensaje queda oculto también en los demás, aunque allí el detector no lo viera.
        """
        if not self.enabled:
            return
        self._seed(vault)
        flags = public or [False] * len(texts)
        pairs = [(t, f) for t, f in zip(texts, flags, strict=True) if t]
        results = await asyncio.gather(*(self.detector.detect(t) for t, _ in pairs))
        # En orden: lo que ya se vio en los datos del usuario sigue siendo privado aunque
        # luego aparezca en la web.
        for (text, from_web), entities in zip(pairs, results, strict=True):
            vault.public_mode = from_web
            try:
                self._register_entities(entities + display_names(text), text, vault)
            finally:
                vault.public_mode = False

    def _seed(self, vault: Vault) -> None:
        for value in self.config.organizations:
            vault.token_for(value, "ORG")
        for value in self.config.internal_names:
            vault.token_for(value, "INTERNO")

    def _apply(self, text: str, vault: Vault, entities: list[tuple[str, str]]) -> str:
        original = text
        self._seed(vault)
        text = self._replace_known(text, vault)
        for kind, pattern in REGEX_RULES:
            text = pattern.sub(lambda m, k=kind: self._sub(m.group(0), k, vault), text)
        self._register_entities(entities + display_names(original), original, vault)
        text = self._replace_known(text, vault)
        if self.observer:
            self.observer(text)
        return text

    def _sub(self, value: str, kind: str, vault: Vault) -> str:
        if TOKEN_RE.fullmatch(value) or _fold(value) in self._allow:
            return value
        return vault.token_for(value.strip(), kind)

    def _replace_known(self, text: str, vault: Vault) -> str:
        for value, token in vault.known_values():
            if len(value) < 3 or _fold(value) in self._allow:
                continue
            pattern = _accent_insensitive(value)
            text = pattern.sub(token, text)
        return text

    def _register_entities(self, entities: list[tuple[str, str]], text: str, vault: Vault) -> None:
        """Valida cada entidad y la registra en la bóveda; el reemplazo es por valor."""
        for raw, kind in entities:
            words = raw.split()
            while words and _fold(words[0].rstrip(",.:")) in GREETINGS:
                words = words[1:]
            value = " ".join(words).strip(" ,.:;")
            if not self._acceptable(value, kind, text):
                continue
            token = vault.token_for(value, kind)
            if kind == "PERSONA":
                self._register_parts(value, token, vault)

    def _acceptable(self, value: str, kind: str, text: str) -> bool:
        if (
            len(value) < 3
            or TOKEN_RE.search(value)
            or any(c in value for c in "?¿!¡")  # cruza dos oraciones
            or self._only_allowed(value)
            or (len(value.split()) == 1 and _is_stopword(value))  # "Solo", "Hoy"
        ):
            return False
        if kind != "MONTO" and not _proper_noun(value):
            return False
        # Antialucinación: el valor tiene que estar escrito en el texto.
        return bool(_accent_insensitive(value).search(text))

    def _only_allowed(self, value: str) -> bool:
        """'Asignaciones en Monday' → solo palabras permitidas y de enlace: no se oculta."""
        if _fold(value) in self._allow:
            return True
        words = [_fold(w.strip(",.:;()?¿!¡\"'")) for w in value.split()]
        return all(w in self._allow or w in CONNECTORS for w in words if w)

    @staticmethod
    def _register_parts(full_name: str, token: str, vault: Vault) -> None:
        """'Teresa Rodríguez' → también 'Rodríguez' apunta a la misma ficha si no es ambiguo."""
        parts = full_name.split()
        if len(parts) < 2:
            return
        for part in (parts[-1],):
            key = _fold(part)
            if len(part) >= 4 and key not in vault._by_key:
                vault._by_key[key] = token

    # --- estructuras -------------------------------------------------------------

    def pseudonymize_obj(self, obj: Any, vault: Vault, ner: bool = True) -> Any:
        if isinstance(obj, str):
            return self.pseudonymize(obj, vault, ner=ner)
        if isinstance(obj, list):
            return [self.pseudonymize_obj(x, vault, ner) for x in obj]
        if isinstance(obj, dict):
            return {k: self.pseudonymize_obj(v, vault, ner) for k, v in obj.items()}
        return obj

    async def apseudonymize_obj(self, obj: Any, vault: Vault, ner: bool = True) -> Any:
        if isinstance(obj, str):
            return await self.apseudonymize(obj, vault, ner=ner)
        if isinstance(obj, list):
            return [await self.apseudonymize_obj(x, vault, ner) for x in obj]
        if isinstance(obj, dict):
            return {k: await self.apseudonymize_obj(v, vault, ner) for k, v in obj.items()}
        return obj

    def rehydrate_obj(self, obj: Any, vault: Vault) -> Any:
        if isinstance(obj, str):
            return vault.rehydrate(obj)
        if isinstance(obj, list):
            return [self.rehydrate_obj(x, vault) for x in obj]
        if isinstance(obj, dict):
            return {k: self.rehydrate_obj(v, vault) for k, v in obj.items()}
        return obj


def _is_stopword(word: str) -> bool:
    return nlp().vocab[word.lower()].is_stop


def _proper_noun(value: str) -> bool:
    """Nombre propio: cada palabra (salvo las de enlace) empieza con mayúscula o es sigla."""
    if any(c in value for c in '"{}[]<>|=') or "http" in value or "://" in value:
        return False  # fragmentos de JSON o URLs, no nombres
    words = [w.strip(",.:;()\"'") for w in value.split()]
    # "&", "2.0", "S.A.": sin letras o versiones no cuentan; el resto debe ir con mayúscula.
    significant = [w for w in words if any(c.isalpha() for c in w) and _fold(w) not in CONNECTORS]
    return bool(significant) and all(w[0].isupper() and "_" not in w for w in significant)


@lru_cache(maxsize=4096)
def _accent_insensitive(value: str) -> re.Pattern:
    chars = []
    for c in value:
        base = _fold(c) or c
        if base in "aeioun":
            # La bóveda guarda claves sin tildes ("Peña" → "pena"): el patrón acepta ambas.
            variants = {
                "a": "aáàä",
                "e": "eéèë",
                "i": "iíìï",
                "o": "oóòö",
                "u": "uúùü",
                "n": "nñ",
            }[base]
            chars.append(f"[{variants}{variants.upper()}]")
        elif c.isspace():
            chars.append(r"\s+")
        else:
            chars.append(re.escape(c))
    # No dentro de URLs, dominios ni correos: "documentos.intra.bcv/…" queda intacto.
    return re.compile(r"(?<![\w@./:-])" + "".join(chars) + r"(?![\w@/-]|\.\w)", re.I)


class StreamRehydrator:
    """Restaura fichas en texto que llega en fragmentos (una ficha puede venir partida)."""

    def __init__(self, vault: Vault):
        self._vault = vault
        self._buffer = ""

    def feed(self, chunk: str) -> str:
        self._buffer += chunk
        m = PARTIAL_TOKEN_RE.search(self._buffer)
        if m and m.start() > len(self._buffer) - 25:
            ready, self._buffer = self._buffer[: m.start()], self._buffer[m.start() :]
        else:
            ready, self._buffer = self._buffer, ""
        return self._vault.rehydrate(ready)

    def flush(self) -> str:
        ready, self._buffer = self._buffer, ""
        return self._vault.rehydrate(ready)


def build_privacy(settings, transport=None) -> PrivacyEngine:
    """Motor de privacidad según config/privacy.yaml y la configuración (runtime y CLI)."""
    from asistente.privacy.detector import QwenConfig, QwenDetector

    config = PrivacyConfig.load(settings.config_dir)
    engine = PrivacyEngine(config)
    engine.enabled = config.enabled and settings.privacy_enabled
    if engine.enabled and config.detector == "qwen":
        q = config.qwen
        key = settings.privacy_llm_api_key
        engine.detector = QwenDetector(
            QwenConfig(
                url=settings.privacy_llm_url,
                api_key=key.get_secret_value() if key else None,
                model=str(q.get("model") or "qwen"),
                timeout_s=float(q.get("timeout_s") or 30),
                chunk_chars=int(q.get("chunk_chars") or 3000),
                parallel=int(q.get("parallel") or 4),
                allow=config.allow,
            ),
            fallback=engine.spacy,
            transport=transport,
        )
    return engine
