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


def _model_name(settings: Settings, tier: Tier) -> str:
    name = settings.llm_model if tier == "main" else settings.llm_model_fast
    if not name:
        var = "LLM_MODEL" if tier == "main" else "LLM_MODEL_FAST"
        raise ModelConfigError(f"Falta {var} en .env.")
    return name


def _api_key(settings: Settings) -> str | None:
    if settings.llm_api_key:
        return settings.llm_api_key.get_secret_value()
    # Con OpenAI como cerebro se admite reutilizar la clave de voz.
    if settings.llm_provider is LLMProvider.OPENAI and settings.openai_api_key:
        return settings.openai_api_key.get_secret_value()
    return None


def build_chat_model(settings: Settings, tier: Tier = "main") -> ModelProfile:
    name = _model_name(settings, tier)
    key = _api_key(settings)
    provider = settings.llm_provider

    if provider is not LLMProvider.OPENAI_COMPATIBLE and not key:
        raise ModelConfigError("Falta LLM_API_KEY en .env.")

    if provider is LLMProvider.ANTHROPIC:
        from langchain_anthropic import ChatAnthropic

        model: BaseChatModel = ChatAnthropic(model=name, api_key=key)
    elif provider is LLMProvider.OPENAI:
        from langchain_openai import ChatOpenAI

        model = ChatOpenAI(model=name, api_key=key)
    else:
        from langchain_openai import ChatOpenAI

        if not settings.llm_base_url:
            raise ModelConfigError("LLM_PROVIDER=openai_compatible requiere LLM_BASE_URL.")
        # Los servidores locales suelen no pedir clave, pero el cliente exige una.
        model = ChatOpenAI(model=name, api_key=key or "no-key", base_url=settings.llm_base_url)

    return ModelProfile(model=model, provider=provider, name=name, zone=settings.llm_zone)
