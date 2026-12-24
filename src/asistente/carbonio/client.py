"""Cliente HTTP de Carbonio: sesión, límite de frecuencia y reintentos (6.6).

Inicia sesión con `/zx/auth/v3/login` y reutiliza las cookies. Si una llamada responde no
autorizado, inicia sesión otra vez una sola vez. Ante 429/502/503/504 reintenta con espera:
el servidor tiene un filtro anti-abuso y el servicio de correo puede caerse.
"""

import asyncio
import base64
import socket
import time
from typing import Any

import httpx

RETRY_STATUS = {429, 502, 503, 504}
MAX_RETRIES = 3
BACKOFF_S = 2.0


class CarbonioError(Exception):
    """Error de Carbonio presentable al usuario (sin datos sensibles)."""


class CarbonioUnavailable(CarbonioError):
    pass


class CarbonioClient:
    def __init__(
        self,
        base_url: str,
        user: str,
        password: str,
        min_interval_s: float = 0.5,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=60, transport=transport
        )
        self._user = user
        self._password = password
        self._min_interval = min_interval_s
        self._last_call = 0.0
        self._lock = asyncio.Lock()
        self._logged_in = False
        self.email: str | None = None

    async def aclose(self) -> None:
        await self._http.aclose()

    # --- sesión ---------------------------------------------------------------

    async def login(self) -> None:
        r = await self._http.post(
            "/zx/auth/v3/login",
            json={
                "auth_method": "password",
                "user": self._user,
                "password": self._password,
                "service": "WebUI",
            },
        )
        if r.status_code in (401, 403):
            raise CarbonioError("Carbonio rechazó el usuario o la contraseña.")
        if r.status_code != 200:
            raise CarbonioUnavailable(f"Carbonio no respondió al iniciar sesión ({r.status_code}).")
        data = r.json()
        if data.get("2FA"):
            raise CarbonioError("La cuenta de Carbonio pide segundo factor; no está soportado.")
        self.email = (data.get("user") or {}).get("primaryEmail")
        self._logged_in = True

    async def _throttle(self) -> None:
        wait = self._min_interval - (time.monotonic() - self._last_call)
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_call = time.monotonic()

    def blocked_hint(self) -> str:
        """Texto para el usuario cuando el correo responde 503 (bloqueo de la VPN)."""
        host = httpx.URL(str(self._http.base_url)).host
        try:
            ip = socket.gethostbyname(host)
        except OSError:
            ip = "desconocida"
        return (
            f"El correo de Carbonio no está disponible (503). Si usas una VPN, excluye la IP "
            f"{ip} ({host}) del túnel (split tunneling); si no, el servicio puede estar caído."
        )

    async def request(
        self, method: str, path: str, retries: int = MAX_RETRIES, **kwargs: Any
    ) -> httpx.Response:
        async with self._lock:
            if not self._logged_in:
                await self.login()
            relogged = False
            for attempt in range(retries + 1):
                await self._throttle()
                r = await self._http.request(method, path, **kwargs)
                if r.status_code in (401, 403) and not relogged:
                    relogged = True
                    await self.login()
                    continue
                if r.status_code in RETRY_STATUS and attempt < retries:
                    await asyncio.sleep(BACKOFF_S * (2**attempt))
                    continue
                if r.status_code in RETRY_STATUS:
                    raise CarbonioUnavailable(
                        f"El servicio de Carbonio no está disponible ahora ({r.status_code})."
                    )
                return r
        raise CarbonioUnavailable("Carbonio no respondió.")

    # --- APIs -----------------------------------------------------------------

    async def soap(
        self, name: str, body: dict, ns: str = "urn:zimbraMail", retries: int = MAX_RETRIES
    ) -> dict:
        payload = {
            "Header": {"context": {"_jsns": "urn:zimbra"}},
            "Body": {name: {"_jsns": ns, **body}},
        }
        for attempt in range(2):
            r = await self.request("POST", f"/service/soap/{name}", retries=retries, json=payload)
            result = r.json().get("Body", {})
            fault = result.get("Fault")
            if not fault:
                return result.get(name.replace("Request", "Response"), {})
            if attempt == 0 and _auth_fault(fault):
                # La sesión SOAP vence aunque Files siga aceptándola: se entra de nuevo y
                # se reintenta una vez.
                async with self._lock:
                    await self.login()
                continue
            reason = fault.get("Reason", {}).get("Text", "error desconocido")
            raise CarbonioError(f"Carbonio respondió con un error: {reason}")
        raise CarbonioError("Carbonio rechazó la sesión.")

    async def graphql(self, query: str, variables: dict | None = None) -> dict:
        r = await self.request(
            "POST", "/services/files/graphql", json={"query": query, "variables": variables or {}}
        )
        data = r.json()
        if data.get("errors"):
            raise CarbonioError(f"Files respondió con un error: {data['errors'][0].get('message')}")
        return data.get("data") or {}

    async def download(self, node_id: str) -> tuple[bytes, str]:
        r = await self.request("GET", f"/services/files/download/{node_id}")
        if r.status_code != 200:
            raise CarbonioError(f"No se pudo descargar el archivo ({r.status_code}).")
        return r.content, r.headers.get("content-type", "application/octet-stream")

    async def upload(self, parent_id: str, filename: str, content: bytes) -> str:
        r = await self.request(
            "POST",
            "/services/files/upload",
            content=content,
            headers={"Filename": _b64(filename), "ParentId": parent_id},
        )
        if r.status_code != 200:
            raise CarbonioError(f"No se pudo subir el archivo ({r.status_code}).")
        return r.json()["nodeId"]

    async def upload_version(self, node_id: str, filename: str, content: bytes) -> int:
        r = await self.request(
            "POST",
            "/services/files/upload-version",
            content=content,
            headers={"NodeId": node_id, "Filename": _b64(filename), "OverwriteVersion": "false"},
        )
        if r.status_code != 200:
            raise CarbonioError(f"No se pudo subir la nueva versión ({r.status_code}).")
        return int(r.json().get("version", 0))


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


AUTH_FAULTS = {"service.AUTH_EXPIRED", "service.AUTH_REQUIRED", "account.AUTH_FAILED"}


def _auth_fault(fault: dict) -> bool:
    code = (fault.get("Detail", {}).get("Error", {}) or {}).get("Code", "")
    reason = str(fault.get("Reason", {}).get("Text", "")).lower()
    return code in AUTH_FAULTS or "auth credentials have expired" in reason
