import pytest
from langchain_anthropic import ChatAnthropic
from langchain_openai import ChatOpenAI
from pydantic import ValidationError

from asistente.llm.factory import ModelConfigError, build_chat_model
from asistente.settings import LLMProvider, Settings, Zone


def make(**kw) -> Settings:
    base = {"llm_model": "main-model", "llm_model_fast": "fast-model", "llm_api_key": "k"}
    return Settings(_env_file=None, **(base | kw))


@pytest.mark.parametrize(
    ("provider", "cls"),
    [(LLMProvider.ANTHROPIC, ChatAnthropic), (LLMProvider.OPENAI, ChatOpenAI)],
)
def test_selects_class_by_provider(provider, cls):
    profile = build_chat_model(make(llm_provider=provider))
    assert isinstance(profile.model, cls)
    assert profile.provider is provider


def test_tiers_use_configured_names():
    s = make()
    assert build_chat_model(s, "main").name == "main-model"
    assert build_chat_model(s, "fast").name == "fast-model"


def test_openai_compatible_uses_base_url_and_zone():
    s = make(
        llm_provider="openai_compatible",
        llm_base_url="http://llm.local/v1",
        llm_zone="internal",
        llm_api_key=None,
    )
    profile = build_chat_model(s)
    assert isinstance(profile.model, ChatOpenAI)
    assert profile.model.openai_api_base == "http://llm.local/v1"
    assert profile.zone is Zone.INTERNAL


def test_openai_compatible_without_base_url_fails_clearly():
    with pytest.raises(ValidationError, match="LLM_BASE_URL"):
        make(llm_provider="openai_compatible")


def test_missing_model_name_fails():
    with pytest.raises(ModelConfigError, match="LLM_MODEL"):
        build_chat_model(make(llm_model=None, llm_model_fast=None), "fast")


def test_fast_falls_back_to_main_model():
    assert build_chat_model(make(llm_model_fast=None), "fast").name == "main-model"


def test_missing_key_fails():
    with pytest.raises(ModelConfigError, match="LLM_API_KEY"):
        build_chat_model(make(llm_api_key=None))


def test_switch_to_local_only_needs_base_url_and_key():
    """Con LLM_PROVIDER=openai, cambiar URL y clave basta; la clave de OpenAI no se reenvía."""
    s = make(
        llm_provider="openai",
        llm_base_url="http://llm.banco.local/v1",
        llm_api_key="token-local",
        openai_api_key="sk-openai",
    )
    profile = build_chat_model(s)
    assert profile.model.openai_api_base == "http://llm.banco.local/v1"
    assert profile.model.openai_api_key.get_secret_value() == "token-local"
    s2 = make(
        llm_provider="openai",
        llm_base_url="http://x/v1",
        llm_api_key=None,
        openai_api_key="sk-openai",
    )
    assert build_chat_model(s2).model.openai_api_key.get_secret_value() == "no-key"


def test_local_model_name_is_discovered(monkeypatch):
    import asistente.llm.factory as f

    monkeypatch.setattr(f, "discover_model", lambda url, key: "deepseek-local")
    s = make(llm_base_url="http://x/v1", llm_model=None, llm_model_fast=None)
    assert build_chat_model(s, "main").name == "deepseek-local"
    assert build_chat_model(s, "fast").name == "deepseek-local"


def test_api_style_follows_base_url():
    assert build_chat_model(make(llm_provider="openai")).model.use_responses_api is True
    local = make(llm_provider="openai", llm_base_url="http://llm.local/v1")
    assert build_chat_model(local).model.use_responses_api is False
