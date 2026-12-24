"""Acceso solo desde la propia Mac (11.x): defensa contra la revinculación DNS.

El puerto se publica solo en 127.0.0.1, pero eso no basta: una página de otro sitio puede
hacer que su dominio resuelva a 127.0.0.1 (DNS rebinding) y, desde el mismo origen, leer la
página con el token de sesión y llamar a la API. El navegador manda entonces `Host:
evil.example`, así que se rechaza todo `Host` que no sea local. Además, las peticiones que
cambian algo con un `Origin` ajeno se rechazan (otra capa frente a CSRF).
"""

import json
from urllib.parse import urlsplit

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def hostname(value: str) -> str:
    """Nombre sin puerto ni corchetes, en minúsculas ("[::1]:8787" → "::1")."""
    value = value.strip().lower()
    if value.startswith("["):
        return value[1:].split("]", 1)[0]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


class LocalOnlyMiddleware:
    def __init__(self, app, extra_hosts: frozenset[str] = frozenset()):
        self.app = app
        self.allowed = LOCAL_HOSTS | {h.lower() for h in extra_hosts}

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        reason = None
        if hostname(headers.get("host", "")) not in self.allowed:
            reason = "Acceso permitido solo desde esta computadora (127.0.0.1)."
        elif scope.get("method", "GET") not in SAFE_METHODS or scope["type"] == "websocket":
            origin = headers.get("origin")
            if origin and (
                origin == "null" or hostname(urlsplit(origin).netloc) not in self.allowed
            ):
                reason = "Origen no permitido."
        if reason is None:
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        body = json.dumps({"detail": reason}, ensure_ascii=False).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
