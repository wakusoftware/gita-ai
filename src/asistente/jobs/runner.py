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
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta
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
NETWORK_RETRIES = 8
HARD_STOP_GRACE = timedelta(seconds=WRAP_UP_TIMEOUT_S + 120)
NETWORK_RETRY_WAIT_S = 60  # por intento: 1, 2, 3… min (hasta ~36 min en total)
RESULT_CHARS = 600

LIMITS = {
    "plazo": "se cumplió el plazo de la tarea",
    "pasos": "se alcanzó el máximo de pasos",
    "presupuesto": "se agotó el presupuesto de tokens",
}


JOB_PREFIXES = ("[Tarea en segundo plano", "[Investigación profunda")


def job_label(run: dict) -> str:
    return (
        "Investigación profunda"
        if run.get("tipo") == "investigacion"
        else ("Tarea en segundo plano")
    )


def job_prompt(run: dict) -> str:
    return (
        f"[{job_label(run)}: «{run['titulo']}»]\n{run['instruccion']}\n\n"
        "(Trabajas sin el usuario delante: no hagas preguntas; decide con criterio y deja "
        "anotado lo que asumas. Si necesitas escribir en algún sistema, se pedirá aprobación "
        "y la tarea esperará. Al terminar, entrega el resultado completo en tu respuesta y, "
        "si conviene, como documento.)"
    )


def wrap_up_prompt(reason: str) -> str:
    return (
        f"[Sistema] La tarea se detuvo: {LIMITS[reason]}. Sin usar más herramientas, entrega "
        "ahora un **resultado preliminar** con lo que ya tienes: empieza con el título "
        "«Resultado preliminar», resume lo encontrado con sus fuentes y di con claridad qué "
        "quedó pendiente."
    )


URL_RE = re.compile(r"https?://[^\s)\]\"'<>]+")


def preliminary_from_sources(messages: list, reason: str) -> str:
    """Sin el modelo: lo que la tarea alcanzó a consultar, para no terminar con las manos
    vacías cuando ni el cierre logra redactar."""
    urls: list[str] = []
    tools: list[str] = []
    for m in messages:
        if isinstance(m, ToolMessage):
            if m.name and m.name not in tools:
                tools.append(m.name)
            for url in URL_RE.findall(str(m.content)):
                url = url.rstrip(".,;")
                if url not in urls:
                    urls.append(url)
    lines = [
        "## Resultado preliminar",
        "",
        f"La tarea se detuvo ({LIMITS.get(reason, reason)}) antes de redactar el informe. "
        "Esto es lo que alcanzó a consultar; puedes pedirme que lo retome o lo resuma.",
    ]
    if urls:
        lines += ["", "**Fuentes revisadas:**", *[f"- {u}" for u in urls[:25]]]
    if tools:
        lines += ["", f"**Herramientas usadas:** {', '.join(tools)}"]
    if not urls and not tools:
        lines += ["", "No alcanzó a consultar ninguna fuente."]
    return "\n".join(lines)


