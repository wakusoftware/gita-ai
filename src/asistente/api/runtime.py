"""Estado de la aplicación en ejecución: conectores, agente, conversaciones."""

from contextlib import AsyncExitStack
from dataclasses import dataclass

from asistente.agent.builder import build_agent
from asistente.agent.supervisor import build_supervisor
from asistente.api.hud import HudPanels
from asistente.api.threads import ThreadStore
from asistente.audit.store import AuditStore, GuardAndAudit
from asistente.briefing.portfolio import BriefingConfig, Portfolio
from asistente.briefing.service import BriefingService
from asistente.briefing.store import BriefingStore
from asistente.connectors.agenda import build_agenda_tool
from asistente.connectors.asignaciones import build_pending_tool
from asistente.connectors.calendar_guard import CalendarGuard
from asistente.connectors.loader import ConnectorManager, tool_prefix
from asistente.connectors.monday_boards import load_boards, writable_board_ids
from asistente.connectors.policy import Level
from asistente.connectors.registry import load_registry
from asistente.connectors.write_guard import CompositeGuard, WriteGuard, item_lookup_via
from asistente.db import open_database
from asistente.documents.style import Style
from asistente.documents.tools import build_document_tools, build_read_tool, build_save_tool
from asistente.generated import FileStore
from asistente.jobs.store import JobConfig, JobStore
from asistente.jobs.tools import JobThreadTools, build_job_tool
from asistente.knowledge.index import KnowledgeIndex
from asistente.knowledge.indexer import KnowledgeIndexer
from asistente.knowledge.indexer import load_config as load_knowledge_config
from asistente.knowledge.sources import MondayReader
from asistente.knowledge.tools import build_knowledge_tool
from asistente.llm.factory import ModelProfile, build_chat_model
from asistente.meetings.followup import (
    FollowUp,
    FollowUpConfig,
    ReviewStore,
    build_followup_tool,
)
from asistente.meetings.plaud import PlaudReader
from asistente.meetings.store import MeetingStore
from asistente.meetings.sync import MeetingSync
from asistente.meetings.tools import build_meetings_tool
from asistente.memory.bank import MemoryBank
from asistente.memory.embeddings import open_embeddings
from asistente.memory.extract import MemoryExtractor
from asistente.memory.migrate import migrate_from_sqlite_once
from asistente.memory.tools import WRITE_TOOLS as MEMORY_WRITE_TOOLS
from asistente.memory.tools import MemoryContext, build_memory_tools
from asistente.privacy.calc import build_calc_tool
from asistente.privacy.detector import DetectionCache
from asistente.privacy.engine import PrivacyEngine, build_privacy
from asistente.research.tools import ResearchConfig, WebQuota, build_research_tool
from asistente.sandbox.tools import SandboxClient, build_sandbox_tool
from asistente.settings import Settings
from asistente.strategy.alignment import Alignment, OverrideStore
from asistente.strategy.config import StrategyConfig
from asistente.strategy.service import DismissStore, StrategyService, build_strategy_tools
from asistente.voice.ack import AckClips
from asistente.voice.dictation import Dictation
from asistente.voice.eleven import ElevenSpeech
from asistente.voice.speech import RealtimeSpeech
from asistente.voice.whisper_server import WhisperConfig
from asistente.web.fetch import PageReader
from asistente.web.search import OpenAIWebSearch, SearxngSearch, WebConfig
from asistente.web.tools import build_web_tools

# Las herramientas `write` se exponen siempre detrás de una aprobación (7.4).
EXPOSED_LEVELS = frozenset({Level.READ, Level.WRITE})


@dataclass
class Runtime:
    settings: Settings
    main: ModelProfile
    connectors: ConnectorManager
    threads: ThreadStore
    audit: AuditStore
    guard: CompositeGuard | None
    privacy: PrivacyEngine
    agent: object
    _stack: AsyncExitStack
    store: object | None = None  # store de LangGraph con índice pgvector
    memory: MemoryBank | None = None
    extractor: MemoryExtractor | None = None
    memory_status: dict | None = None
    database: str = "sqlite"
    knowledge: KnowledgeIndex | None = None
    indexer: KnowledgeIndexer | None = None
    meetings: MeetingStore | None = None
    sandbox: SandboxClient | None = None
    files: FileStore | None = None
    jobs: JobStore | None = None
    dictation: Dictation | None = None
    fast: ModelProfile | None = None
    speech: RealtimeSpeech | ElevenSpeech | None = None
    hud: HudPanels | None = None
    ack: AckClips | None = None
    briefing: BriefingService | None = None
    followup: FollowUp | None = None
    strategy: StrategyService | None = None
    job_config: JobConfig | None = None

    async def aclose(self) -> None:
        if self.indexer is not None:
            await self.indexer.stop()
        if self.extractor is not None:
            await self.extractor.drain()
        await self._stack.aclose()


