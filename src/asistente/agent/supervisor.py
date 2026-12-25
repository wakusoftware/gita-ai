"""Supervisor multi-agente (7.5), detrás de `AGENT_MODE=supervisor`.

El supervisor conversa con el usuario y delega la consulta de datos en subagentes de dominio
(agenda y reuniones, proyectos, comunicaciones, analista), que pueden trabajar en paralelo
(varias delegaciones en un mismo paso). Cada subagente ve solo sus herramientas de lectura.

Las escrituras, las tareas, la memoria y los documentos quedan en el supervisor: así las
aprobaciones, la barrera y la auditoría funcionan igual que con el agente único y nada se
escribe desde un subagente. Los subagentes no guardan estado propio (sin checkpointer): cada
delegación es una consulta autocontenida.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, ModelRequest, dynamic_prompt
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from asistente.agent.builder import ToolResultCap, build_agent, render_system_prompt
from asistente.privacy.engine import PrivacyEngine
from asistente.privacy.middleware import PseudonymizationMiddleware, private_model
from asistente.settings import Settings

SUBAGENT_STEPS = 40  # pasos del grafo por delegación


@dataclass(frozen=True)
class Domain:
    key: str
    nombre: str
    alcance: str
    connectors: tuple[str, ...] = ()
    names: tuple[str, ...] = ()

    def owns(self, tool: str, connector: str | None) -> bool:
        if tool in self.names:
            return True
        return bool(connector) and any(connector.startswith(c) for c in self.connectors)


DOMAINS = (
    Domain(
        "agenda",
        "Agenda y reuniones",
        "la agenda combinada (todas las cuentas y Carbonio), eventos y las reuniones grabadas "
        "en Plaud con sus minutas y compromisos",
        connectors=("calendar", "plaud"),
        names=(
            "agenda_combinada",
            "reuniones",
            "compromisos_sin_tarea",
            "agenda_sugerida",
            "balance_tiempo",
        ),
    ),
    Domain(
        "proyectos",
        "Proyectos y tareas",
        "Monday: tableros de proyectos, Asignaciones (tareas del usuario), elementos, "
        "actualizaciones y responsables",
        connectors=("monday",),
        names=("asignaciones_pendientes", "radar_proyectos", "alineacion_estrategica"),
    ),
    Domain(
        "comunicaciones",
        "Comunicaciones",
        "el correo de Carbonio (buscar, leer, hilos) y los archivos de la carpeta tars",
        connectors=("carbonio",),
    ),
    Domain(
        "analista",
        "Analista",
        "búsqueda documental (PEI, PMTI, informes, correos, tars y Monday indexados) y análisis "
        "con código en el sandbox (cálculos, tablas, gráficos)",
        names=("buscar_documentos", "ejecutar_python"),
    ),
    Domain(
        "investigador",
        "Investigador",
        "búsqueda en la web pública y lectura de páginas, con enlaces y fechas para citar",
        names=("buscar_web", "leer_pagina"),
    ),
)

SUBAGENT_NOTE = """

## Tu papel: subagente «{nombre}»
Trabajas para el supervisor, no hablas con el usuario. Tu alcance: {alcance}.
- Responde al pedido con **todos** los datos relevantes que encuentres, completos y literales:
  nombres, fechas, cifras, estados, responsables, **ids y enlaces**. El supervisor los necesita
  para responder, escribir o generar documentos; no resumas de más.
- No escribes en ningún sistema; si el pedido implica escribir, devuelve los datos (ids,
  columnas, valores actuales) para que el supervisor proponga la escritura.
- Si no encuentras algo, dilo con claridad y di dónde buscaste."""

SUPERVISOR_NOTE = """