def is_offline_error(exc: BaseException | None) -> bool:
    """Sin conexión con OpenAI: red o DNS caídos, o la VPN apagada (OpenAI responde 403
    «Country, region, or territory not supported» desde esta red)."""
    if exc is None:
        return False
    if is_network_error(exc) or isinstance(exc, TimeoutError):
        return True
    seen: set[int] = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if "territory not supported" in str(e):
            return True
        e = e.__cause__ or e.__context__
    return False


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
        self._closing: set[str] = set()  # ejecuciones en el cierre forzado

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
            if run["hilo"] != job.get("hilo_origen"):
                await self.rt.threads.touch(run["hilo"], f"Tarea: {job['titulo']}")
        # 2. Las que esperan aprobación y vencieron.
        for run in await self.jobs.runs((st.ESPERANDO,)):
            if run["vence"] and st.parse(run["vence"]) < st.now():
                await self._finish(
                    run, st.FALLIDA, error="Venció el plazo esperando tu aprobación."
                )
        # 3. Las que estaban en curso cuando se reinició el contenedor: se retoman. Y las que
        # pasaron el plazo más el margen del cierre (un turno colgado): se detienen.
        for run in await self.jobs.runs((st.EN_CURSO,)):
            if run["id"] in self._closing:
                continue  # cerrando tras un corte: ya entrega lo que tiene
            if run["vence"] and st.parse(run["vence"]) + HARD_STOP_GRACE < st.now():
                self._closing.add(run["id"])
                task = asyncio.create_task(self._hard_stop(run), name=f"cierre-{run['id']}")
                self._watchers.add(task)
                task.add_done_callback(self._watchers.discard)
            elif not self.turns.running(run["hilo"]) and run["id"] not in self._waiting:
                await self.launch(run)
        # 4. Las que están en cola, hasta el máximo de concurrentes.
        busy = len(await self.jobs.runs((st.EN_CURSO,)))
        for run in await self.jobs.runs((st.EN_COLA,)):
            if busy >= self.config.concurrentes:
                break
            if self.turns.running(run["hilo"]):
                continue  # la conversación aún termina el turno de la aprobación
            await self.launch(run)
            busy += 1

    # --- ejecutar ------------------------------------------------------------------

    async def launch(self, run: dict) -> Turn | None:
        fresh = not run.get("inicio")  # aún no empezó (la conversación puede tener historia)
        vence = await self.jobs.start_run(run)
        config = {"configurable": {"thread_id": run["hilo"]}}
        state = await self.rt.agent.aget_state(config)
        messages = list(state.values.get("messages", []))
        if fresh and state.next:
            # La conversación original tiene una aprobación pendiente: la tarea espera.
            await self.jobs.update_run(run["id"], estado=st.EN_COLA, inicio=None, vence=None)
            return None
        if fresh or not messages:
            prompt = job_prompt(run)
            turn_input: Any = {"messages": [HumanMessage(prompt)]}
            user_message: str | None = prompt
        elif state.next:
            turn_input, user_message = None, None  # retoma desde el último checkpoint
        else:
            await self._settle(run)  # ya había terminado antes del reinicio
            return None
        log.info(
            "Tarea %s: %s (vence %s)",
            run["id"],
            "empieza" if turn_input else "se retoma desde el checkpoint",
            vence.isoformat(timespec="seconds"),
        )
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
        budget = st.limits_of(run).get("tokens") or self.config.presupuesto_tokens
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
                if loop.time() < deadline - 1:
                    raise  # el stream del modelo se colgó: es un corte, no el plazo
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
                    log.warning("Tarea %s: error en el turno: %s", run["id"], error)
            current = await self.jobs.run(run["id"]) or run
            if current["estado"] not in st.ACTIVOS or run["id"] in self._closing:
                return  # ya se cerró (cancelada) o la cierra el freno duro
            if stopped:
                await self._finish(current, st.CANCELADA)
            elif error and self._retry_network(current, turn):
                return
            elif error:
                if is_offline_error(turn.exception):
                    error = "Sin conexión con OpenAI (internet o VPN). Pulsa «Reintentar»."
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
        exc = turn.exception
        if not is_offline_error(exc):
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

    async def _hard_stop(self, run: dict) -> None:
        """El turno pasó el plazo y el margen del cierre (colgado, o el cierre no llegó a
        escribir): se detiene y se pide una última vez el resultado con lo que ya reunió."""
        try:
            log.warning("Tarea %s: superó el plazo y el margen del cierre; se detiene", run["id"])
            text = await self._last_answer(run["hilo"])
            if not text:
                await self.turns.stop(run["hilo"])  # el vigilante no la toca: está en _closing
                try:
                    async for _ in self._wrap_up(run, "plazo"):
                        pass
                except Exception:
                    log.exception("Tarea %s: el cierre forzado falló", run["id"])
                text = await self._last_answer(run["hilo"])
            if not text:
                text = await self._write_preliminary(run, "plazo")
            await self._finish(run, st.TERMINADA, resultado=text[:600])
            await self.turns.stop(run["hilo"])
        finally:
            self._closing.discard(run["id"])

    async def _since_prompt(self, hilo: str) -> list:
        """Los mensajes desde la instrucción de la tarea (en la conversación original hay
        historia previa que no es resultado de la tarea)."""
        state = await self.rt.agent.aget_state({"configurable": {"thread_id": hilo}})
        messages = list(state.values.get("messages", []))
        for i in range(len(messages) - 1, -1, -1):
            m = messages[i]
            if isinstance(m, HumanMessage) and str(m.content).startswith(JOB_PREFIXES):
                return messages[i:]
        return messages

    async def _last_answer(self, hilo: str) -> str:
        for m in reversed(await self._since_prompt(hilo)):
            if isinstance(m, AIMessage) and m.text and not m.tool_calls:
                return m.text
        return ""

    async def _settle(self, run: dict) -> None:
        """Terminó un turno sin error: o espera una aprobación, o la tarea está hecha."""
        if await self.pending(run["hilo"]):
            await self.jobs.update_run(run["id"], estado=st.ESPERANDO)
            return
        messages = await self._since_prompt(run["hilo"])
        last = next((m for m in reversed(messages) if isinstance(m, AIMessage) and m.text), None)
        if last is None:
            # Sin ninguna respuesta (el cierre no llegó a redactar): resultado preliminar con
            # lo que alcanzó a consultar, sin el modelo.
            text = await self._write_preliminary(run, "plazo")
            await self._finish(run, st.TERMINADA, resultado=text[:RESULT_CHARS])
            return
        await self._finish(run, st.TERMINADA, resultado=last.text[:RESULT_CHARS])

    async def _write_preliminary(self, run: dict, reason: str) -> str:
        """Escribe en la conversación el resultado preliminar armado sin el modelo."""
        text = preliminary_from_sources(await self._since_prompt(run["hilo"]), reason)
        config = {"configurable": {"thread_id": run["hilo"]}}
        try:
            await self.rt.agent.aupdate_state(config, {"messages": [AIMessage(text)]})
        except Exception:
            log.exception("Tarea %s: no se pudo escribir el resultado preliminar", run["id"])
        log.info("Tarea %s: resultado preliminar sin el modelo", run["id"])
        return text

    async def _finish(self, run: dict, estado: str, **fields) -> None:
        log.info("Tarea %s → %s %s", run["id"], estado, fields.get("error") or "")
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

    async def retry(self, run_id: str) -> dict | None:
        """Vuelve a lanzar una ejecución fallida o cancelada (p. ej. sin internet): una
        ejecución nueva de la misma tarea, con su plazo completo."""
        run = await self.jobs.run(run_id)
        if not run or run["estado"] not in (st.FALLIDA, st.CANCELADA):
            return None
        job = await self.jobs.get(run["tarea_id"])
        if job is None:
            return None
        if job.get("hilo_origen") and await self.jobs.active_run_by_thread(job["hilo_origen"]):
            return None  # ya hay otra en marcha en esa conversación
        new = await self.jobs.new_run(job)
        if new["hilo"] != job.get("hilo_origen"):
            await self.rt.threads.touch(new["hilo"], f"Tarea: {job['titulo']}")
        self._retries.pop(run_id, None)
        log.info("Tarea %s: reintento manual de %s", new["id"], run_id)
        self.wake()
        return new

    async def resumed_after_approval(self, hilo: str) -> dict | None:
        """La ejecución de este hilo, si es una tarea que esperaba aprobación."""
        run = await self.jobs.run_by_thread(hilo)
        if run and run["estado"] == st.ESPERANDO:
            await self.jobs.update_run(run["id"], estado=st.EN_CURSO)
            return run
        return None
