"""Investigación profunda (7.11, CU-14).

El asistente propone un plan (pregunta y subpreguntas) con `investigar`. La tarjeta de
aprobación es la confirmación del usuario, que puede editar el plan. Al aprobarse, la
investigación corre como tarea en segundo plano (7.7), en su propia conversación, con sus
propios límites (`config/research.yaml`): búsquedas, páginas, plazo y presupuesto de tokens.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from asistente.jobs.store import JobStore, limits_of
from asistente.privacy.middleware import current_thread

TIPO = "investigacion"
PREFIX = "Investigación profunda"
MAX_PLAZO_MINUTOS = 120  # decisión del dueño (2026-12-21)


@dataclass
class ResearchConfig:
    busquedas: int = 40
    paginas: int = 60
    plazo_minutos: int = 120  # máximo: MAX_PLAZO_MINUTOS
    presupuesto_tokens: int = 2_000_000
    pagina_caracteres: int = 8_000  # cada página leída, para que el contexto no se desborde

    @classmethod
    def load(cls, config_dir: Path) -> "ResearchConfig":
        path = config_dir / "research.yaml"
        data = yaml.safe_load(path.read_text()) if path.exists() else None
        fields = cls.__dataclass_fields__
        config = cls(**{k: v for k, v in (data or {}).items() if k in fields})
        config.plazo_minutos = max(1, min(int(config.plazo_minutos), MAX_PLAZO_MINUTOS))
        return config


class InvestigarArgs(BaseModel):
    titulo: str = Field(min_length=3, max_length=80, description="Nombre breve")
    pregunta: str = Field(min_length=10, max_length=1500, description="La pregunta completa")
    subpreguntas: list[str] = Field(
        min_length=2, max_length=8, description="De 3 a 6 subpreguntas que cubren la pregunta"
    )
    fuentes_internas: bool = Field(
        True, description="Cruzar con documentos, Monday y reuniones (además de la web)"
    )
    documento: Literal["docx", "pdf", "ninguno"] = Field(
        "docx", description="Formato del informe además del mensaje"
    )


DESCRIPTION = """Lanza una investigación profunda en segundo plano: varias búsquedas web y
lecturas de páginas (y fuentes internas si aplica), con un informe final con citas. Úsala, sin
investigar tú antes, cuando el usuario la pida ("investigación profunda", "investiga a
fondo") o ante un pedido amplio que exige muchas fuentes (comparar opciones del mercado,
estado del arte, tendencias, regulaciones de varios países). Una pregunta concreta se
responde con `buscar_web` en el chat. El plan (subpreguntas) se muestra al usuario en la
tarjeta de aprobación, que puede editarlo. La investigación no ve esta conversación: escribe
la pregunta y las subpreguntas autocontenidas, con el contexto que dio el usuario."""


def research_instruction(args: dict, config: ResearchConfig) -> str:
    subs = "\n".join(f"{i}. {s}" for i, s in enumerate(args["subpreguntas"], 1))
    internas = (
        "Cruza también con las fuentes internas (`buscar_documentos`, Monday, `reuniones`) "
        "cuando aporten; cítalas por separado."
        if args.get("fuentes_internas", True)
        else "Usa solo fuentes web."
    )
    documento = args.get("documento", "docx")
    entrega = (
        f"Al final, genera el informe también como documento ({documento}) con "
        "`generar_documento`, con el mismo contenido y las fuentes."
        if documento != "ninguno"
        else "No hace falta documento: el informe va en tu respuesta."
    )
    return f"""Eres quien investiga ahora: el plan ya fue aprobado. Empieza a buscar de inmediato.

Pregunta: {args["pregunta"]}

Plan (subpreguntas):
{subs}

Método:
1. Para cada subpregunta, busca con `buscar_web` y **lee con `leer_pagina`** las fuentes más
   sólidas (oficiales, primarias, recientes) antes de afirmar. Anota cada hallazgo con su cita
   (título, enlace, fecha). Si una subpregunta queda sin respuesta sólida, reformula la
   búsqueda (hasta 3 intentos) y, si no hay, dilo.
2. {internas}
3. Límites: {config.busquedas} búsquedas y {config.paginas} páginas en total. Repártelos entre
   las subpreguntas; no repitas búsquedas ni lecturas.
4. Informe final, en español, con estas secciones: **Resumen ejecutivo** (5-8 líneas con la
   respuesta), **Hallazgos** (por subpregunta), **Comparación** (tabla, si aplica),
   **Riesgos**, **Recomendaciones** y **Fuentes** (web e internas por separado). Cada
   afirmación tomada de una fuente lleva su cita `[título](url)`; marca como *(inferencia)* lo
   que concluyas tú.
5. {entrega}"""


def build_research_tool(jobs: JobStore, config: ResearchConfig) -> BaseTool:
    async def investigar(
        titulo: str,
        pregunta: str,
        subpreguntas: list[str],
        fuentes_internas: bool = True,
        documento: str = "docx",
    ) -> str:
        hilo = current_thread()
        if hilo and await jobs.active_run_by_thread(hilo):
            return "Error: una tarea en segundo plano no puede lanzar investigaciones."
        args = {
            "pregunta": pregunta,
            "subpreguntas": subpreguntas,
            "fuentes_internas": fuentes_internas,
            "documento": documento,
        }
        limites = {
            "busquedas": config.busquedas,
            "paginas": config.paginas,
            "tokens": config.presupuesto_tokens,
            "pagina_caracteres": config.pagina_caracteres,
        }
        job = await jobs.create(
            titulo,
            research_instruction(args, config),
            hilo,
            config.plazo_minutos / 60,
            tipo=TIPO,
            limites=limites,
        )
        jobs.changed.set()
        return (
            f"Investigación en marcha: «{titulo}» (id {job['id'][:8]}, hasta "
            f"{config.plazo_minutos} min). Corre en segundo plano en esta misma conversación, "
            "justo después de este mensaje; el usuario recibe un aviso al terminar. Responde "
            "solo confirmando, en una o dos frases: no investigues tú ni adelantes contenido."
        )

    return StructuredTool.from_function(
        coroutine=investigar,
        name="investigar",
        description=DESCRIPTION,
        args_schema=InvestigarArgs,
    )


class WebQuota:
    """Cuenta búsquedas y páginas por conversación de investigación y corta al límite."""

    def __init__(self, jobs: JobStore):
        self.jobs = jobs
        self.used: dict[tuple[str, str], int] = {}

    async def page_chars(self, thread: str | None) -> int | None:
        run = await self.jobs.active_run_by_thread(thread) if thread else None
        return limits_of(run).get("pagina_caracteres") if run else None

    async def take(self, thread: str | None, kind: Literal["busquedas", "paginas"]) -> str | None:
        """None si puede seguir; si no, el aviso para el modelo."""
        if not thread:
            return None
        run = await self.jobs.active_run_by_thread(thread)
        limit = limits_of(run).get(kind) if run else None
        if not limit:
            return None
        key = (thread, kind)
        if self.used.get(key, 0) >= limit:
            what = "búsquedas" if kind == "busquedas" else "lecturas de páginas"
            return (
                f"Límite de {what} de la investigación alcanzado ({limit}). No busques más: "
                "redacta el informe con lo que tienes y di qué quedó sin cubrir."
            )
        self.used[key] = self.used.get(key, 0) + 1
        return None
