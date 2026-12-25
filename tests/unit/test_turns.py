"""Turnos en segundo plano: el navegador puede irse y volver sin cortar al asistente."""

import asyncio

from fastapi.sse import ServerSentEvent

from asistente.api.turns import TurnRegistry


def producer(gate: asyncio.Event, log: list[str]):
    async def produce():
        yield ServerSentEvent(event="token", data={"text": "Hola"})
        await gate.wait()
        log.append("terminó")
        yield ServerSentEvent(event="token", data={"text": " mundo"})

    return produce


async def names(turn, limit=None):
    out = []
    async for e in turn.follow():
        if e is None:
            continue
        out.append(e.event)
        if limit and len(out) == limit:
            break
    return out


async def test_turn_survives_disconnect_and_replays_on_reconnect():
    reg, gate, log = TurnRegistry(), asyncio.Event(), []
    turn = reg.start("h1", 0, "hola", producer(gate, log), "falló")
    # El navegador lee dos eventos y se va (recarga, cambio de vista…).
    assert await names(turn, limit=2) == ["thread", "token"]
    assert reg.running("h1") and reg.running_ids() == {"h1"}
    gate.set()
    # Otra conexión recibe todo desde el principio, sin perder ni duplicar nada.
    again = reg.get("h1")
    assert await names(again) == ["thread", "token", "token", "done"]
    assert log == ["terminó"] and not reg.running("h1")


async def test_stop_cancels_and_a_second_turn_is_refused():
    reg, gate = TurnRegistry(), asyncio.Event()
    reg.start("h1", 0, "hola", producer(gate, []), "falló")
    try:
        reg.start("h1", 0, "otra", producer(gate, []), "falló")
        raise AssertionError("debía rechazar un segundo turno en el mismo hilo")
    except RuntimeError:
        pass
    await asyncio.sleep(0)
    assert await reg.stop("h1")
    assert await names(reg.get("h1")) == ["thread", "token", "stopped", "done"]
    assert not await reg.stop("h1")


async def test_errors_are_reported_to_followers():
    async def broken():
        yield ServerSentEvent(event="token", data={"text": "a"})
        raise ValueError("x")

    reg = TurnRegistry()
    turn = reg.start("h1", 0, None, broken, "El asistente falló en este turno.")
    events = [e for e in [e async for e in turn.follow()] if e is not None]
    assert [e.event for e in events] == ["thread", "token", "error", "done"]
    assert events[2].data["message"] == "El asistente falló en este turno."


def test_model_failures_are_explained_to_the_user():
    """Spec 14, «Fallos»: cuota, límite, clave, red y error del proveedor, con mensaje claro."""
    from asistente.api.turns import explain

    def err(name, message="", status=None):
        cls = type(name, (Exception,), {})
        e = cls(message)
        if status is not None:
            e.status_code = status
        return e

    fb = "El asistente falló."
    assert "cuota" in explain(err("RateLimitError", "insufficient_quota", 429), fb)
    assert "limitando" in explain(err("RateLimitError", "too many", 429), fb)
    assert "clave" in explain(err("AuthenticationError", status=401), fb)
    assert "conexión" in explain(err("APIConnectionError"), fb)
    assert "conexión" in explain(err("ConnectError"), fb)
    assert "temporal" in explain(err("InternalServerError", status=503), fb)
    assert explain(ValueError("otra cosa"), fb) == fb