async def start_runtime(
    settings: Settings,
    main: ModelProfile | None = None,
    fast: ModelProfile | None = None,
    native_factories: dict | None = None,
    privacy_transport=None,
    embeddings_transport=None,
    monday_transport=None,
    sandbox_transport=None,
    web_transport=None,
    web_resolver=None,
    dictation_transport=None,
    speech_connect=None,
    eleven_transport=None,
    progress=None,
) -> Runtime:
    step = progress or (lambda _text: None)  # pasos visibles en la pantalla de arranque
    main = main or build_chat_model(settings, "main")
    fast = fast or build_chat_model(settings, "fast")

    stack = AsyncExitStack()
    try:
        step("Cargando la memoria y la base de datos")
        embeddings, memory_status = await open_embeddings(settings, embeddings_transport)
        if embeddings is not None:
            stack.push_async_callback(embeddings.aclose)
        storage = await open_database(settings, stack, embeddings)
        checkpointer = storage.checkpointer
        threads = ThreadStore(storage.db)
        await threads.setup()
        audit = AuditStore(storage.db)
        await audit.setup()
        await migrate_from_sqlite_once(settings, storage)
        jobs = JobStore(storage.db, settings.timezone)
        _job_log(settings.data_dir)
        await jobs.setup()
        job_config = JobConfig.load(settings.config_dir)

        step("Conectando con Monday, la agenda, Carbonio y Plaud")
        connectors = ConnectorManager(settings, main.zone, EXPOSED_LEVELS, native_factories)
        stack.push_async_callback(connectors.aclose)
        await connectors.start(load_registry(settings.config_dir))

        tools = list(connectors.tools)
        agenda = build_agenda_tool(connectors)
        if agenda:
            # Una sola agenda (D12): el modelo no ve el listado por cuenta, solo la vista unificada.
            tools = [t for t in tools if not t.name.endswith("__list_events")] + [agenda]
        pending_reader = None
        if settings.monday_api_token and connectors.tool("get_board_items_page") is not None:
            # Pendientes de Monday en una llamada (solo lectura) en vez de varias rondas.
            pending_reader = MondayReader(
                settings.monday_api_token.get_secret_value(), monday_transport
            )
            stack.push_async_callback(pending_reader.aclose)
            pending = build_pending_tool(
                pending_reader, load_boards(settings.config_dir), settings.timezone
            )
            if pending:
                tools.append(pending)
        guard = build_guard(settings, connectors)
        step("Comprobando la capa de privacidad")
        privacy = build_privacy(settings, privacy_transport)
        if hasattr(privacy.detector, "aclose"):
            stack.push_async_callback(privacy.detector.aclose)
            await privacy.detector.health()
        if hasattr(privacy.detector, "store"):
            detections = DetectionCache(storage.db)
            await detections.setup()
            privacy.detector.store = detections
        if privacy.enabled:
            tools.append(build_calc_tool())
        bank = extractor = memory_mw = knowledge = indexer = meetings = followup = None
        approvals = connectors.write_tools()
        if storage.store is not None:
            bank = MemoryBank(storage.store)
            # El extractor recibe el modelo rápido sin envolver: seudonimiza por su cuenta.
            extractor = MemoryExtractor(bank, fast.model, privacy)
            memory_mw = MemoryContext(bank)
            tools += build_memory_tools(bank, privacy)
            approvals = approvals + MEMORY_WRITE_TOOLS
            # Búsqueda documental (H4c): mismo store, namespace ("conocimiento", fuente).
            step("Preparando la búsqueda documental")
            knowledge = KnowledgeIndex(storage.store, storage.db)
            await knowledge.setup()
            meetings = MeetingStore(storage.db)
            await meetings.setup()
            reader = PlaudReader.from_manager(connectors)
            sync = MeetingSync(reader, meetings, knowledge, agenda) if reader else None
            indexer = build_indexer(settings, knowledge, connectors, monday_transport, sync)
            tools.append(build_knowledge_tool(knowledge))
            # Con lo ya indexado responde aunque Plaud esté caído; sin sync no cruza agenda.
            tools.append(build_meetings_tool(meetings, sync, settings.timezone))
            if pending_reader is not None:
                # Compromisos sin tarea (9.2): minutas × Asignaciones, embeddings locales.
                reviews = ReviewStore(storage.db)
                await reviews.setup()
                followup = FollowUp(
                    meetings,
                    reviews,
                    pending_reader,
                    load_boards(settings.config_dir),
                    settings.timezone,
                    FollowUpConfig.load(settings.config_dir),
                    embeddings,
                )
                tools.append(build_followup_tool(followup))
        files = FileStore(settings.data_dir / "generados")
        files.purge()
        sandbox = None
        if settings.sandbox_url and settings.sandbox_api_key:
            sandbox = SandboxClient(
                settings.sandbox_url,
                settings.sandbox_api_key.get_secret_value(),
                sandbox_transport,
            )
            stack.push_async_callback(sandbox.aclose)
            tools.append(build_sandbox_tool(sandbox, files))
        # Documentos Word, PDF y PowerPoint (7.10); el PDF y la vista previa, en el sandbox.
        owner = (privacy.config.owner_names or [None])[0]
        tools += build_document_tools(
            files, sandbox, lambda: Style.load(settings.config_dir), settings.timezone, owner
        )
        tools.append(build_read_tool(files))
        # Búsqueda web y lectura de páginas (7.11).
        web_config = WebConfig.load(settings.config_dir)
        web = None
        if web_config.proveedor == "openai" and settings.openai_key and not settings.llm_base_url:
            # Decisión del dueño (2026-12-20): SearXNG quedó bloqueado por los buscadores.
            model = web_config.modelo or settings.llm_model_fast or settings.llm_model
            web = OpenAIWebSearch(settings.openai_key, model, web_config, web_transport)
        elif web_config.proveedor == "searxng" and settings.searxng_url:
            web = SearxngSearch(settings.searxng_url, web_config, web_transport)
        if web is not None:
            pages = PageReader(
                web_config.pagina_max_bytes,
                web_config.pagina_max_caracteres,
                transport=web_transport,
                **({"resolver": web_resolver} if web_resolver else {}),
            )
            stack.push_async_callback(web.aclose)
            stack.push_async_callback(pages.aclose)
            tools += build_web_tools(web, pages, privacy, WebQuota(jobs))
            approvals = approvals + ["buscar_web_con_datos"]
            # Investigación profunda (7.11, CU-14): corre como tarea con sus propios límites.
            tools.append(build_research_tool(jobs, ResearchConfig.load(settings.config_dir)))
            approvals = approvals + ["investigar"]
        # Tareas en segundo plano (7.7): el asistente las propone; la aprobación las confirma.
        tools.append(build_job_tool(jobs, job_config))
        approvals = approvals + ["crear_tarea"]
        carbonio = connectors.natives.get("carbonio")
        if carbonio is not None:
            tools.append(build_save_tool(files, carbonio.files))
            approvals = approvals + ["files_save_generated"]
        # Procesamiento estratégico (H10): agenda sugerida, radar, alineación, tiempo y
        # personas, sin el modelo. Comparte el portafolio y las fotos con el briefing.
        briefing_store = BriefingStore(storage.db)
        await briefing_store.setup()
        briefing_cfg = BriefingConfig.load(settings.config_dir)
        boards = load_boards(settings.config_dir)
        portfolio = Portfolio(pending_reader, boards, briefing_cfg) if pending_reader else None
        strategy = None
        if pending_reader is not None or agenda is not None:
            overrides, dismissed = OverrideStore(storage.db), DismissStore(storage.db)
            await overrides.setup()
            await dismissed.setup()
            strategy_cfg = StrategyConfig.load(settings.config_dir)
            strategy = StrategyService(
                strategy_cfg,
                briefing_cfg,
                settings.timezone,
                settings.config_dir,
                reader=pending_reader,
                boards=boards,
                portfolio=portfolio,
                agenda_tool=agenda,
                meetings=meetings,
                followup=followup,
                snapshots=briefing_store,
                alignment=Alignment(
                    settings.data_dir / "conocimiento", strategy_cfg, embeddings, overrides
                ),
                dismissed=dismissed,
                owner_names=privacy.config.owner_names,
            )
            tools += build_strategy_tools(strategy)
        build = build_agent
        extra: dict = {}
        if settings.agent_mode == "supervisor":
            # 7.5: supervisor con especialistas de solo lectura (en evaluación, apagado).
            build, extra = build_supervisor, {"connector_of": connectors.connector_of}
        # Dictado local (8.3): whisper.cpp en la Mac. El audio no sale de la Mac.
        dictation = None
        if settings.whisper_api_key:
            dictation = Dictation(
                settings.dictation_url,
                settings.whisper_api_key.get_secret_value(),
                WhisperConfig.load(settings.config_dir),
                dictation_transport,
            )
            stack.push_async_callback(dictation.aclose)
        # Voz hablada (8.2): solo texto genérico hacia la síntesis (ElevenLabs u OpenAI).
        speech = None
        if (
            settings.voice_enabled
            and settings.tts_provider == "elevenlabs"
            and settings.eleven_api_key
        ):
            speech = ElevenSpeech(
                settings.eleven_api_key.get_secret_value(),
                settings.tts_model,
                settings.tts_voice,
                eleven_transport,
            )
            stack.push_async_callback(speech.aclose)
        elif settings.voice_enabled and settings.openai_key:
            speech = RealtimeSpeech(
                settings.openai_key,
                settings.tts_model or "gpt-realtime-2.1-mini",
                settings.tts_voice or "marin",
                speech_connect,
                WhisperConfig.load(settings.config_dir).acento_voz,
            )
        agent = build(
            settings,
            main.model,
            fast.model,
            tools,
            checkpointer,
            approval_tools=approvals,
            tool_middleware=[
                GuardAndAudit(audit, guard, connectors.connector_of),
                JobThreadTools(jobs),
            ],
            privacy=privacy,
            memory_middleware=memory_mw,
            **extra,
        )
        # Briefing diario (9.1) y portafolio de proyectos del HUD: sin el modelo, salvo el
        # párrafo «Lo más importante» (seudonimizado).
        briefing = BriefingService(
            briefing_store,
            briefing_cfg,
            settings.timezone,
            settings.briefing_time,
            agenda_tool=agenda,
            meetings=meetings,
            followup=followup,
            reader=pending_reader,
            boards=boards,
            portfolio=portfolio,
            strategy=strategy,
            model=main.model,
            privacy=privacy,
            enabled=settings.briefing_enabled,
        )
    except BaseException:
        await stack.aclose()
        raise
    rt = Runtime(
        settings,
        main,
        connectors,
        threads,
        audit,
        guard,
        privacy,
        agent,
        stack,
        store=storage.store,
        memory=bank,
        extractor=extractor,
        memory_status=memory_status,
        database=storage.db.dialect,
        knowledge=knowledge,
        indexer=indexer,
        meetings=meetings,
        sandbox=sandbox,
        files=files,
        jobs=jobs,
        job_config=job_config,
        dictation=dictation,
        fast=fast,
        speech=speech,
        hud=HudPanels(agenda, meetings, settings.timezone, followup),
        ack=AckClips(speech, settings.data_dir / "voz") if speech else None,
        briefing=briefing,
        followup=followup,
        strategy=strategy,
    )
    if rt.ack is not None and settings.voice_warm_ack:
        # Las frases de acuse se sintetizan una vez y quedan en disco.
        rt.ack.start_warm()
    if indexer is not None and settings.knowledge_indexing:
        indexer.start()
    return rt


