from datetime import time

from asistente.settings import LLMProvider, Settings


def test_loads_from_env_file_with_inline_comments_and_empty_values(tmp_path, monkeypatch):
    for var in ("LLM_PROVIDER", "LLM_MODEL", "LLM_BASE_URL", "BRIEFING_TIME"):
        monkeypatch.delenv(var, raising=False)
    env = tmp_path / ".env"
    env.write_text(
        "LLM_PROVIDER=openai              # anthropic | openai\n"
        "LLM_MODEL=gpt-x\n"
        "LLM_BASE_URL=                    # solo Fase 2\n"
        "BRIEFING_TIME=08:15\n"
    )
    s = Settings(_env_file=env)
    assert s.llm_provider is LLMProvider.OPENAI
    assert s.llm_model == "gpt-x"
    assert s.llm_base_url is None
    assert s.briefing_time == time(8, 15)


def test_env_example_is_valid(monkeypatch):
    s = Settings(_env_file=".env.example")
    assert s.app_port == 8787
    assert s.calendar_write_enabled is False


def test_voice_reuses_llm_key_when_provider_is_openai():
    s = Settings(_env_file=None, llm_provider="openai", llm_api_key="k")
    assert s.openai_key == "k"
    s = Settings(_env_file=None, llm_provider="anthropic", llm_api_key="k")
    assert s.openai_key is None


def test_inline_comment_values_are_treated_as_empty():
    s = Settings(_env_file=None, llm_base_url="# solo para openai_compatible (Fase 2)")
    assert s.llm_base_url is None


def test_base_url_must_be_http():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="LLM_BASE_URL"):
        Settings(_env_file=None, llm_base_url="llm.local")


def test_doctor_reports_missing_carbonio_credentials_without_crashing(tmp_path):
    """Instalación desde cero (H9): sin usuario ni contraseña, doctor dice qué falta."""
    from asistente.cli import CARBONIO_MISSING, _check_carbonio
    from asistente.settings import Settings

    s = Settings(_env_file=None, carbonio_webmail_url="https://webmail.example", data_dir=tmp_path)
    [check] = _check_carbonio(s)
    assert not check.ok and check.detail == CARBONIO_MISSING


def test_doctor_asks_for_the_key_of_the_chosen_voice_provider(tmp_path):
    from asistente.cli import _check_voice
    from asistente.settings import Settings

    s = Settings(_env_file=None, voice_enabled=True, tts_provider="elevenlabs", openai_api_key="k")
    check = _check_voice(s)
    assert not check.ok and "ELEVEN_API_KEY" in check.detail
    s = Settings(_env_file=None, voice_enabled=True, tts_provider="openai", openai_api_key="k")
    assert _check_voice(s).ok
