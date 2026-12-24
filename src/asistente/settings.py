"""Configuración tipada de la aplicación, leída de variables de entorno y de `.env`."""

from datetime import time
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)


class LLMProvider(StrEnum):
    ANTHROPIC = "anthropic"
    OPENAI = "openai"
    OPENAI_COMPATIBLE = "openai_compatible"


class Zone(StrEnum):
    EXTERNAL = "external"
    INTERNAL = "internal"


SECRETS_DIR = "/run/secrets"


class KeychainSource(PydanticBaseSettingsSource):
    """Secretos del Llavero de macOS para los comandos que corren en la Mac (11.1)."""

    def get_field_value(self, field, field_name):  # pragma: no cover - no se usa
        return None, field_name, False

    def __call__(self) -> dict:
        from asistente import keychain

        return {k.lower(): v for k, v in keychain.read_all().items()}


# Secretos que se guardan en el Llavero y llegan como Docker secrets (11.1).
SECRET_NAMES = (
    "llm_api_key",
    "openai_api_key",
    "monday_api_token",
    "carbonio_user_name",
    "carbonio_password",
    "google_token_key",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        # Docker secrets (11.1): un archivo por secreto, con el nombre del campo en minúsculas.
        secrets_dir=SECRETS_DIR if Path(SECRETS_DIR).is_dir() else None,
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
    # 7.5: "single" (agente único) o "supervisor" (especialistas en paralelo, en evaluación).
    agent_mode: Literal["single", "supervisor"] = "single"

    # Voz
    voice_enabled: bool = True
    voice_warm_ack: bool = True  # preparar al arrancar las frases de acuse (8.2)
    stt_provider: str = "openai"
    stt_model: str | None = None
    tts_provider: str = "openai"
    tts_model: str | None = None
    tts_voice: str | None = None
    eleven_api_key: SecretStr | None = None  # TTS_PROVIDER=elevenlabs (en el Llavero)
    openai_api_key: SecretStr | None = None

    # Conectores
    monday_api_token: SecretStr | None = None
    carbonio_webmail_url: str | None = None
    carbonio_user_name: str | None = None
    carbonio_password: SecretStr | None = None
    # Clave Fernet que cifra en disco los clientes y tokens OAuth de Google (11.1).
    google_token_key: SecretStr | None = None
    # Única carpeta de Files accesible para el asistente (6.6).
    carbonio_files_root_id: str = "bf229715-787c-4951-85ef-69b1a587b76e"
    carbonio_min_interval_s: float = 0.5  # espacio mínimo entre llamadas (filtro anti-abuso)
    # Interruptor de la seudonimización frente al modelo (11.2); la configuración fina va en
    # config/privacy.yaml.
    privacy_enabled: bool = True
    # Qwen local (llama-server nativo en la Mac) que detecta los datos a ocultar. Desde el
    # contenedor se alcanza por host.docker.internal (compose.yaml lo sobrescribe).
    privacy_llm_url: str = "http://127.0.0.1:8790"
    privacy_llm_api_key: SecretStr | None = None
    # Dictado local (8.3): whisper.cpp nativo en la Mac; la clave es la ruta secreta.
    dictation_url: str = "http://127.0.0.1:8791"
    whisper_api_key: SecretStr | None = None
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
    # Nombres de host extra aceptados además de 127.0.0.1, localhost y ::1 (vacío en uso
    # normal; las pruebas añaden "testserver"). Ver api/local_only.py.
    allowed_hosts: list[str] = []
    # SQLite en pruebas y en la Mac; Postgres + pgvector en el contenedor (compose lo fija).
    database_url: str = "sqlite:///./data/asistente.db"
    postgres_password: SecretStr | None = None  # Docker secret generado en el Llavero
    # Sandbox de código (7.8): gestor interno del compose; clave generada en el Llavero.
    sandbox_url: str | None = None
    searxng_url: str | None = None  # búsqueda web (7.11); sin valor, sin búsqueda web
    sandbox_api_key: SecretStr | None = None
    # Embeddings locales (Qwen3-Embedding en llama.cpp, nativo en la Mac; 7.6, 11.2).
    embeddings_base_url: str = "http://127.0.0.1:8792"
    embeddings_model: str = "qwen3-embedding"
    embeddings_dims: int = 1024
    # Indexación documental en segundo plano (H4c); las pruebas la apagan.
    knowledge_indexing: bool = True
    log_level: str = "INFO"
    config_dir: Path = Path("./config")
    data_dir: Path = Path("./data")
    web_dist: Path = Path("./web/dist")

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
    ):
        # Prioridad: argumentos > entorno > .env > Docker secrets > Llavero de macOS.
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            file_secret_settings,
            KeychainSource(settings_cls),
        )

    @model_validator(mode="before")
    @classmethod
    def _drop_inline_comments(cls, data: Any) -> Any:
        # Docker Compose toma "VAR=   # comentario" como valor: se trata como vacío.
        if isinstance(data, dict):
            return {
                k: (
                    None
                    if isinstance(v, str) and (not v.strip() or v.strip().startswith("#"))
                    else v
                )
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
            raise ValueError("DATABASE_URL no es sqlite:///<ruta>.")
        return Path(self.database_url.removeprefix(prefix))

    @property
    def postgres_dsn(self) -> str:
        """`DATABASE_URL` con la contraseña del Docker secret (nunca va en la URL de .env)."""
        from urllib.parse import quote, urlsplit, urlunsplit

        url = urlsplit(self.database_url)
        if not self.postgres_password or url.password:
            return self.database_url
        password = quote(self.postgres_password.get_secret_value(), safe="")
        netloc = f"{url.username}:{password}@{url.hostname}" + (f":{url.port}" if url.port else "")
        return urlunsplit(url._replace(netloc=netloc))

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
