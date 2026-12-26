"""Cliente del gestor del sandbox y herramienta `ejecutar_python` (spec 7.8).

Privacidad (11.2): el modelo escribe el código con fichas; el middleware restaura los valores
reales en los argumentos antes de ejecutar, así que el sandbox calcula con datos reales. La
salida de texto vuelve al modelo y se seudonimiza como cualquier resultado. Las imágenes
**nunca** van al modelo (llevarían valores reales sin ocultar): solo su descripción textual.
"""

import base64
import json
from typing import Any

import httpx
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from asistente.generated import FileStore
from asistente.privacy.middleware import current_thread

TIMEOUT_S = 700  # algo más que el límite por celda del gestor


class SandboxUnavailable(RuntimeError):
    pass


class SandboxClient:
    def __init__(self, url: str, key: str, transport: httpx.AsyncBaseTransport | None = None):
        self._http = httpx.AsyncClient(
            base_url=url.rstrip("/"),
            headers={"Authorization": f"Bearer {key}"},
            timeout=httpx.Timeout(TIMEOUT_S, connect=5),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _call(self, method: str, path: str, **kw) -> dict[str, Any]:
        try:
            resp = await self._http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise SandboxUnavailable(f"El sandbox no responde: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("detail", resp.text)
            except ValueError:
                detail = resp.text
            raise SandboxUnavailable(str(detail)[:300])
        return resp.json()

    async def status(self) -> dict[str, Any]:
        return await self._call("GET", "/status")

    async def run(self, session: str, code: str, files: dict[str, bytes]) -> dict[str, Any]:
        body = {
            "codigo": code,
            "archivos": [
                {"nombre": n, "datos": base64.b64encode(d).decode()} for n, d in files.items()
            ],
        }
        return await self._call("POST", f"/sessions/{session}/run", json=body)

    async def convert(self, name: str, data: bytes, formats: list[str]) -> dict[str, bytes]:
        body = {"nombre": name, "datos": base64.b64encode(data).decode(), "formatos": formats}
        result = await self._call("POST", "/convert", json=body)
        return {f["nombre"]: base64.b64decode(f["datos"]) for f in result["archivos"]}

    async def release(self, session: str) -> None:
        await self._call("DELETE", f"/sessions/{session}")


class Dato(BaseModel):
    nombre: str = Field(description="Nombre del archivo en /work, p. ej. 'tareas.csv'")
    contenido: str = Field(description="Contenido de texto: CSV, JSON o TXT")


class RunArgs(BaseModel):
    codigo: str = Field(description="Código Python a ejecutar (una celda)")
    datos: list[Dato] = Field(
        default_factory=list,
        description="Archivos de texto que se copian a /work antes de ejecutar",
    )


DESCRIPTION = """Ejecuta Python en un sandbox aislado y sin internet (una celda de Jupyter).
- El estado se conserva entre llamadas de esta conversación (variables, modelos, DataFrames).
- Bibliotecas: numpy, pandas, polars, pyarrow, duckdb, scipy, statsmodels, scikit-learn,
  xgboost, lightgbm, imbalanced-learn, matplotlib, seaborn, openpyxl, xlsxwriter, python-docx,
  python-pptx, pypdf, tabulate. No se puede instalar nada ni descargar datos.
- Datos: pásalos en `datos` (CSV/JSON) o escríbelos en el código; se leen desde /work.
- Montos ocultos: escríbelos como texto y conviértelos con la función ya cargada
  `monto("MONTO_1")` → float. Nombres y otras fichas, siempre entre comillas.
- Gráficos: usa matplotlib/seaborn; cada figura abierta al terminar la celda se muestra al
  usuario como imagen. Tú NO ves la imagen: recibes su descripción (ejes, series, rangos).
- Archivos para el usuario (Excel, CSV…): guárdalos en /work/salida/.
- La última expresión de la celda se devuelve como resultado; usa print() para el resto."""


def build_sandbox_tool(client: SandboxClient, files: FileStore) -> BaseTool:
    async def ejecutar_python(codigo: str, datos: list[Dato] | None = None):
        session = (current_thread() or "sin-hilo").replace("/", "_")
        inputs = {}
        for d in datos or []:
            item = d if isinstance(d, Dato) else Dato(**d)
            inputs[item.nombre] = item.contenido.encode("utf-8")
        try:
            result = await client.run(session, codigo, inputs)
        except SandboxUnavailable as exc:
            return f"Error: {exc}", {"archivos": []}
        saved = []
        cell = result.get("celda", 0)
        for kind, key in (("grafico", "imagenes"), ("archivo", "archivos")):
            for i, item in enumerate(result.get(key, [])):
                name = item["nombre"]
                extra = {}
                if kind == "grafico":
                    # Únicos en la conversación, para citarlos en un documento (7.10).
                    name = name.replace("grafico-", f"grafico-{cell}-", 1)
                    # Título para la ventana del HUD; va a la interfaz, no al modelo.
                    if title := _figure_title(result, i):
                        extra["titulo"] = title
                meta = files.save(
                    name, base64.b64decode(item["datos"]), "sandbox", current_thread()
                )
                saved.append({**meta.public(), "tipo": kind, **extra})
        return render_result(result, saved), {"archivos": saved}

    return StructuredTool.from_function(
        coroutine=ejecutar_python,
        name="ejecutar_python",
        description=DESCRIPTION,
        args_schema=RunArgs,
        response_format="content_and_artifact",
    )


def _figure_title(result: dict[str, Any], i: int) -> str:
    """Título de la figura o, si no tiene, el del primer eje que lo tenga."""
    figuras = result.get("figuras") or []
    desc = figuras[i] if i < len(figuras) else {}
    titles = [desc.get("titulo"), *(a.get("titulo") for a in desc.get("ejes") or [])]
    return next((" ".join(t.split())[:120] for t in titles if t and t.strip()), "")


def render_result(result: dict[str, Any], saved: list[dict]) -> str:
    parts = [f"Celda {result.get('celda', '?')} · {result.get('duracion_ms', 0) / 1000:.1f} s"]
    if result.get("stdout"):
        parts.append("Salida:\n" + result["stdout"].rstrip())
    if result.get("resultado"):
        parts.append("Resultado:\n" + result["resultado"].rstrip())
    if result.get("stderr"):
        parts.append("Avisos:\n" + result["stderr"].rstrip()[-2000:])
    if result.get("tiempo_agotado"):
        parts.append("Tiempo agotado: la celda se interrumpió.")
    error = result.get("error")
    if error:
        parts.append(f"Error {error.get('tipo')}: {error.get('mensaje')}")
        if error.get("traza"):
            parts.append(error["traza"][-3000:])
    figuras = result.get("figuras") or []
    graficos = [s for s in saved if s["tipo"] == "grafico"]
    if graficos:
        lines = ["Gráficos mostrados al usuario (no ves la imagen; esta es su descripción):"]
        for i, g in enumerate(graficos):
            desc = figuras[i] if i < len(figuras) else {}
            lines.append(f"- {g['nombre']}: {json.dumps(desc, ensure_ascii=False)}")
        parts.append("\n".join(lines))
    archivos = [s for s in saved if s["tipo"] == "archivo"]
    if archivos:
        parts.append(
            "Archivos entregados al usuario para descargar: "
            + ", ".join(f"{a['nombre']} ({a['bytes']} bytes)" for a in archivos)
        )
    if len(parts) == 1:
        parts.append("(sin salida)")
    return "\n\n".join(parts)
