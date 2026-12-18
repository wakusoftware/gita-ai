# gita-ai

Asistente ejecutivo de IA para uso de la Vicepresidencia de Tecnología (BCV-GITA). La especificación completa está en [`docs/especificacion.md`](docs/especificacion.md).

> Estado: **H0** cerrado; **H1** (Monday en lectura + chat web) construido, pendiente de probar con una cuenta real de Monday.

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
npm --prefix mcp ci --ignore-scripts   # servidores MCP con versiones fijadas
npm --prefix web ci && npm --prefix web run build
cp .env.example .env                   # completar claves y modelos
uv run asistente doctor
uv run asistente tools                 # herramientas reales por conector y su nivel
uv run asistente run                   # http://127.0.0.1:8787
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
docker compose up -d              # http://127.0.0.1:8787
docker compose run --rm asistente asistente tools
```

- La configuración llega desde `.env` (no se copia a la imagen).
- `data/`, `secrets/` y `config/` se montan como volúmenes: sobreviven a reconstruir la imagen.
- El puerto se publica solo en `127.0.0.1:8787`; no es accesible desde otros equipos.
- El contenedor corre con un usuario sin privilegios.

## Desarrollo

```sh
uv run ruff check .
uv run pytest            # pruebas sin cuentas reales
uv run pytest -m eval    # evaluaciones con el modelo real (Monday sigue simulado)
```

Los datos locales (conversaciones, auditoría, caché) van en `data/` y los secretos en `.env` y `secrets/`; ninguno se versiona.
