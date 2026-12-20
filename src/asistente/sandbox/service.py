"""Gestor del sandbox: servicio HTTP interno del compose (`asistente sandbox-manager`).

Es el único proceso con acceso al motor de contenedores. El asistente le habla por la red
interna del compose con una clave (Docker secret `sandbox_api_key`); no publica puertos.
"""

import base64
import secrets
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from asistente.sandbox.docker_api import DockerAPI, DockerError
from asistente.sandbox.pool import SandboxError, SandboxPool, load_config
from asistente.settings import Settings, get_settings

SESSION_RE = r"^[A-Za-z0-9_.:-]{1,128}$"


class InputFile(BaseModel):
    nombre: str = Field(max_length=100)
    datos: str  # base64


class ConvertRequest(BaseModel):
    nombre: str = Field(max_length=100)
    datos: str  # base64
    formatos: list[str] = Field(min_length=1, max_length=2)


class RunRequest(BaseModel):
    codigo: str = Field(min_length=1, max_length=200_000)
    archivos: list[InputFile] = Field(default_factory=list, max_length=20)


def create_manager(
    settings: Settings | None = None, docker: DockerAPI | None = None, maintain_every_s: float = 30
) -> FastAPI:
    settings = settings or get_settings()
    key = settings.sandbox_api_key.get_secret_value() if settings.sandbox_api_key else ""
    if not key:
        raise RuntimeError("Falta SANDBOX_API_KEY (Docker secret sandbox_api_key).")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        api = docker or DockerAPI()
        pool = SandboxPool(api, load_config(settings.config_dir))
        app.state.pool = pool
        await pool.start(maintain_every_s)
        try:
            yield
        finally:
            await pool.aclose()
            if docker is None:
                await api.aclose()

    app = FastAPI(title="sandbox", lifespan=lifespan, docs_url=None, redoc_url=None)

    def auth(authorization: str = Header(default="")) -> None:
        if not secrets.compare_digest(authorization, f"Bearer {key}"):
            raise HTTPException(status_code=401, detail="Clave inválida.")

    def pool_of() -> SandboxPool:
        return app.state.pool

    @app.get("/status", dependencies=[Depends(auth)])
    async def status(pool: SandboxPool = Depends(pool_of)) -> dict[str, Any]:
        return pool.status()

    @app.post("/sessions/{session}/run", dependencies=[Depends(auth)])
    async def run(
        body: RunRequest,
        session: str = Depends(_session),
        pool: SandboxPool = Depends(pool_of),
    ) -> dict[str, Any]:
        try:
            files = {f.nombre: base64.b64decode(f.datos, validate=True) for f in body.archivos}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Archivo mal codificado.") from exc
        try:
            return await pool.run(session, body.codigo, files)
        except SandboxError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except DockerError as exc:
            await pool.release(session)
            raise HTTPException(status_code=502, detail=f"Fallo del sandbox: {exc}") from exc

    @app.post("/convert", dependencies=[Depends(auth)])
    async def convert(body: ConvertRequest, pool: SandboxPool = Depends(pool_of)) -> dict:
        try:
            data = base64.b64decode(body.datos, validate=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Archivo mal codificado.") from exc
        try:
            files = await pool.convert(body.nombre, data, body.formatos)
        except SandboxError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except DockerError as exc:
            raise HTTPException(status_code=502, detail=f"Fallo del sandbox: {exc}") from exc
        return {
            "archivos": [
                {"nombre": n, "datos": base64.b64encode(d).decode()} for n, d in files.items()
            ]
        }

    @app.delete("/sessions/{session}", dependencies=[Depends(auth)])
    async def release(
        session: str = Depends(_session), pool: SandboxPool = Depends(pool_of)
    ) -> dict[str, bool]:
        return {"liberado": await pool.release(session)}

    return app


def _session(session: str) -> str:
    import re

    if not re.match(SESSION_RE, session):
        raise HTTPException(status_code=400, detail="Sesión inválida.")
    return session
