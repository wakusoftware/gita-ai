#!/bin/sh
# Arranque de SearXNG (7.11): clave secreta nueva en cada arranque (la instancia no guarda
# sesiones) y luego el arranque oficial de la imagen.
SEARXNG_SECRET="$(head -c 32 /dev/urandom | base64 | tr -dc A-Za-z0-9)"
export SEARXNG_SECRET
exec /usr/local/searxng/entrypoint.sh "$@"
