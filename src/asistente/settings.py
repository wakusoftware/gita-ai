"""Configuración tipada de la aplicación, leída de variables de entorno y de `.env`."""

from datetime import time
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMProvider(StrEnum):
    ANTHROPIC = "anthropic"
    OPENAI = "openai"
    OPENAI_COMPATIBLE = "openai_compatible"


class Zone(StrEnum):
    EXTERNAL = "external"
    INTERNAL = "internal"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    # Identidad
    assistant_name: str = "Jarvis"
    language: str = "es"
    timezone: str = "America/Caracas"

    # Modelo
    llm_provider: LLMProvider = LLMProvider.ANTHROPIC
    llm_model: str | None = None
    llm_model_fast: str | None = None
    llm_api_key: SecretStr | None = None
    llm_base_url: str | None = None
    llm_zone: Zone = Zone.EXTERNAL

    # Voz
    voice_enabled: bool = True
    stt_provider: str = "openai"
    stt_model: str | None = None
    tts_provider: str = "openai"
    tts_model: str | None = None
    tts_voice: str | None = None
    openai_api_key: SecretStr | None = None

    # Conectores
    monday_api_token: SecretStr | None = None
    carbonio_webmail_url: str | None = None
    carbonio_user_name: str | None = None
    carbonio_password: SecretStr | None = None
    # Única carpeta de Files accesible para el asistente (6.6).
    carbonio_files_root_id: str = "bf229715-787c-4951-85ef-69b1a587b76e"
    carbonio_min_interval_s: float = 0.5  # espacio mínimo entre llamadas (filtro anti-abuso)
    secrets_dir: Path = Path("./secrets")
    oauth_callback_port: int = 8788  # inicio de sesión de Google (cliente Desktop app)
    calendar_write_enabled: bool = False

    # Briefing
    briefing_enabled: bool = True
    briefing_time: time = time(7, 30)

    # Aplicación
    # En el contenedor se escucha en 0.0.0.0; compose publica solo en 127.0.0.1.
    app_host: str = "127.0.0.1"
    app_port: int = 8787
    database_url: str = "sqlite:///./data/asistente.db"
    log_level: str = "INFO"
    config_dir: Path = Path("./config")
    data_dir: Path = Path("./data")
    web_dist: Path = Path("./web/dist")

    @model_validator(mode="before")
    @classmethod
    def _drop_inline_comments(cls, data: Any) -> Any:
        # Docker Compose toma "VAR=   # comentario" como valor: se trata como vacío.
        if isinstance(data, dict):
            return {
                k: (None if isinstance(v, str) and v.strip().startswith("#") else v)
                for k, v in data.items()
            }
        return data

    @model_validator(mode="after")
    def _check_provider(self) -> "Settings":
        if self.llm_base_url and not self.llm_base_url.startswith(("http://", "https://")):
            raise ValueError("LLM_BASE_URL debe empezar con http:// o https://.")
        if self.llm_provider is LLMProvider.OPENAI_COMPATIBLE and not self.llm_base_url:
            raise ValueError("LLM_PROVIDER=openai_compatible requiere LLM_BASE_URL.")
        return self

    @property
    def sqlite_path(self) -> Path:
        prefix = "sqlite:///"
        if not self.database_url.startswith(prefix):
            raise ValueError("En la Fase 1 DATABASE_URL debe ser sqlite:///<ruta>.")
        return Path(self.database_url.removeprefix(prefix))

    @property
    def openai_key(self) -> str | None:
        """Clave de OpenAI: la de voz, o la del modelo si el proveedor del modelo es OpenAI."""
        if self.openai_api_key:
            return self.openai_api_key.get_secret_value()
        if self.llm_provider is LLMProvider.OPENAI and self.llm_api_key:
            return self.llm_api_key.get_secret_value()
        return None


@lru_cache
def get_settings() -> Settings:
    return Settings()
