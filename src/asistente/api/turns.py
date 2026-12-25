"""Turnos del asistente en segundo plano, independientes de la conexión del navegador.

Un turno corre como tarea propia y guarda sus eventos. Quien lo inició, u otra pestaña tras
recargar, se suscribe y recibe todo desde el principio y luego lo nuevo en vivo. Cerrar la
pestaña, recargar o cambiar de vista ya no corta el turno; solo lo detiene `stop()`.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

from fastapi.sse import ServerSentEvent

from asistente.generated import current_turn

log = logging.getLogger(__name__)

KEEP_FINISHED_S = 120
PING_EVERY_S = 15  # un turno terminado sigue disponible para quien se reconecte


@dataclass
class Turn:
    thread_id: str
    base: int  # mensajes del hilo antes de este turno
    user_message: str | None  # el mensaje del usuario (None al reanudar una aprobación)
    events: list[ServerSentEvent] = field(default_factory=list)
    done: bool = False
    finished_at: float | None = None
    task: asyncio.Task | None = None
    exception: BaseException | None = None  # el error, si el turno falló
    _changed: asyncio.Event = field(default_factory=asyncio.Event)

    def push(self, event: ServerSentEvent) -> None:
        self.events.append(event)
        self._changed.set()

    async def follow(self) -> AsyncIterator[ServerSentEvent | None]:
        """Todos los eventos del turno, desde el primero, y los nuevos hasta que termine."""
        i = 0
        while True:
            while i < len(self.events):
                yield self.events[i]
                i += 1
            if self.done:
                return
            self._changed.clear()
            if i < len(self.events) or self.done:
                continue
            try:
                await asyncio.wait_for(self._changed.wait(), PING_EVERY_S)
            except TimeoutError:
                yield None  # latido: mantiene viva la conexión en pasos largos


class TurnRegistry:
    def __init__(self) -> None:
        self._turns: dict[str, Turn] = {}

    def get(self, thread_id: str) -> Turn | None:
        self._prune()
        return self._turns.get(thread_id)

    def running(self, thread_id: str) -> bool:
        turn = self.get(thread_id)
        return bool(turn and not turn.done)

    def start(
        self,
        thread_id: str,
        base: int,
        user_message: str | None,
        produce: Callable[[], AsyncIterator[ServerSentEvent]],
        error_message: str,
    ) -> Turn:
        if self.running(thread_id):
            raise RuntimeError("turno en curso")
        turn = Turn(thread_id, base, user_message)
        turn.push(ServerSentEvent(event="thread", data={"id": thread_id}))

        async def run() -> None:
            current_turn.set(uuid.uuid4().hex)
            try:
                async for event in produce():
                    turn.push(event)
            except asyncio.CancelledError:
                turn.push(ServerSentEvent(event="stopped", data={}))
            except Exception as exc:  # noqa: BLE001 - el error se informa al usuario
                turn.exception = exc
                log.exception("Fallo en el turno del hilo %s", thread_id)
                message = explain(exc, error_message)
                turn.push(ServerSentEvent(event="error", data={"message": message}))
            finally:
                turn.done = True
                turn.finished_at = time.monotonic()
                turn.push(ServerSentEvent(event="done", data={}))

        turn.task = asyncio.create_task(run(), name=f"turno-{thread_id}")
        self._turns[thread_id] = turn
        return turn

    async def stop(self, thread_id: str) -> bool:
        turn = self.get(thread_id)
        if not turn or turn.done or not turn.task:
            return False
        turn.task.cancel()
        await asyncio.gather(turn.task, return_exceptions=True)
        return True

    def running_ids(self) -> set[str]:
        self._prune()
        return {t for t, turn in self._turns.items() if not turn.done}

    async def aclose(self) -> None:
        for turn in list(self._turns.values()):
            if turn.task and not turn.done:
                turn.task.cancel()
        tasks = [t.task for t in self._turns.values() if t.task]
        await asyncio.gather(*tasks, return_exceptions=True)

    def _prune(self) -> None:
        now = time.monotonic()
        for tid, turn in list(self._turns.items()):
            if turn.done and turn.finished_at and now - turn.finished_at > KEEP_FINISHED_S:
                del self._turns[tid]


def explain(exc: BaseException, fallback: str) -> str:
    """Mensaje claro para los fallos del modelo (spec 14, «Fallos»): cuota agotada, límite
    de peticiones, clave inválida, sin conexión o error del proveedor. Se reconoce por el
    nombre de la clase y el código HTTP, sin depender de un proveedor concreto."""
    name = type(exc).__name__
    status = getattr(exc, "status_code", None)
    text = str(exc).lower()
    if "ratelimit" in name.lower() or status == 429:
        if "insufficient_quota" in text or "quota" in text or "billing" in text:
            return (
                "Se agotó la cuota o el saldo del modelo. Revisa la facturación del proveedor; "
                "lo local (agenda, briefing, HUD) sigue disponible."
            )
        return "El modelo está limitando las peticiones. Intenta de nuevo en un minuto."
    if (
        "authentication" in name.lower()
        or "permissiondenied" in name.lower()
        or status
        in (
            401,
            403,
        )
    ):
        return "La clave del modelo no es válida o no tiene permiso. Revisa el Llavero."
    if "connection" in name.lower() or "timeout" in name.lower() or "connecterror" in name.lower():
        return "No hay conexión con el modelo. Revisa la red o la VPN e intenta de nuevo."
    if "internalserver" in name.lower() or (isinstance(status, int) and status >= 500):
        return "El proveedor del modelo respondió con un error temporal. Intenta de nuevo."
    return fallback
