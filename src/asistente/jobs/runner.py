"""Ejecutor de tareas en segundo plano (7.7).

Cada ejecución es un turno del registro de turnos (el mismo que usa el chat) sobre su propio
hilo, con límites: plazo, pasos del grafo y presupuesto de tokens. Al alcanzar un límite,
se detiene y pide al modelo que entregue lo que tiene. Tras un reinicio, las ejecuciones
en curso se retoman desde el último checkpoint. Las escrituras se detienen en la aprobación
y la ejecución espera (dentro del plazo) a que el usuario decida.
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime
from typing import Any

from fastapi.sse import ServerSentEvent
from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError

from asistente.api.turns import Turn, TurnRegistry
from asistente.connectors.loader import is_network_error
from asistente.jobs import store as st
from asistente.jobs.store import JobConfig, JobStore

log = logging.getLogger(__name__)

StreamTurn = Callable[[str, Any, dict | None], AsyncIterator[ServerSentEvent]]
Pending = Callable[[str], Awaitable[dict | None]]

WRAP_UP_TIMEOUT_S = 300
NETWORK_RETRIES = 3
NETWORK_RETRY_WAIT_S = 30  # por intento: 30 s, 60 s, 90 s
RESULT_CHARS = 600

LIMITS = {
    "plazo": "se cumplió el plazo de la tarea",
    "pasos": "se alcanzó el máximo de pasos",
    "presupuesto": "se agotó el presupuesto de tokens",
}


def job_prompt(run: dict) -> str:
    return (
        f"[Tarea en segundo plano: «{run['titulo']}»]\n{run['instruccion']}\n\n"
        "(Trabajas sin el usuario delante: no hagas preguntas; decide con criterio y deja "
        "anotado lo que asumas. Si necesitas escribir en algún sistema, se pedirá aprobación "
        "y la tarea esperará. Al terminar, entrega el resultado completo en tu respuesta y, "
        "si conviene, como documento.)"
    )


def wrap_up_prompt(reason: str) -> str:
    return (
        f"[Sistema] La tarea se detuvo: {LIMITS[reason]}. Sin usar más herramientas, entrega "
        "ahora el resultado con lo que ya tienes y di con claridad qué quedó pendiente."
    )


class JobRunner:
    def __init__(
        self,
        rt,
        jobs: JobStore,
        config: JobConfig,
        turns: TurnRegistry,
        stream_turn: StreamTurn,
        pending: Pending,
    ):
        self.rt = rt
        self.jobs = jobs
        self.config = config
        self.turns = turns
        self.stream_turn = stream_turn
        self.pending = pending
        self.wakeup = jobs.changed
        self._task: asyncio.Task | None = None
        self._watchers: set[asyncio.Task] = set()
        self._retries: dict[str, int] = {}
        self._waiting: set[str] = set()  # ejecuciones esperando para reintentar

    # --- ciclo ---------------------------------------------------------------------

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="tareas")

    def wake(self) -> None:
        self.wakeup.set()

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        for w in list(self._watchers):
            w.cancel()
        await asyncio.gather(*self._watchers, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 - un fallo no detiene al programador
                log.exception("Fallo al revisar las tareas")
            self.wakeup.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.wakeup.wait(), self.config.revisar_cada_s)

    async def tick(self) -> None:
        # 1. Tareas que tocan: una ejecución nueva, en su propia conversación.
        for job in await self.jobs.due():
            run = await self.jobs.new_run(job)
            await self.jobs.advance(job)
            await self.rt.threads.touch(run["hilo"], f"Tarea: {job['titulo']}")
        # 2. Las que esperan aprobación y vencieron.
        for run in await self.jobs.runs((st.ESPERANDO,)):
            if run["vence"] and st.parse(run["vence"]) < st.now():
                await self._finish(
                    run, st.FALLIDA, error="Venció el plazo esperando tu aprobación."
                )
        # 3. Las que estaban en curso cuando se reinició el contenedor: se retoman.
        for run in await self.jobs.runs((st.EN_CURSO,)):
            if not self.turns.running(run["hilo"]) and run["id"] not in self._waiting:
                await self.launch(run)
        # 4. Las que están en cola, hasta el máximo de concurrentes.
        busy = len(await self.jobs.runs((st.EN_CURSO,)))
        for run in await self.jobs.runs((st.EN_COLA,)):
            if busy >= self.config.concurrentes:
                break
            await self.launch(run)
            busy += 1

    # --- ejecutar ------------------------------------------------------------------

    async def launch(self, run: dict) -> Turn | None:
        vence = await self.jobs.start_run(run)
        config = {"configurable": {"thread_id": run["hilo"]}}
        state = await self.rt.agent.aget_state(config)
        messages = list(state.values.get("messages", []))
        if not messages:
            prompt = job_prompt(run)
            turn_input: Any = {"messages": [HumanMessage(prompt)]}
            user_message: str | None = prompt
        elif state.next:
            turn_input, user_message = None, None  # retoma desde el último checkpoint
        else:
            await self._settle(run)  # ya había terminado antes del reinicio
            return None
        turn = self.turns.start(
            run["hilo"],
            len(messages),
            user_message,
            self.limited(run, vence, turn_input),
            "La tarea falló.",
        )
        self.watch(run, turn)
        return turn

    def limited(self, run: dict, vence: datetime, turn_input: Any):
        """El turno de la tarea con sus límites; al alcanzarlos, entrega lo que tiene."""
        usage = UsageMetadataCallbackHandler()
        extra = {"recursion_limit": self.config.max_pasos, "callbacks": [usage]}
        budget = self.config.presupuesto_tokens
        loop = asyncio.get_event_loop()
        deadline = loop.time() + max(0.0, (vence - st.now()).total_seconds())

        def tokens() -> int:
            return sum(u.get("total_tokens", 0) for u in usage.usage_metadata.values())

        async def produce() -> AsyncIterator[ServerSentEvent]:
            reason = None
            steps = 0
            try:
                async with asyncio.timeout_at(deadline):
                    async for event in self.stream_turn(run["hilo"], turn_input, extra):
                        yield event
                        if event.event == "tool_start":
                            steps += 1
                        if tokens() > budget:
                            reason = "presupuesto"
                            break
            except TimeoutError:
                reason = "plazo"
            except GraphRecursionError:
                reason = "pasos"
            finally:
                await self._add_usage(run, steps, tokens())
            if reason:
                log.info("Tarea %s detenida: %s", run["id"], reason)
                yield ServerSentEvent(
                    event="token", data={"text": f"\n\n_({LIMITS[reason].capitalize()}.)_\n\n"}
                )
                async for event in self._wrap_up(run, reason):
                    yield event

        return produce

    async def _wrap_up(self, run: dict, reason: str) -> AsyncIterator[ServerSentEvent]:
        config = {"configurable": {"thread_id": run["hilo"]}}
        state = await self.rt.agent.aget_state(config)
        messages = list(state.values.get("messages", []))
        # Llamadas a herramientas que quedaron sin respuesta: se cierran para que el
        # historial siga siendo válido para el modelo.
        answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
        last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
        dangling = [c for c in (last_ai.tool_calls if last_ai else []) if c["id"] not in answered]
        if dangling:
            await self.rt.agent.aupdate_state(
                config,
                {
                    "messages": [
                        ToolMessage("Cancelado: la tarea alcanzó su límite.", tool_call_id=c["id"])
                        for c in dangling
                    ]
                },
                as_node="tools",
            )
        try:
            async with asyncio.timeout(WRAP_UP_TIMEOUT_S):
                async for event in self.stream_turn(
                    run["hilo"],
                    {"messages": [HumanMessage(wrap_up_prompt(reason))]},
                    {"recursion_limit": 6},
                ):
                    yield event
        except (TimeoutError, GraphRecursionError):
            log.warning("La tarea %s no pudo entregar su resultado parcial", run["id"])

    async def _add_usage(self, run: dict, steps: int, tokens: int) -> None:
        current = await self.jobs.run(run["id"])
        if current:
            await self.jobs.update_run(
                run["id"],
                pasos=int(current["pasos"] or 0) + steps,
                tokens=int(current["tokens"] or 0) + tokens,
            )

    # --- seguimiento ---------------------------------------------------------------

    def watch(self, run: dict, turn: Turn) -> None:
        """Al terminar el turno, actualiza el estado de la ejecución."""

        async def follow() -> None:
            stopped = error = None
            async for event in turn.follow():
                if event is None:
                    continue
                if event.event == "stopped":
                    stopped = True
                elif event.event == "error":
                    error = event.data.get("message")
            current = await self.jobs.run(run["id"]) or run
            if stopped:
                await self._finish(current, st.CANCELADA)
            elif error and self._retry_network(current, turn):
                return
            elif error:
                await self._finish(current, st.FALLIDA, error=error)
            else:
                await self._settle(current)
            self.wake()  # puede liberar lugar para la siguiente en cola

        task = asyncio.create_task(follow(), name=f"seguimiento-{run['id']}")
        self._watchers.add(task)
        task.add_done_callback(self._watchers.discard)

    def _retry_network(self, run: dict, turn: Turn) -> bool:
        """Un corte de red (p. ej. el DNS de Docker con la VPN) no hace fallar la tarea: se
        retoma desde el último checkpoint tras una espera, hasta NETWORK_RETRIES veces."""
        if turn.exception is None or not is_network_error(turn.exception):
            return False
        attempt = self._retries.get(run["id"], 0) + 1
        if attempt > NETWORK_RETRIES:
            return False
        self._retries[run["id"]] = attempt
        log.warning(
            "Tarea %s: corte de red; reintento %d en %d s",
            run["id"],
            attempt,
            NETWORK_RETRY_WAIT_S * attempt,
        )

        async def again() -> None:
            self._waiting.add(run["id"])
            try:
                await asyncio.sleep(NETWORK_RETRY_WAIT_S * attempt)
            finally:
                self._waiting.discard(run["id"])
            current = await self.jobs.run(run["id"])
            if (
                current
                and current["estado"] == st.EN_CURSO
                and not self.turns.running(current["hilo"])
            ):
                await self.launch(current)

        task = asyncio.create_task(again(), name=f"reintento-{run['id']}")
        self._watchers.add(task)
        task.add_done_callback(self._watchers.discard)
        return True

    async def _settle(self, run: dict) -> None:
        """Terminó un turno sin error: o espera una aprobación, o la tarea está hecha."""
        if await self.pending(run["hilo"]):
            await self.jobs.update_run(run["id"], estado=st.ESPERANDO)
            return
        state = await self.rt.agent.aget_state({"configurable": {"thread_id": run["hilo"]}})
        messages = list(state.values.get("messages", []))
        last = next((m for m in reversed(messages) if isinstance(m, AIMessage) and m.text), None)
        await self._finish(run, st.TERMINADA, resultado=(last.text if last else "")[:RESULT_CHARS])

    async def _finish(self, run: dict, estado: str, **fields) -> None:
        await self.jobs.update_run(run["id"], estado=estado, fin=st.iso(st.now()), **fields)

    # --- acciones del usuario -------------------------------------------------------

    async def cancel(self, run_id: str) -> bool:
        run = await self.jobs.run(run_id)
        if not run or run["estado"] not in st.ACTIVOS:
            return False
        if self.turns.running(run["hilo"]):
            return await self.turns.stop(run["hilo"])  # el seguimiento la marca cancelada
        await self._finish(run, st.CANCELADA)
        return True

    async def resumed_after_approval(self, hilo: str) -> dict | None:
        """La ejecución de este hilo, si es una tarea que esperaba aprobación."""
        run = await self.jobs.run_by_thread(hilo)
        if run and run["estado"] == st.ESPERANDO:
            await self.jobs.update_run(run["id"], estado=st.EN_CURSO)
            return run
        return None
