"""Backend FastAPI: chat por SSE, conversaciones, estado e interfaz web."""

import asyncio
import inspect
import json
import logging
import re
import secrets
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Literal
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.sse import ServerSentEvent, format_sse_event
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command
from pydantic import BaseModel, Field

from asistente.api.local_only import LocalOnlyMiddleware
from asistente.api.runtime import Runtime, start_runtime
from asistente.api.turns import Turn, TurnRegistry
from asistente.audit.store import AuditRow, args_summary
from asistente.audit.store import now as audit_now
from asistente.briefing.spoken import MAX_CHARS as SPOKEN_MAX
from asistente.briefing.spoken import spoken_briefing
from asistente.documents.docx_render import render_docx
from asistente.documents.style import Style
from asistente.jobs.runner import JobRunner
from asistente.jobs.store import CANCELADA, FALLIDA
from asistente.jobs.store import parse as parse_iso
from asistente.privacy.engine import StreamRehydrator
from asistente.settings import Settings, get_settings
from asistente.strategy.weekly import as_document
from asistente.voice.dictation import DictationError
from asistente.voice.speech import RATE, SpeechError
from asistente.voice.spoken import APPROVAL, ERROR, FALLBACK, sanitize, spoken_summary

log = logging.getLogger(__name__)

RuntimeFactory = Callable[[Settings], Awaitable[Runtime]]
JOBS_WAIT_S = 25
MAX_DICTATION_BYTES = 6_000_000  # ~3 min de WAV mono de 16 kHz
TOKEN_PLACEHOLDER = "__SESSION_TOKEN__"
MAX_MESSAGE_CHARS = 8_000


class AlignBody(BaseModel):
    proyecto: str = Field(pattern=r"^[0-9]{1,20}$")
    iniciativa: str | None = Field(default=None, pattern=r"^([0-9]{1,3}|ninguna)$")


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    thread_id: str | None = None
    voz: bool = False  # el turno vino de la voz: menos razonamiento (8.2)


class Decision(BaseModel):
    type: Literal["approve", "edit", "reject"]
    args: dict[str, Any] | None = None  # solo para edit
    message: str | None = Field(default=None, max_length=2_000)  # motivo al rechazar

    def to_langchain(self, action: dict) -> dict:
        if self.type == "approve":
            return {"type": "approve"}
        if self.type == "edit":
            if self.args is None:
                raise HTTPException(status_code=400, detail="Editar requiere args.")
            return {"type": "edit", "edited_action": {"name": action["name"], "args": self.args}}
        out: dict = {"type": "reject"}
        if self.message:
            out["message"] = self.message
        return out


class SpeakRequest(BaseModel):
    thread_id: str = Field(min_length=1, max_length=64)


class MemoryEdit(BaseModel):
    texto: str = Field(min_length=3, max_length=1000)
    tipo: str | None = None


class DecisionRequest(BaseModel):
    decisions: list[Decision] = Field(min_length=1)


