"""OAuth de Google por cuenta: inicio de sesión, almacenamiento del token y renovación.

Cada cuenta (D12) tiene su propio cliente OAuth y su propio token, en `secrets/google/`:
- `<cuenta>_client.json`: cliente "Desktop app" descargado de Google Cloud.
- `<cuenta>.json`: token de renovación (permisos 0600). En el contenedor no hay llavero del sistema.
"""

import asyncio
import base64
import json
from collections.abc import AsyncGenerator
from pathlib import Path

import httpx
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from oauthlib.oauth2.rfc6749.errors import OAuth2Error

from asistente.connectors import sealed

SCOPE_PREFIX = "https://www.googleapis.com/auth/"
IDENTITY_SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email"]


class GoogleAuthError(Exception):
    """Falta el cliente o el token de una cuenta, o la sesión venció."""


def full_scopes(short_scopes: list[str]) -> list[str]:
    return [s if s.startswith("https://") else SCOPE_PREFIX + s for s in short_scopes]


class GoogleAccountAuth:
    def __init__(
        self, secrets_dir: Path, account: str, scopes: list[str], token_key: str | None = None
    ):
        self.account = account
        self._key = token_key  # con clave, cliente y token se guardan cifrados (11.1)
        self.scopes = full_scopes(scopes)
        base = secrets_dir / "google"
        self.client_file = base / f"{account}_client.json"
        self.token_file = base / f"{account}.json"
        self._creds: Credentials | None = None
        self._lock = asyncio.Lock()

    # --- Inicio de sesión (CLI) -------------------------------------------------

    def login(self, port: int, bind_addr: str = "127.0.0.1", taken: set[str] = frozenset()) -> str:
        """Consentimiento en el navegador; guarda el token y devuelve el correo autenticado."""
        from google_auth_oauthlib.flow import InstalledAppFlow

        if not self.client_file.exists():
            raise GoogleAuthError(
                f"Falta {self.client_file}. Descarga el cliente OAuth (Desktop app) de la cuenta "
                f"'{self.account}' desde Google Cloud y guárdalo con ese nombre."
            )
        flow = InstalledAppFlow.from_client_config(
            sealed.read_json(self.client_file, self._key), scopes=self.scopes + IDENTITY_SCOPES
        )
        try:
            creds = self._run_flow(flow, port, bind_addr)
        except OAuth2Error as exc:
            raise GoogleAuthError(
                f"Google rechazó el inicio de sesión ({exc.error}). Vuelve a intentarlo con el "
                "enlace nuevo; no reutilices enlaces anteriores."
            ) from exc
        return self._finish(creds, taken)

    def _run_flow(self, flow, port: int, bind_addr: str) -> Credentials:
        return flow.run_local_server(
            host="127.0.0.1",
            bind_addr=bind_addr,
            port=port,
            open_browser=False,
            access_type="offline",
            prompt="consent",
            authorization_prompt_message=(
                f"\nAbre este enlace en tu navegador e inicia sesión con la cuenta "
                f"'{self.account}':\n\n{{url}}\n"
            ),
            success_message="Listo. Ya puedes cerrar esta ventana y volver a la terminal.",
        )

    def _finish(self, creds: Credentials, taken: set[str]) -> str:
        if not creds.refresh_token:
            raise GoogleAuthError(
                "Google no entregó token de renovación; repite el inicio de sesión."
            )
        missing = set(self.scopes) - set(creds.granted_scopes or self.scopes)
        if missing:
            raise GoogleAuthError(f"No se concedieron todos los permisos: {sorted(missing)}")
        email = _email_from_id_token(creds.id_token)
        if email and email.lower() in {t.lower() for t in taken}:
            raise GoogleAuthError(
                f"{email} ya está registrada en otra cuenta del asistente. "
                "Inicia sesión con el usuario de Google que corresponde a esta cuenta."
            )
        self._save(creds, email)
        return email or "(correo no disponible)"

    def email(self) -> str | None:
        if not self.token_file.exists():
            return None
        return sealed.read_json(self.token_file, self._key).get("email")

    def granted(self) -> set[str]:
        """Permisos que concedió el token guardado (vacío si no hay sesión)."""
        if not self.token_file.exists():
            return set()
        try:
            return set(sealed.read_json(self.token_file, self._key).get("scopes") or [])
        except sealed.SealedFileError:
            return set()

    def _save(self, creds: Credentials, email: str | None) -> None:
        data = json.loads(creds.to_json())
        data["email"] = email
        # 0600 y cifrado si hay clave: el token nunca queda legible en claro.
        sealed.write_json(self.token_file, data, self._key)

    def seal_files(self) -> list[str]:
        """Cifra en el lugar el cliente y el token si todavía están en claro."""
        done = []
        for path in (self.client_file, self.token_file):
            if path.exists() and not sealed.is_sealed(path):
                sealed.write_json(path, sealed.read_json(path, None), self._key)
                done.append(path.name)
        return done

    # --- Uso en ejecución --------------------------------------------------------

    def ensure_ready(self) -> None:
        if not self.token_file.exists():
            raise GoogleAuthError(
                f"Sin sesión de Google para '{self.account}'. "
                f"Ejecuta: asistente login calendar --account {self.account}"
            )

    async def access_token(self) -> str:
        async with self._lock:
            if self._creds is None:
                self.ensure_ready()
                try:
                    info = sealed.read_json(self.token_file, self._key)
                except sealed.SealedFileError as exc:
                    raise GoogleAuthError(str(exc)) from exc
                self._creds = Credentials.from_authorized_user_info(info)
            if not self._creds.valid:
                try:
                    await asyncio.to_thread(self._creds.refresh, Request())
                except RefreshError as exc:
                    raise GoogleAuthError(
                        f"La sesión de Google de '{self.account}' venció o fue revocada. "
                        f"Ejecuta: asistente login calendar --account {self.account}"
                    ) from exc
            return self._creds.token

    def httpx_auth(self) -> "BearerAuth":
        return BearerAuth(self)


class BearerAuth(httpx.Auth):
    """Añade el token de acceso vigente a cada petición al servidor MCP."""

    def __init__(self, account: GoogleAccountAuth):
        self._account = account

    async def async_auth_flow(self, request: httpx.Request) -> AsyncGenerator[httpx.Request]:
        request.headers["Authorization"] = f"Bearer {await self._account.access_token()}"
        yield request


def _email_from_id_token(id_token: str | None) -> str | None:
    # Llega directo del endpoint de tokens de Google por TLS: basta leer la carga útil.
    if not id_token:
        return None
    payload = id_token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload)).get("email")
