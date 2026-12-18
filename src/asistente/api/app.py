"""Backend FastAPI: chat por SSE, conversaciones, estado e interfaz web."""

import json
import logging
import secrets
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import BaseModel, Field

from asistente.api.runtime import Runtime, start_runtime
from asistente.settings import Settings, get_settings

log = logging.getLogger(__name__)

RuntimeFactory = Callable[[Settings], Awaitable[Runtime]]
TOKEN_PLACEHOLDER = "__SESSION_TOKEN__"
MAX_MESSAGE_CHARS = 8_000


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    thread_id: str | None = None


def create_app(settings: Settings | None = None, runtime_factory: RuntimeFactory | None = None):
    settings = settings or get_settings()
    factory = runtime_factory or start_runtime
    session_token = secrets.token_urlsafe(32)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.runtime = await factory(settings)
        try:
            yield
        finally:
            await app.state.runtime.aclose()

    app = FastAPI(title="Asistente", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.session_token = session_token

    def runtime(request: Request) -> Runtime:
        return request.app.state.runtime

    def require_token(x_session_token: str = Header(default="")) -> None:
        # Cabecera propia: obliga a un preflight CORS que nadie autoriza (no hay CORS abierto).
        if not secrets.compare_digest(x_session_token, session_token):
            raise HTTPException(status_code=401, detail="Sesión inválida.")

    auth = [Depends(require_token)]

    @app.get("/api/status", dependencies=auth)
    async def status(rt: Runtime = Depends(runtime)) -> dict[str, Any]:
        return {
            "assistant": settings.assistant_name,
            "model": {"provider": rt.main.provider.value, "name": rt.main.name},
            "connectors": [
                {
                    "name": s.name,
                    "state": s.state,
                    "detail": s.detail,
                    "unclassified": s.unclassified,
                }
                for s in rt.connectors.status.values()
            ],
        }

    @app.get("/api/threads", dependencies=auth)
    async def list_threads(rt: Runtime = Depends(runtime)) -> list[dict[str, str]]:
        return [t.__dict__ for t in await rt.threads.list()]

    @app.get("/api/threads/{thread_id}", dependencies=auth)
    async def get_thread(thread_id: str, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
        if not await rt.threads.exists(thread_id):
            raise HTTPException(status_code=404, detail="Conversación no encontrada.")
        state = await rt.agent.aget_state(_config(thread_id))
        return {"id": thread_id, "messages": _serialize(state.values.get("messages", []), rt)}

    @app.post("/api/chat", dependencies=auth, response_class=EventSourceResponse)
    async def chat(
        body: ChatRequest, rt: Runtime = Depends(runtime)
    ) -> AsyncIterator[ServerSentEvent]:
        thread_id = body.thread_id or str(uuid.uuid4())
        await rt.threads.touch(thread_id, body.message)
        yield ServerSentEvent(event="thread", data={"id": thread_id})
        try:
            async for event in _stream_turn(rt, thread_id, body.message):
                yield event
        except Exception:  # noqa: BLE001 - el error se informa al usuario, no se oculta
            log.exception("Fallo en el turno de chat")
            yield ServerSentEvent(
                event="error", data={"message": "El asistente falló en este turno."}
            )
        yield ServerSentEvent(event="done", data={})

    _mount_web(app, settings, session_token)
    return app


def _config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


async def _stream_turn(rt: Runtime, thread_id: str, message: str) -> AsyncIterator:
    stream = rt.agent.astream(
        {"messages": [HumanMessage(message)]},
        _config(thread_id),
        stream_mode=["messages", "updates"],
    )
    async for mode, data in stream:
        if mode == "messages":
            chunk, meta = data
            # Fragmentos (streaming) o mensaje completo (modelos sin streaming).
            if isinstance(chunk, AIMessage) and meta.get("langgraph_node") == "model":
                if chunk.text:
                    yield ServerSentEvent(event="token", data={"text": chunk.text})
            elif isinstance(chunk, ToolMessage):
                yield ServerSentEvent(event="tool_end", data=_tool_end(chunk))
        elif mode == "updates":
            for call in _tool_calls(data):
                connector = rt.connectors.connector_of(call["name"])
                yield ServerSentEvent(event="tool_start", data=call | {"connector": connector})


def _tool_calls(update: dict) -> list[dict]:
    calls = []
    for node_update in (update or {}).values():
        if not isinstance(node_update, dict):
            continue
        for msg in node_update.get("messages", []):
            if isinstance(msg, AIMessage):
                calls += [
                    {"id": c["id"], "name": c["name"], "args": c["args"]} for c in msg.tool_calls
                ]
    return calls


def _tool_end(msg: ToolMessage) -> dict:
    return {
        "id": msg.tool_call_id,
        "name": msg.name,
        "chars": len(msg.text),
        "ok": msg.status != "error",
    }


def _serialize(messages: list, rt: Runtime) -> list[dict]:
    out: list[dict] = []
    for msg in messages:
        if isinstance(msg, HumanMessage):
            out.append({"role": "user", "text": msg.text})
        elif isinstance(msg, AIMessage):
            tools = [
                {
                    "id": c["id"],
                    "name": c["name"],
                    "args": c["args"],
                    "connector": rt.connectors.connector_of(c["name"]),
                }
                for c in msg.tool_calls
            ]
            out.append({"role": "assistant", "text": msg.text, "tools": tools})
        elif isinstance(msg, ToolMessage):
            out.append({"role": "tool", **_tool_end(msg)})
    return out


def _mount_web(app: FastAPI, settings: Settings, token: str) -> None:
    dist = settings.web_dist
    index = dist / "index.html"
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def home() -> str:
        if not index.exists():
            return (
                "<p>La interfaz no está compilada. Ejecuta <code>npm --prefix web run build"
                "</code> o usa la imagen de Docker.</p>"
            )
        return index.read_text(encoding="utf-8").replace(TOKEN_PLACEHOLDER, json.dumps(token)[1:-1])


def app_factory() -> FastAPI:
    return create_app()
