"""Fábrica de modelos de chat: el agente recibe un modelo sin saber de qué proveedor viene."""

from dataclasses import dataclass
from typing import Literal

from langchain_core.language_models import BaseChatModel

from asistente.settings import LLMProvider, Settings, Zone

Tier = Literal["main", "fast"]


class ModelConfigError(ValueError):
    """Falta o es inválida la configuración del modelo."""


@dataclass(frozen=True)
class ModelProfile:
    model: BaseChatModel
    provider: LLMProvider
    name: str
    zone: Zone


def discover_model(base_url: str, key: str | None) -> str | None:
    """Primer modelo que publica un servidor compatible con OpenAI (`GET /models`)."""
    import httpx

    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        r = httpx.get(base_url.rstrip("/") + "/models", headers=headers, timeout=10)
        r.raise_for_status()
        models = r.json().get("data") or []
    except (httpx.HTTPError, ValueError):
        return None
    return models[0].get("id") if models else None


def _model_name(settings: Settings, tier: Tier) -> str:
    name = settings.llm_model if tier == "main" else settings.llm_model_fast
    if not name and tier == "fast":
        name = settings.llm_model  # con un solo modelo local, el rápido es el mismo
    if not name and settings.llm_base_url:
        name = discover_model(settings.llm_base_url, _api_key(settings))
    if not name:
        var = "LLM_MODEL" if tier == "main" else "LLM_MODEL_FAST"
        raise ModelConfigError(f"Falta {var} en .env.")
    return name


def _api_key(settings: Settings) -> str | None:
    if settings.llm_api_key:
        return settings.llm_api_key.get_secret_value()
    # Con una URL propia nunca se envía la clave de OpenAI a otro servidor.
    if settings.llm_base_url:
        return None
    # Con OpenAI como cerebro se admite reutilizar la clave de voz.
    if settings.llm_provider is LLMProvider.OPENAI and settings.openai_api_key:
        return settings.openai_api_key.get_secret_value()
    return None


def build_chat_model(settings: Settings, tier: Tier = "main") -> ModelProfile:
    name = _model_name(settings, tier)
    key = _api_key(settings)
    provider = settings.llm_provider

    own_server = bool(settings.llm_base_url) and provider is not LLMProvider.ANTHROPIC
    if not own_server and not key:
        raise ModelConfigError(
            "Falta LLM_API_KEY (escríbela en .env y ejecuta "
            "`uv run asistente secrets import`: queda en el Llavero)."
        )

    if provider is LLMProvider.ANTHROPIC:
        from langchain_anthropic import ChatAnthropic

        model: BaseChatModel = ChatAnthropic(model=name, api_key=key)
    else:
        # OpenAI o cualquier servidor compatible: pasar a un modelo local es cambiar
        # LLM_BASE_URL y LLM_API_KEY (principio 4.2.6). Solo Chat Completions estándar.
        from langchain_openai import ChatOpenAI

        if provider is LLMProvider.OPENAI_COMPATIBLE and not settings.llm_base_url:
            raise ModelConfigError("LLM_PROVIDER=openai_compatible requiere LLM_BASE_URL.")
        # Los servidores locales suelen no pedir clave, pero el cliente exige una.
        model = ChatOpenAI(
            model=name,
            api_key=key or "no-key",
            base_url=settings.llm_base_url or None,
            # Con OpenAI: Responses API (requerida para herramientas con razonamiento).
            # Con URL propia: Chat Completions estándar, lo que ofrece cualquier servidor (4.2.6).
            use_responses_api=not settings.llm_base_url,
            # Con la VPN, el DNS de Docker tiene cortes breves: más reintentos con espera
            # (0,5 s a 8 s, unos 25 s en total) antes de dar el turno por fallido.
            max_retries=6,
        )

    return ModelProfile(model=model, provider=provider, name=name, zone=settings.llm_zone)
