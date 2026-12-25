# syntax=docker/dockerfile:1
# Imagen del asistente (H9): Python 3.12 + Node.js solo para los servidores MCP + interfaz
# compilada. Se construye en etapas y la imagen final lleva solo lo que corre: sin uv, npm,
# cachés ni herramientas de compilación.

FROM node:24-bookworm-slim AS node

# Interfaz web (React + Vite).
FROM node AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-fund --no-audit
COPY web/ ./
RUN npm run build

# Servidores MCP con versiones fijadas por mcp/package-lock.json (incluidas las transitivas).
# Fuera los mapas de fuente y las declaraciones de tipos: no se usan al correr.
FROM node AS mcp
WORKDIR /mcp
COPY mcp/package.json mcp/package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-fund --no-audit \
 && find node_modules \( -name "*.map" -o -name "*.d.ts" -o -name "*.d.mts" -o -name "*.d.cts" \) -type f -delete

# Entorno de Python (uv), con la caché de uv fuera de la imagen.
FROM python:3.12-slim-trixie AS python
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project
COPY src ./src
COPY README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

FROM python:3.12-slim-trixie AS app
LABEL org.opencontainers.image.title="gita-ai asistente" \
      org.opencontainers.image.description="Asistente ejecutivo (solo uso local, 127.0.0.1)"
COPY --from=node /usr/local/bin/node /usr/local/bin/node
RUN useradd --create-home --uid 1000 asistente \
 && mkdir -p /app/data /app/secrets /app/config \
 && chown asistente:asistente /app/data /app/secrets

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    APP_HOST=0.0.0.0 \
    DATA_DIR=/app/data \
    CONFIG_DIR=/app/config \
    WEB_DIST=/app/web/dist

WORKDIR /app
COPY --from=python /app/.venv ./.venv
COPY --from=mcp /mcp/node_modules ./mcp/node_modules
COPY --from=web /web/dist ./web/dist

USER asistente
EXPOSE 8787
# /api/health no exige sesión y solo responde en local (LocalOnlyMiddleware).
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8787/api/health', timeout=4).status == 200 else 1)"]
CMD ["asistente", "run"]
