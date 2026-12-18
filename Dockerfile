# syntax=docker/dockerfile:1
# Imagen del asistente: Python 3.12 (uv) + Node.js (los servidores MCP de Monday y Plaud corren con npx).

FROM node:24-bookworm-slim AS node

FROM python:3.12-slim-trixie AS app
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /uvx /bin/
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && useradd --create-home --uid 1000 asistente

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH" \
    APP_HOST=0.0.0.0 \
    DATA_DIR=/app/data \
    CONFIG_DIR=/app/config

WORKDIR /app

# Dependencias primero, para aprovechar la caché de capas.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-install-project

COPY src ./src
COPY README.md ./
RUN uv sync --locked --no-dev \
 && mkdir -p /app/data /app/secrets /app/config \
 && chown -R asistente:asistente /app

USER asistente
EXPOSE 8787
CMD ["asistente", "run"]
