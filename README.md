# gita-ai

Asistente ejecutivo de IA para uso de la Vicepresidencia de Tecnología (BCV-GITA). La especificación completa está en [`docs/especificacion.md`](docs/especificacion.md).

> Estado: **H0** y **H1** cerrados; **H2** (Google Calendar, dos cuentas) y **aprobaciones + escritura en Asignaciones** en revisión. Siguiente: Plaud.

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

## Google Calendar (una vez por cuenta)

Para cada cuenta (`personal` y `asistente`), con esa cuenta de Google abierta en el navegador:

1. Abre la [configuración rápida de uso personal](https://console.cloud.google.com/auth/overview/personal?apis=ws,wsmcp,tasksmcp&clientType=desktop&isAgent=true) (tipo **Desktop app**), crea el proyecto y el cliente, y deja marcado **"Use this client for an AI-powered agent"**.
2. Descarga el JSON del cliente y guárdalo como `secrets/google/personal_client.json` (o `asistente_client.json`).
3. Inicia sesión:

```sh
docker compose run --rm -p 127.0.0.1:8788:8788 asistente asistente login calendar --account personal
```

Abre el enlace que aparece, entra con la cuenta correspondiente y acepta. El token queda en `secrets/google/<cuenta>.json` y se renueva solo.

## Desarrollo

```sh
uv run ruff check .
uv run pytest            # pruebas sin cuentas reales
uv run pytest -m eval    # evaluaciones con el modelo real (Monday sigue simulado)
```

Los datos locales (conversaciones, auditoría, caché) van en `data/` y los secretos en `.env` y `secrets/`; ninguno se versiona.