def build_indexer(
    settings: Settings,
    index: KnowledgeIndex,
    connectors: ConnectorManager,
    monday_transport=None,
    meetings: MeetingSync | None = None,
) -> KnowledgeIndexer:
    monday = None
    boards = load_boards(settings.config_dir)
    if settings.monday_api_token and connectors.tool("get_board_items_page") is not None:
        monday = MondayReader(settings.monday_api_token.get_secret_value(), monday_transport)
    return KnowledgeIndexer(
        index,
        load_knowledge_config(settings.config_dir),
        settings.data_dir,
        carbonio=connectors.natives.get("carbonio"),
        monday=monday,
        boards=boards,
        meetings=meetings,
    )


def build_guard(settings: Settings, connectors: ConnectorManager) -> CompositeGuard:
    """Barreras de escritura y alcance: Monday (tableros `writable`) y Carbonio (Files en tars)."""
    checkers, warners = [], []
    reader = connectors.tool("get_board_items_page")
    if reader is not None:
        boards = writable_board_ids(load_boards(settings.config_dir))
        checkers.append(WriteGuard(boards, item_lookup_via(reader)))
    carbonio = connectors.natives.get("carbonio")
    if carbonio is not None:
        checkers.append(carbonio)
        warners.append(carbonio)
    # Agenda (CU-11): crear eventos solo en las cuentas marcadas `write` (la asistente).
    creators = {n for n, lv in connectors.levels.items() if n.endswith("__create_event")}
    labels = {
        f"{tool_prefix(c.spec, c.account)}create_event": c.account.label
        for c in connectors.accounts_of("calendar")
    }
    guard = CalendarGuard(creators, labels)
    checkers.append(guard)
    warners.append(guard)
    return CompositeGuard(checkers, warners)


def _job_log(data_dir) -> None:
    """Registro de las tareas en disco (data/registro-tareas.log): sobrevive a recrear el
    contenedor, a diferencia de `docker compose logs`. Sin contenido de las tareas."""
    import logging
    from logging.handlers import RotatingFileHandler

    logger = logging.getLogger("asistente.jobs")
    path = data_dir / "registro-tareas.log"
    if any(getattr(h, "baseFilename", None) == str(path) for h in logger.handlers):
        return
    data_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.setLevel(logging.INFO)
    logger.addHandler(handler)
    if logger.level == logging.NOTSET or logger.level > logging.INFO:
        logger.setLevel(logging.INFO)