def create_app(
    settings: Settings | None = None,
    runtime_factory: RuntimeFactory | None = None,
    background_start: bool = False,
):
    """`background_start`: el servidor escucha de inmediato y muestra la pantalla de arranque
    mientras se conectan los servicios (así lo usa el contenedor)."""
    settings = settings or get_settings()
    factory = runtime_factory or start_runtime
    session_token = secrets.token_urlsafe(32)
    boot = {"listo": False, "paso": "Iniciando", "error": None, "memoria": None}

    def progress(text: str) -> None:
        boot["paso"] = text
        log.info("Arranque: %s", text)

    turns = TurnRegistry()

    async def open_runtime(app: FastAPI) -> None:
        if background_start:
            progress("Esperando la red")
            await wait_for_dns(settings)
        if "progress" in inspect.signature(factory).parameters:
            app.state.runtime = await factory(settings, progress=progress)
        else:
            app.state.runtime = await factory(settings)
        rt = app.state.runtime
        if rt.jobs is not None:
            app.state.jobs = JobRunner(
                rt,
                rt.jobs,
                rt.job_config,
                turns,
                lambda hilo, turn_input, extra: _stream_turn(rt, hilo, turn_input, extra),
                lambda hilo: _pending(rt, hilo),
            )
            app.state.jobs.start()
        if rt.briefing is not None:
            rt.briefing.start()  # briefing diario a BRIEFING_TIME (9.1)
        # Los embeddings se comprueban una sola vez: si no estaban, `asistente launch` reinicia.
        memory = (getattr(rt, "memory_status", None) or {}).get("ok")
        boot.update(listo=True, paso="Listo", memoria=memory)

    async def close_runtime(app: FastAPI) -> None:
        if app.state.jobs is not None:
            await app.state.jobs.stop()
        await turns.aclose()
        if app.state.runtime is not None and app.state.runtime.briefing is not None:
            await app.state.runtime.briefing.stop()
        if app.state.runtime is not None:
            await app.state.runtime.aclose()

    async def lifecycle(app: FastAPI, stop: asyncio.Event) -> None:
        # Abrir y cerrar en la misma tarea: las sesiones MCP (anyio) lo exigen.
        try:
            await open_runtime(app)
        except Exception as exc:
            log.exception("Fallo al arrancar el asistente")
            boot["error"] = f"{type(exc).__name__}: {exc}"[:300]
            return
        try:
            await stop.wait()
        finally:
            await close_runtime(app)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.runtime = None
        app.state.jobs = None
        if not background_start:
            await open_runtime(app)
            try:
                yield
            finally:
                await close_runtime(app)
            return
        stop = asyncio.Event()
        task = asyncio.create_task(lifecycle(app, stop), name="arranque")
        try:
            yield
        finally:
            stop.set()
            if not boot["listo"]:
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    app = FastAPI(title="Asistente", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.session_token = session_token
    # Solo desde la propia Mac: Host y Origin locales (contra DNS rebinding y CSRF).
    app.add_middleware(LocalOnlyMiddleware, extra_hosts=frozenset(settings.allowed_hosts))

    def runtime(request: Request) -> Runtime:
        rt = request.app.state.runtime
        if rt is None:
            raise HTTPException(status_code=503, detail="El asistente está arrancando.")
        return rt

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        """Sin sesión a propósito: la pantalla de arranque lo consulta (no revela datos)."""
        return {**boot, "asistente": settings.assistant_name}

    def require_token(x_session_token: str = Header(default="")) -> None:
        # Cabecera propia: obliga a un preflight CORS que nadie autoriza (no hay CORS abierto).
        if not secrets.compare_digest(x_session_token, session_token):
            raise HTTPException(status_code=401, detail="Sesión inválida.")

    auth = [Depends(require_token)]

    @app.get("/api/hud", dependencies=auth)
    async def hud(rt: Runtime = Depends(runtime), fresh: bool = False) -> dict[str, Any]:
        """Paneles del modo HUD (10.2): agenda de hoy y compromisos abiertos, sin modelo."""
        if rt.hud is None:
            raise HTTPException(503, "El HUD no está disponible.")
        return await rt.hud.snapshot(fresh)

    @app.get("/api/briefing", dependencies=auth)
    async def briefing(rt: Runtime = Depends(runtime), fecha: str | None = None) -> dict[str, Any]:
        """Briefing del día (9.1): el último, o el de `fecha` (AAAA-MM-DD), y los días guardados."""
        if rt.briefing is None:
            raise HTTPException(503, "El briefing no está disponible.")
        content = await (rt.briefing.store.get(fecha) if fecha else rt.briefing.latest())
        return {"briefing": content, "fechas": await rt.briefing.store.dates()}

    @app.post("/api/briefing/run", dependencies=auth)
    async def briefing_run(rt: Runtime = Depends(runtime)) -> dict[str, Any]:
        """Genera el briefing ahora (reemplaza el de hoy)."""
        if rt.briefing is None:
            raise HTTPException(503, "El briefing no está disponible.")
        content = await rt.briefing.generate()
        await _audit_job(rt, "generar_briefing", content["fecha"])
        return {"briefing": content, "fechas": await rt.briefing.store.dates()}

    @app.post("/api/briefing/speak", dependencies=auth)
    async def briefing_speak(rt: Runtime = Depends(runtime)) -> StreamingResponse:
        """«Escúchalo» (9.1): el último briefing en voz, solo con conteos y sin nombres
        (armado sin el modelo; ver briefing/spoken.py). PCM 16 bits mono, en trozos."""
        if rt.speech is None:
            raise HTTPException(503, "La voz no está configurada.")
        if rt.briefing is None:
            raise HTTPException(503, "El briefing no está disponible.")
        content = await rt.briefing.latest()
        if content is None:
            raise HTTPException(404, "Todavía no hay briefing.")
        # Defensa adicional: el filtro de la voz descarta frases con cifras o fichas.
        text = sanitize(spoken_briefing(content, datetime.now(rt.briefing.tz)), SPOKEN_MAX)
        ready: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        ready.set_result(text)
        stream = rt.speech.stream(ready)
        try:
            first = await anext(stream)
        except (StopAsyncIteration, SpeechError) as exc:
            raise HTTPException(502, "La síntesis de voz no respondió.") from exc

        async def body_bytes():
            yield first
            try:
                async for chunk in stream:
                    yield chunk
            except SpeechError:
                log.warning("La síntesis de voz se cortó")

        return StreamingResponse(
            body_bytes(),
            media_type="audio/pcm",
            headers={"X-Voz-Texto": quote(text), "X-Voz-Rate": str(RATE)},
        )

    @app.get("/api/compromisos", dependencies=auth)
    async def compromisos(rt: Runtime = Depends(runtime), dias: int = 60) -> dict[str, Any]:
        """Compromisos de reuniones cruzados con Asignaciones (9.2), en vivo y sin modelo."""
        if rt.followup is None:
            raise HTTPException(503, "El cruce de compromisos no está disponible.")
        return await rt.followup.review(max(1, min(dias, 120)))

    @app.post("/api/compromisos/{cid}/no-aplica", dependencies=auth)
    async def compromiso_no_aplica(cid: str, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
        """El usuario indica que un compromiso no necesita tarea: deja de aparecer."""
        if rt.followup is None:
            raise HTTPException(503, "El cruce de compromisos no está disponible.")
        if not re.fullmatch(r"[0-9a-f]{16}", cid):
            raise HTTPException(400, "Identificador inválido.")
        await rt.followup.reviews.dismiss(cid)
        await _audit_job(rt, "compromiso_no_aplica", cid)
        return {"ok": True}

    @app.delete("/api/compromisos/{cid}/no-aplica", dependencies=auth)
    async def compromiso_restaurar(cid: str, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
        if rt.followup is None:
            raise HTTPException(503, "El cruce de compromisos no está disponible.")
        if not re.fullmatch(r"[0-9a-f]{16}", cid):
            raise HTTPException(400, "Identificador inválido.")
        await rt.followup.reviews.restore(cid)
        await _audit_job(rt, "compromiso_restaurado", cid)
        return {"ok": True}

    # --- procesamiento estratégico (H10) ---------------------------------------------

    def _strategy(rt: Runtime):
        if rt.strategy is None:
            raise HTTPException(503, "El procesamiento estratégico no está disponible.")
        return rt.strategy

    @app.get("/api/estrategia", dependencies=auth)
    async def estrategia(rt: Runtime = Depends(runtime), fresh: bool = False) -> dict[str, Any]:
        """Agenda sugerida, radar, alineación, tiempo y personas (sin modelo)."""
        return await _strategy(rt).view(fresh=fresh)

    @app.post("/api/estrategia/{sid}/descartar", dependencies=auth)
    async def estrategia_descartar(sid: str, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
        """Una sugerencia de agenda que no aplica: no se vuelve a proponer."""
        service = _strategy(rt)
        if not re.fullmatch(r"[0-9a-f]{16}", sid):
            raise HTTPException(400, "Identificador inválido.")
        await service.dismiss(sid)
        await _audit_job(rt, "sugerencia_descartada", sid)
        return {"ok": True}

    @app.delete("/api/estrategia/{sid}/descartar", dependencies=auth)
    async def estrategia_restaurar(sid: str, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
        service = _strategy(rt)
        if not re.fullmatch(r"[0-9a-f]{16}", sid):
            raise HTTPException(400, "Identificador inválido.")
        await service.restore(sid)
        await _audit_job(rt, "sugerencia_restaurada", sid)
        return {"ok": True}

    @app.post("/api/estrategia/alineacion", dependencies=auth)
    async def estrategia_alinear(body: AlignBody, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
        """Fija (o quita) la iniciativa del PMTI de un proyecto; «ninguna» = no apunta a ninguna."""
        service = _strategy(rt)
        await service.fix_alignment(body.proyecto, body.iniciativa)
        await _audit_job(rt, "alineacion_fijada", f"{body.proyecto}->{body.iniciativa or '-'}")
        return {"ok": True}

    @app.get("/api/semana", dependencies=auth)
    async def semana(rt: Runtime = Depends(runtime), fresh: bool = False) -> dict[str, Any]:
        """Revisión semanal (H10 entrega 2), sin modelo."""
        return await _strategy(rt).weekly(fresh=fresh)

    @app.post("/api/semana/documento", dependencies=auth)
    async def semana_documento(rt: Runtime = Depends(runtime)) -> dict[str, Any]:
        """La revisión semanal en Word (sin modelo), con PDF para el visor si hay sandbox."""
        if rt.files is None:
            raise HTTPException(503, "Los documentos no están disponibles.")
        review = await _strategy(rt).weekly()
        if not review.get("ok"):
            raise HTTPException(503, review.get("detalle") or "Sin revisión semanal.")
        doc = as_document(review)
        owner = (rt.privacy.config.owner_names or [""])[0]
        today = datetime.now(ZoneInfo(rt.settings.timezone)).date()
        source = await asyncio.to_thread(
            render_docx, doc, Style.load(rt.settings.config_dir), {}, today, owner
        )
        stem = doc.nombre_archivo or "revision-semanal"
        meta = rt.files.save(f"{stem}.docx", source, "documento", None, serie=stem)
        entry = {**meta.public(), "tipo": "documento"}
        if rt.sandbox is not None:
            try:
                converted = await rt.sandbox.convert(f"{stem}.docx", source, ["pdf"])
                pdf = converted.get(f"{stem}.pdf")
                if pdf:
                    entry["pdf"] = rt.files.save(f"{stem}.pdf", pdf, "pdf_visor", None).id
            except Exception as exc:  # sin vista previa, el Word igual se entrega
                log.warning("Revisión semanal: sin PDF para el visor: %s", exc)
        await _audit_job(rt, "revision_semanal_exportada", meta.nombre)
        return entry

    @app.get("/api/portafolio", dependencies=auth)
    async def portafolio(rt: Runtime = Depends(runtime), fresh: bool = False) -> dict[str, Any]:
        """Portafolio de Proyectos GITA y GSI para los gráficos del HUD (sin modelo)."""
        if rt.briefing is None:
            raise HTTPException(503, "El portafolio no está disponible.")
        return await rt.briefing.portfolio_view(fresh)

    @app.get("/api/voice/ack", dependencies=auth)
    async def voice_ack(rt: Runtime = Depends(runtime)) -> Response:
        """Acuse inmediato (8.2): una frase genérica ya sintetizada, sin datos del usuario."""
        if rt.ack is None:
            raise HTTPException(503, "La voz no está configurada.")
        try:
            pcm = await rt.ack.clip()
        except Exception as exc:
            raise HTTPException(502, "No se pudo preparar el acuse.") from exc
        return Response(
            pcm,
            media_type="audio/pcm",
            headers={"X-Voz-Rate": str(RATE), "Cache-Control": "no-store"},
        )

    @app.post("/api/voice/speak", dependencies=auth)
    async def voice_speak(body: SpeakRequest, rt: Runtime = Depends(runtime)) -> StreamingResponse:
        """Respuesta hablada del último turno (8.2): resumen genérico, sin nombres ni cifras
        (11.2), sintetizado por la Realtime API. PCM 16 bits mono 24 kHz, en trozos."""
        if rt.speech is None:
            raise HTTPException(503, "La voz no está configurada.")
        if not await rt.threads.exists(body.thread_id):
            raise HTTPException(404, "Conversación no encontrada.")
        if turns.running(body.thread_id):
            raise HTTPException(409, "El turno sigue en curso.")
        started = time.monotonic()

        async def prepare() -> str:
            if await _pending(rt, body.thread_id):
                return APPROVAL
            answer = await _last_turn_answer(rt, body.thread_id)
            try:
                model = (rt.fast or rt.main).model
                return await spoken_summary(answer, body.thread_id, rt.privacy, model)
            except Exception:
                log.exception("No se pudo preparar la respuesta hablada")
                return FALLBACK if answer else ERROR

        # El resumen y la conexión de voz se preparan a la vez.
        summary = asyncio.ensure_future(prepare())
        stream = rt.speech.stream(summary)
        try:
            first = await anext(stream)
        except (StopAsyncIteration, SpeechError) as exc:
            summary.cancel()
            raise HTTPException(502, "La síntesis de voz no respondió.") from exc
        text = summary.result()
        log.info("Voz: primer audio %.2f s tras pedirla", time.monotonic() - started)

        async def body_bytes():
            yield first
            try:
                async for chunk in stream:
                    yield chunk
            except SpeechError:
                log.warning("La síntesis de voz se cortó")

        return StreamingResponse(
            body_bytes(),
            media_type="audio/pcm",
            headers={"X-Voz-Texto": quote(text), "X-Voz-Rate": str(RATE)},
        )

    @app.post("/api/transcribe", dependencies=auth)
    async def transcribe(request: Request, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
        """Dictado local (8.3): WAV mono de 16 kHz → texto. Ni el audio ni el texto se
        guardan aquí: el texto vuelve al cuadro del chat para que el usuario lo revise."""
        if rt.dictation is None:
            raise HTTPException(503, "El dictado local no está configurado.")
        body = await request.body()
        if len(body) > MAX_DICTATION_BYTES:
            raise HTTPException(413, "El dictado es demasiado largo.")
        try:
            return {"texto": await rt.dictation.transcribe(body)}
        except DictationError as exc:
            raise HTTPException(
                422 if "WAV" in str(exc) or "supera" in str(exc) else 503, str(exc)
            ) from exc

    @app.get("/api/status", dependencies=auth)
    async def status(rt: Runtime = Depends(runtime)) -> dict[str, Any]:
        detector = rt.privacy.detector
        if (
            rt.privacy.enabled
            and hasattr(detector, "health")
            and (not detector.ok or detector.degraded)
        ):
            await detector.health()  # vuelve a probar si Qwen estaba caído
        return {
            "dictation": await rt.dictation.health() if rt.dictation else {"ok": False},
            "voice": {
                "ok": rt.speech is not None,
                "proveedor": getattr(rt.speech, "provider", "openai") if rt.speech else None,
                "modelo": rt.speech.model if rt.speech else None,
            },
            "sandbox": await _sandbox_status(rt),
            "privacy": rt.privacy.status(),
            "storage": {"database": rt.database, "memory": rt.memory_status},
            "assistant": settings.assistant_name,
            # Nombre de pila del dueño para el saludo (config/privacy.yaml → owner.names).
            "user": (rt.privacy.config.owner_names or [""])[0].split(" ")[0] or None,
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
    async def list_threads(rt: Runtime = Depends(runtime)) -> list[dict[str, Any]]:
        running = turns.running_ids()
        return [t.__dict__ | {"running": t.id in running} for t in await rt.threads.list()]

    @app.get("/api/threads/{thread_id}", dependencies=auth)
    async def get_thread(thread_id: str, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
        if not await rt.threads.exists(thread_id):
            raise HTTPException(status_code=404, detail="Conversación no encontrada.")
        state = await rt.agent.aget_state(_config(thread_id))
        messages = list(state.values.get("messages", []))
        turn = turns.get(thread_id)
        if turn and not turn.done:
            # Turno en curso: el historial llega hasta su inicio y el resto se sigue en vivo
            # por /stream (así no se duplica lo que el turno ya produjo).
            messages = messages[: turn.base]
            if turn.user_message is not None:
                messages.append(HumanMessage(turn.user_message))
            return {
                "id": thread_id,
                "messages": _serialize(messages, rt),
                "pending_approval": None,
                "running": True,
            }
        return {
            "id": thread_id,
            "messages": _serialize(messages, rt),
            "pending_approval": await _pending(rt, thread_id),
            "running": False,
        }

    @app.get("/api/threads/{thread_id}/stream", dependencies=auth)
    async def follow_thread(thread_id: str) -> StreamingResponse:
        turn = turns.get(thread_id)
        if turn is None:
            raise HTTPException(status_code=404, detail="No hay un turno en curso.")
        return StreamingResponse(_follow(turn), media_type="text/event-stream")

    @app.post("/api/threads/{thread_id}/stop", dependencies=auth)
    async def stop_thread(thread_id: str) -> dict[str, bool]:
        return {"stopped": await turns.stop(thread_id)}

    @app.get("/api/approvals", dependencies=auth)
    async def list_approvals(rt: Runtime = Depends(runtime)) -> list[dict[str, Any]]:
        pending = []
        for thread in await rt.threads.list():
            approval = await _pending(rt, thread.id)
            if approval and not await _closed_job(rt, thread.id):
                pending.append({"thread_id": thread.id, "title": thread.title, **approval})
        return pending

    @app.post("/api/approvals/{thread_id}", dependencies=auth)
    async def decide(
        thread_id: str, body: DecisionRequest, rt: Runtime = Depends(runtime)
    ) -> StreamingResponse:
        # Se valida antes de abrir el flujo: así un rechazo responde 400/404/409 de verdad.
        approval = await _pending(rt, thread_id)
        if not approval or await _closed_job(rt, thread_id):
            raise HTTPException(status_code=404, detail="No hay aprobación pendiente.")
        actions = approval["actions"]
        if len(body.decisions) != len(actions):
            raise HTTPException(status_code=400, detail=f"Se esperaban {len(actions)} decisiones.")
        decisions = []
        for action, decision in zip(actions, body.decisions, strict=True):
            resolved = decision.to_langchain(action)
            args = resolved.get("edited_action", {}).get("args", action["args"])
            if resolved["type"] != "reject":
                reason = await rt.guard.check(action["name"], args) if rt.guard else None
                if reason:
                    raise HTTPException(status_code=409, detail=f"No se puede aprobar: {reason}")
            decisions.append((action, decision, resolved, args))

        for action, decision, resolved, args in decisions:
            await rt.audit.add(
                AuditRow(
                    ts=audit_now(),
                    thread_id=thread_id,
                    connector=action.get("connector"),
                    tool=action["name"],
                    args=args_summary(args),
                    kind="decision",
                    status=resolved["type"],
                    note=decision.message,
                )
            )
        resume = Command(resume={"decisions": [d[2] for d in decisions]})

        if turns.running(thread_id):
            raise HTTPException(status_code=409, detail="El asistente sigue trabajando.")
        state = await rt.agent.aget_state(_config(thread_id))
        base = len(state.values.get("messages", []))
        runner: JobRunner | None = app.state.jobs
        job_run = await runner.resumed_after_approval(thread_id) if runner else None
        if job_run is not None:
            # Tarea en segundo plano: sigue con sus límites y su seguimiento.
            produce = runner.limited(job_run, parse_iso(job_run["vence"]), resume)
            turn = turns.start(thread_id, base, None, produce, "La tarea falló.")
            runner.watch(job_run, turn)
        else:
            turn = turns.start(
                thread_id,
                base,
                None,
                lambda: _stream_turn(rt, thread_id, resume),
                "El asistente falló al continuar.",
            )
        return StreamingResponse(_follow(turn), media_type="text/event-stream")

    # --- tareas en segundo plano (7.7) -----------------------------------------------

    @app.get("/api/jobs", dependencies=auth)
    async def list_jobs(rt: Runtime = Depends(runtime), since: int | None = None) -> dict[str, Any]:
        """Con `since`, responde cuando algo cambia (o a los 25 s): sondeo largo."""
        if rt.jobs is None:
            return {"ejecuciones": [], "programadas": [], "version": 0}
        if since is not None:
            await rt.jobs.wait_change(since, JOBS_WAIT_S)
        return {
            "ejecuciones": await rt.jobs.runs(limit=50),
            "programadas": await rt.jobs.scheduled(),
            "version": rt.jobs.version,
        }

    @app.post("/api/jobs/{run_id}/cancel", dependencies=auth)
    async def cancel_job(run_id: str, rt: Runtime = Depends(runtime)) -> dict[str, bool]:
        runner: JobRunner | None = app.state.jobs
        ok = bool(runner and await runner.cancel(run_id))
        if ok:
            await _audit_job(rt, "cancelar_tarea", run_id)
        return {"ok": ok}

    @app.post("/api/jobs/{run_id}/retry", dependencies=auth)
    async def retry_job(run_id: str, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
        runner: JobRunner | None = app.state.jobs
        new = await runner.retry(run_id) if runner else None
        if new is None:
            raise HTTPException(409, "No se puede reintentar esta tarea.")
        await _audit_job(rt, "reintentar_tarea", run_id)
        return {"ok": True, "id": new["id"], "hilo": new["hilo"]}

    @app.post("/api/jobs/schedules/{job_id}/cancel", dependencies=auth)
    async def cancel_schedule(job_id: str, rt: Runtime = Depends(runtime)) -> dict[str, bool]:
        ok = bool(rt.jobs and await rt.jobs.deactivate(job_id))
        if ok:
            await _audit_job(rt, "desactivar_tarea_recurrente", job_id)
        return {"ok": ok}

    @app.get("/api/audit", dependencies=auth)
    async def audit_log(
        rt: Runtime = Depends(runtime), thread_id: str | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        return await rt.audit.list(limit=min(limit, 1000), thread_id=thread_id)

    # --- archivos generados (gráficos, tablas, documentos) ----------------------------

    @app.get("/api/files/{file_id}", dependencies=auth)
    async def get_file(file_id: str, rt: Runtime = Depends(runtime)) -> FileResponse:
        found = rt.files.get(file_id) if rt.files else None
        if not found or not found[1].exists():
            raise HTTPException(status_code=404, detail="Archivo no encontrado.")
        meta, path = found
        return FileResponse(
            path,
            media_type=meta.mime,
            filename=meta.nombre,
            content_disposition_type="inline" if meta.inline else "attachment",
            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"},
        )

    # --- búsqueda documental (H4c) ---------------------------------------------------

    @app.get("/api/knowledge", dependencies=auth)
    async def knowledge_status(rt: Runtime = Depends(runtime)) -> dict[str, Any]:
        if rt.indexer is None:
            return {"disponible": False, "fuentes": {}}
        return {"disponible": True, "fuentes": await rt.indexer.status()}

    @app.get("/api/knowledge/documents", dependencies=auth)
    async def knowledge_documents(
        rt: Runtime = Depends(runtime), fuente: str | None = None
    ) -> list[dict[str, Any]]:
        if rt.knowledge is None:
            return []
        return await rt.knowledge.documents(fuente)

    @app.post("/api/knowledge/reindex", dependencies=auth)
    async def knowledge_reindex(rt: Runtime = Depends(runtime)) -> dict[str, bool]:
        if rt.indexer is None:
            raise HTTPException(status_code=503, detail="Búsqueda documental no disponible.")
        rt.indexer.trigger()
        return {"ok": True}

    # --- memoria (7.6): ver, corregir, aprobar y borrar recuerdos ---------------------

    def _bank(rt: Runtime):
        if rt.memory is None:
            raise HTTPException(status_code=503, detail="Memoria no disponible (embeddings).")
        return rt.memory

    async def _audit_memory(rt: Runtime, action: str, memory_id: str) -> None:
        await rt.audit.add(
            AuditRow(audit_now(), None, "memoria", action, memory_id, "decision", "ok")
        )

    @app.get("/api/memories", dependencies=auth)
    async def list_memories(rt: Runtime = Depends(runtime)) -> list[dict[str, Any]]:
        return [m.__dict__ for m in await _bank(rt).list()]

    @app.patch("/api/memories/{memory_id}", dependencies=auth)
    async def edit_memory(
        memory_id: str, body: MemoryEdit, rt: Runtime = Depends(runtime)
    ) -> dict[str, Any]:
        mem = await _bank(rt).update(memory_id, body.texto, body.tipo)
        if not mem:
            raise HTTPException(status_code=404, detail="Recuerdo no encontrado.")
        await _audit_memory(rt, "editar_recuerdo", memory_id)
        return mem.__dict__

    @app.post("/api/memories/{memory_id}/approve", dependencies=auth)
    async def approve_memory(memory_id: str, rt: Runtime = Depends(runtime)) -> dict[str, Any]:
        mem = await _bank(rt).approve(memory_id)
        if not mem:
            raise HTTPException(status_code=404, detail="Recuerdo no encontrado.")
        await _audit_memory(rt, "aprobar_recuerdo", memory_id)
        return mem.__dict__

    @app.delete("/api/memories/{memory_id}", dependencies=auth)
    async def delete_memory(memory_id: str, rt: Runtime = Depends(runtime)) -> dict[str, bool]:
        if not await _bank(rt).delete(memory_id):
            raise HTTPException(status_code=404, detail="Recuerdo no encontrado.")
        await _audit_memory(rt, "borrar_recuerdo", memory_id)
        return {"ok": True}

    @app.post("/api/chat", dependencies=auth)
    async def chat(body: ChatRequest, rt: Runtime = Depends(runtime)) -> StreamingResponse:
        thread_id = body.thread_id or str(uuid.uuid4())
        if turns.running(thread_id):
            raise HTTPException(status_code=409, detail="El asistente sigue trabajando.")
        await rt.threads.touch(thread_id, body.message)
        state = await rt.agent.aget_state(_config(thread_id))
        turn = turns.start(
            thread_id,
            len(state.values.get("messages", [])),
            body.message,
            lambda: _stream_turn(
                rt,
                thread_id,
                {"messages": [HumanMessage(body.message)]},
                {"configurable": {"thread_id": thread_id, "voz": True}} if body.voz else None,
            ),
            "El asistente falló en este turno.",
        )
        # El turno corre aparte: si el navegador se desconecta, sigue y se puede retomar.
        return StreamingResponse(_follow(turn), media_type="text/event-stream")

    _mount_web(app, settings, session_token)
    return app


async def _follow(turn: Turn) -> AsyncIterator[bytes]:
    async for event in turn.follow():
        yield b": ping\n\n" if event is None else _sse(event)


def _sse(event: ServerSentEvent) -> bytes:
    return format_sse_event(
        event=event.event, data_str=json.dumps(event.data, ensure_ascii=False, default=str)
    )


def _config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


EMPTY_ANSWER = "No obtuve respuesta del modelo para esto. Intenta de nuevo o reformula la pregunta."


async def _stream_turn(
    rt: Runtime, thread_id: str, turn: dict | Command | None, extra: dict | None = None
) -> AsyncIterator:
    config = {**_config(thread_id), **(extra or {})}
    stream = rt.agent.astream(turn, config, stream_mode=["messages", "updates"])
    # El texto del modelo llega seudonimizado (11.2): se restaura antes de mostrarlo.
    restore = StreamRehydrator(rt.privacy.vault(thread_id))
    said = False  # si el modelo escribió algo en este turno
    async for mode, data in stream:
        if mode == "messages":
            chunk, meta = data
            if "|" in meta.get("langgraph_checkpoint_ns", ""):
                continue  # mensajes internos de un especialista (supervisor, 7.5)
            # Fragmentos (streaming) o mensaje completo (modelos sin streaming).
            if isinstance(chunk, AIMessage) and meta.get("langgraph_node") == "model":
                text = restore.feed(chunk.text) if chunk.text else ""
                if text:
                    said = True
                    yield ServerSentEvent(event="token", data={"text": text})
            elif isinstance(chunk, ToolMessage):
                yield ServerSentEvent(event="tool_end", data=_tool_end(chunk))
        elif mode == "updates":
            if "__interrupt__" in (data or {}):
                continue  # se informa al terminar, cuando el estado ya quedó guardado
            for call in _tool_calls(data):
                connector = rt.connectors.connector_of(call["name"])
                yield ServerSentEvent(event="tool_start", data=call | {"connector": connector})
    tail = restore.flush()
    if tail:
        said = True
        yield ServerSentEvent(event="token", data={"text": tail})
    approval = await _pending(rt, thread_id)
    if not said and not approval:
        # Respuesta vacía (spec 14, «Fallos»): se dice, en vez de dejar la burbuja en blanco.
        yield ServerSentEvent(event="token", data={"text": EMPTY_ANSWER})
    if approval:
        yield ServerSentEvent(event="approval", data=approval)
    elif rt.extractor is not None:
        # Turno terminado: propuesta de recuerdos en segundo plano (no agrega espera).
        state = await rt.agent.aget_state(_config(thread_id))
        rt.extractor.schedule(thread_id, list(state.values.get("messages", [])))


async def _closed_job(rt: Runtime, thread_id: str) -> bool:
    """Una tarea cancelada o fallida no ofrece su aprobación pendiente."""
    if rt.jobs is None:
        return False
    run = await rt.jobs.run_by_thread(thread_id)
    # Solo en las conversaciones propias de una tarea: una investigación cerrada en la
    # conversación original no bloquea las aprobaciones del chat que siga.
    dedicated = run and run["hilo"] != run.get("hilo_origen")
    return bool(dedicated and run["estado"] in (CANCELADA, FALLIDA))


async def _audit_job(rt: Runtime, action: str, target: str) -> None:
    await rt.audit.add(
        AuditRow(
            ts=audit_now(),
            thread_id=None,
            connector=None,
            tool=action,
            args=target,
            kind="decision",
            status="ok",
        )
    )


async def _last_turn_answer(rt: Runtime, thread_id: str) -> str:
    """El texto final del asistente en el último turno (después del último mensaje del
    usuario), sin las llamadas a herramientas."""
    state = await rt.agent.aget_state(_config(thread_id))
    messages = list(state.values.get("messages", []))
    parts: list[str] = []
    for m in reversed(messages):
        if isinstance(m, HumanMessage):
            break
        if isinstance(m, AIMessage) and m.text and not m.tool_calls:
            parts.append(m.text)
    return parts[0] if parts else ""


async def _pending(rt: Runtime, thread_id: str) -> dict | None:
    """La aprobación pendiente del hilo, con el conector y el aviso de la barrera."""
    state = await rt.agent.aget_state(_config(thread_id))
    for interrupt in state.interrupts or ():
        request = interrupt.value
        if not isinstance(request, dict) or "action_requests" not in request:
            continue
        configs = {c["action_name"]: c for c in request.get("review_configs", [])}
        actions = []
        for action in request["action_requests"]:
            reason = await rt.guard.check(action["name"], action["args"]) if rt.guard else None
            actions.append(
                {
                    "name": action["name"],
                    "args": action["args"],
                    "connector": rt.connectors.connector_of(action["name"]),
                    "allowed": configs.get(action["name"], {}).get(
                        "allowed_decisions", ["approve", "edit", "reject"]
                    ),
                    "blocked_reason": reason,
                    "warnings": rt.guard.warnings(action["name"], action["args"])
                    if rt.guard
                    else [],
                }
            )
        return {"interrupt_id": interrupt.id, "actions": actions}
    return None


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
    out = {
        "id": msg.tool_call_id,
        "name": msg.name,
        "chars": len(msg.text),
        "ok": msg.status != "error",
    }
    artifact = getattr(msg, "artifact", None)
    if isinstance(artifact, dict) and artifact.get("archivos"):
        out["files"] = artifact["archivos"]
    if isinstance(artifact, dict) and artifact.get("consultas"):
        out["sub"] = artifact["consultas"]  # lo que consultó un especialista (7.5)
    return out


async def _sandbox_status(rt: Runtime) -> dict[str, Any]:
    if rt.sandbox is None:
        return {"enabled": False}
    try:
        return {"enabled": True, "ok": True, **await rt.sandbox.status()}
    except Exception as exc:  # noqa: BLE001 - el panel muestra el fallo
        return {"enabled": True, "ok": False, "error": str(exc)}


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
    return create_app(background_start=True)


async def wait_for_dns(settings: Settings, timeout_s: float = 120) -> None:
    """Con la VPN, el DNS de Docker puede tardar hasta un minuto tras crear el contenedor;
    arrancar antes deja conectores caídos y turnos con error de conexión."""
    host = urlparse(settings.llm_base_url or "https://api.openai.com").hostname
    if not host or host in {"localhost", "127.0.0.1"} or host.startswith("host.docker"):
        return
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while True:
        try:
            await loop.getaddrinfo(host, 443)
            return
        except OSError:
            if loop.time() > deadline:
                log.warning("El DNS no resuelve %s; se arranca igual.", host)
                return
            await asyncio.sleep(2)
