"""`crear_tarea` (7.7): el asistente propone una tarea en segundo plano y la crea solo con la
aprobación del usuario (la tarjeta de aprobación es su confirmación)."""

from langchain.agents.middleware import AgentMiddleware, ModelRequest
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field, field_validator

from asistente.jobs.store import JobConfig, JobStore, next_run, now, valid_cron
from asistente.privacy.middleware import current_thread

DESCRIPTION = """Crea una tarea que corre en segundo plano, en su propia conversación, hasta
24 horas (o de forma recurrente). Úsala, antes de consultar nada, solo para: un documento o
informe que exige revisar todo un tablero, varios tableros, muchos correos o muchas reuniones;
un pedido que el usuario quiere de fondo; o algo que deba repetirse ("cada lunes a las 8").
Resúmenes, preguntas, cálculos y gráficos en el chat NO son tareas. El usuario confirma en la
tarjeta de aprobación.
- `instruccion` debe ser autocontenida: la tarea no ve esta conversación. Incluye el objetivo,
  las fuentes a consultar, el formato del resultado y cualquier dato que el usuario ya dio.
- Recurrente: `recurrencia` en cron de 5 campos, en la hora local del usuario
  (p. ej. "0 8 * * 1" = cada lunes a las 8:00), y `recurrencia_texto` en palabras."""


class CrearTareaArgs(BaseModel):
    titulo: str = Field(min_length=3, max_length=80, description="Nombre breve de la tarea")
    instruccion: str = Field(min_length=10, max_length=4000)
    plazo_horas: float = Field(
        default=24, gt=0, le=24, description="Plazo máximo de cada ejecución, en horas"
    )
    recurrencia: str | None = Field(default=None, description="Cron de 5 campos (opcional)")
    recurrencia_texto: str | None = Field(
        default=None, description="La recurrencia en palabras, p. ej. 'cada lunes a las 8:00'"
    )

    @field_validator("recurrencia")
    @classmethod
    def _cron(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = " ".join(value.split())
        if not valid_cron(value):
            raise ValueError("recurrencia debe ser un cron válido de 5 campos")
        return value


def build_job_tool(jobs: JobStore, config: JobConfig) -> BaseTool:
    async def crear_tarea(
        titulo: str,
        instruccion: str,
        plazo_horas: float = 24,
        recurrencia: str | None = None,
        recurrencia_texto: str | None = None,
    ) -> str:
        hilo = current_thread()
        if hilo and await jobs.active_run_by_thread(hilo):
            return "Error: una tarea en segundo plano no puede crear otras tareas."
        plazo = min(plazo_horas, config.plazo_horas)
        job = await jobs.create(titulo, instruccion, hilo, plazo, recurrencia, recurrencia_texto)
        jobs.changed.set()
        if recurrencia:
            when = next_run(recurrencia, jobs.timezone, now()).astimezone()
            return (
                f"Tarea recurrente creada: «{titulo}» ({recurrencia_texto or recurrencia}). "
                f"Primera ejecución: {when.isoformat(timespec='minutes')}. Cada ejecución "
                "corre en su propia conversación y el usuario recibe un aviso al terminar."
            )
        return (
            f"Tarea creada y en marcha: «{titulo}» (id {job['id'][:8]}, plazo {plazo:g} h). "
            f"Corre en segundo plano en la conversación «Tarea: {titulo}»; el usuario recibe "
            "un aviso al terminar y la sigue en el panel Tareas. No la ejecutes tú aquí."
        )

    return StructuredTool.from_function(
        coroutine=crear_tarea,
        name="crear_tarea",
        description=DESCRIPTION,
        args_schema=CrearTareaArgs,
    )


class JobThreadTools(AgentMiddleware):
    """Dentro de una tarea o investigación, el modelo no ve las herramientas que lanzan otras:
    evita que la investigación se proponga a sí misma y quede esperando esa aprobación."""

    HIDDEN = frozenset({"crear_tarea", "investigar"})

    def __init__(self, jobs: JobStore):
        super().__init__()
        self.jobs = jobs

    async def awrap_model_call(self, request: ModelRequest, handler):
        thread = current_thread()
        if thread and await self.jobs.active_run_by_thread(thread):
            tools = [t for t in request.tools if getattr(t, "name", None) not in self.HIDDEN]
            request = request.override(tools=tools)
        return await handler(request)
