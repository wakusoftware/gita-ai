# gita-ai

Asistente ejecutivo de IA para uso de la Vicepresidencia de Tecnología (BCV-GITA). La especificación completa está en [`docs/especificacion.md`](docs/especificacion.md).

> Estado: hito **H0** (esqueleto, configuración, diagnóstico y fábrica de modelos). La instalación desde cero se completa en H7.

## Requisitos

- macOS, Linux o Windows
- [uv](https://docs.astral.sh/uv/) (instala también Python 3.12)
- Node.js 20 o superior (los servidores MCP de Monday y Plaud corren con `npx`)

En macOS:

```sh
brew install uv node
uv python install 3.12
```

## Instalación

```sh
uv sync
cp .env.example .env   # completar LLM_MODEL, LLM_MODEL_FAST, LLM_API_KEY…
uv run asistente doctor
```

`asistente doctor` indica qué falta. Con `--llm` envía además un mensaje de prueba al modelo principal y al rápido:

```sh
uv run asistente doctor --llm
```

Para cambiar de proveedor basta con editar `LLM_PROVIDER` (`anthropic`, `openai` u `openai_compatible`), los nombres de modelo y la clave en `.env`.

## Docker (forma recomendada de ejecutarlo)

Requiere Docker Desktop (o cualquier motor compatible con `docker compose`).

```sh
cp .env.example .env              # completar claves y modelos
docker compose build
docker compose run --rm asistente asistente doctor --llm
docker compose up -d              # disponible a partir del hito H1
```

- La configuración llega desde `.env` (no se copia a la imagen).
- `data/`, `secrets/` y `config/` se montan como volúmenes: sobreviven a reconstruir la imagen.
- El puerto se publica solo en `127.0.0.1:8787`; no es accesible desde otros equipos.
- El contenedor corre con un usuario sin privilegios.

## Desarrollo

```sh
uv run ruff check .
uv run pytest            # pruebas sin cuentas reales
uv run pytest -m eval    # evaluaciones que usan el modelo real
```

Los datos locales (conversaciones, auditoría, caché) van en `data/` y los secretos en `.env` y `secrets/`; ninguno se versiona.