## Cómo trabajas: supervisor
Consulta los datos delegando en tus especialistas con las herramientas `consultar_*`; cada
una recibe un pedido autocontenido (qué buscar, período, tableros, personas) y devuelve los
datos. Si el pedido toca varios dominios, delega en paralelo (varias llamadas en el mismo
paso). Luego redacta tú la respuesta al usuario. Las escrituras (Monday, correo, tars),
`crear_tarea`, la memoria y los documentos (`generar_documento`, `leer_documento`) los usas
tú directamente, con los datos que te devolvieron los especialistas.
{especialistas}"""


class DelegateArgs(BaseModel):
    pedido: str = Field(
        min_length=3,
        description="Pedido autocontenido para el especialista: qué datos necesitas y para qué",
    )


def partition(
    tools: list[BaseTool], connector_of: Callable[[str], str | None], writes: set[str]
) -> tuple[dict[str, list[BaseTool]], list[BaseTool]]:
    """Herramientas de lectura por dominio; el resto queda en el supervisor."""
    groups: dict[str, list[BaseTool]] = {d.key: [] for d in DOMAINS}
    direct: list[BaseTool] = []
    for tool in tools:
        if tool.name in writes:
            direct.append(tool)
            continue
        domain = next((d for d in DOMAINS if d.owns(tool.name, connector_of(tool.name))), None)
        (groups[domain.key] if domain else direct).append(tool)
    return groups, direct


def _subagent(
    settings: Settings,
    domain: Domain,
    model: BaseChatModel,
    fast_model: BaseChatModel,
    tools: list[BaseTool],
    privacy: PrivacyEngine | None,
    tool_middleware: list[AgentMiddleware],
):
    note = SUBAGENT_NOTE.format(nombre=domain.nombre, alcance=domain.alcance)

    @dynamic_prompt
    def prompt(request: ModelRequest) -> str:
        return render_system_prompt(settings) + note

    middleware: list[AgentMiddleware] = [prompt]
    if privacy is not None and privacy.enabled:
        middleware.append(PseudonymizationMiddleware(privacy))
    middleware += [*tool_middleware, ToolResultCap(fast_model)]
    # Sin checkpointer: cada delegación es una consulta autocontenida, sin estado propio.
    return create_agent(model, tools, middleware=middleware, checkpointer=False)


def _delegate_tool(domain: Domain, agent, connector_of) -> BaseTool:
    async def consultar(pedido: str):
        # "nostream": el texto del especialista no llega al chat (lo redacta el supervisor).
        result = await agent.ainvoke(
            {"messages": [HumanMessage(pedido)]},
            {"recursion_limit": SUBAGENT_STEPS, "tags": ["nostream"]},
        )
        messages = result.get("messages", [])
        answer = next(
            (m.text for m in reversed(messages) if isinstance(m, AIMessage) and m.text), ""
        )
        # Gráficos y archivos que produjo el especialista: llegan a la interfaz igual que si
        # los hubiera generado el supervisor.
        files = [
            f
            for m in messages
            if isinstance(m, ToolMessage) and isinstance(getattr(m, "artifact", None), dict)
            for f in m.artifact.get("archivos", [])
        ]
        if files:
            names = ", ".join(f["nombre"] for f in files)
            answer += f"\n\n(Archivos generados y ya visibles para el usuario: {names})"
        # Lo que consultó el especialista, para "Fuentes consultadas" en la interfaz.
        results = {m.tool_call_id: m for m in messages if isinstance(m, ToolMessage)}
        consultas = [
            {
                "name": c["name"],
                "connector": connector_of(c["name"]),
                "args": c.get("args", {}),
                "ok": results[c["id"]].status != "error" if c["id"] in results else False,
            }
            for m in messages
            if isinstance(m, AIMessage)
            for c in m.tool_calls
        ]
        artifact = {"archivos": files, "consultas": consultas}
        return answer or "El especialista no devolvió datos.", artifact

    return StructuredTool.from_function(
        coroutine=consultar,
        name=f"consultar_{domain.key}",
        description=f"Especialista en {domain.nombre}: {domain.alcance}. Solo lectura.",
        args_schema=DelegateArgs,
        response_format="content_and_artifact",
    )


def build_supervisor(
    settings: Settings,
    model: BaseChatModel,
    fast_model: BaseChatModel,
    tools: list[BaseTool],
    checkpointer,
    connector_of: Callable[[str], str | None],
    approval_tools: list[str] | None = None,
    tool_middleware: list[AgentMiddleware] | None = None,
    privacy: PrivacyEngine | None = None,
    memory_middleware: AgentMiddleware | None = None,
):
    writes = set(approval_tools or [])
    groups, direct = partition(tools, connector_of, writes)
    sub_fast = (
        private_model(fast_model, privacy)
        if privacy is not None and privacy.enabled
        else fast_model
    )
    delegates, especialistas = [], []
    for domain in DOMAINS:
        if not groups[domain.key]:
            continue
        agent = _subagent(
            settings,
            domain,
            model,
            sub_fast,
            groups[domain.key],
            privacy,
            list(tool_middleware or []),
        )
        delegates.append(_delegate_tool(domain, agent, connector_of))
        especialistas.append(f"- `consultar_{domain.key}`: {domain.nombre} ({domain.alcance}).")
    note = SUPERVISOR_NOTE.format(especialistas="\n".join(especialistas))
    return build_agent(
        settings,
        model,
        fast_model,
        direct + delegates,
        checkpointer,
        approval_tools=approval_tools,
        tool_middleware=tool_middleware,
        privacy=privacy,
        memory_middleware=memory_middleware,
        prompt_extra=note,
    )


def describe(tools: list[BaseTool], connector_of, writes: set[str]) -> str:
    """Reparto de herramientas (para el diagnóstico)."""
    groups, direct = partition(tools, connector_of, writes)
    out = {k: sorted(t.name for t in v) for k, v in groups.items()}
    out["supervisor"] = sorted(t.name for t in direct)
    return json.dumps(out, ensure_ascii=False, indent=2)
