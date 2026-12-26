// Cliente de la API del backend. El token de sesión llega inyectado en el HTML.

const metaToken = document
  .querySelector('meta[name="session-token"]')
  ?.getAttribute("content");
export const TOKEN =
  metaToken && metaToken !== "__SESSION_TOKEN__"
    ? metaToken
    : (import.meta.env.VITE_SESSION_TOKEN ?? "");

export type ToolTrace = {
  id: string;
  name: string;
  args?: Record<string, unknown>;
  connector?: string | null;
  chars?: number;
  ok?: boolean;
  files?: GeneratedFile[];
  sub?: SubCall[]; // lo que consultó un especialista del supervisor
  done: boolean;
};

export type SubCall = {
  name: string;
  connector?: string | null;
  args?: Record<string, unknown>;
  ok: boolean;
};

export type GeneratedFile = {
  id: string;
  nombre: string;
  mime: string;
  bytes: number;
  inline: boolean;
  tipo?: "grafico" | "archivo" | "documento";
  titulo?: string; // gráficos: el título de la figura
  vista_previa?: string;
  pdf?: string;
  paginas?: number;
  version?: number;
  serie?: string | null;
};

export type SandboxStatus = {
  enabled: boolean;
  ok?: boolean;
  listos?: number;
  preparando?: number;
  en_uso?: number;
  reserva_objetivo?: number;
  error?: string | null;
};

export type ConnectorStatus = {
  name: string;
  state: "ok" | "error" | "disabled";
  detail: string;
  unclassified: string[];
};

export type PrivacyStatus = {
  enabled: boolean;
  detector: "qwen" | "spacy";
  model: string;
  ok: boolean;
  degraded: boolean;
  latencia_ms?: number | null;
  error?: string | null;
};

export type Status = {
  assistant: string;
  user?: string | null;
  privacy?: PrivacyStatus;
  sandbox?: SandboxStatus;
  dictation?: { ok: boolean; modelo?: string; latencia_ms?: number | null };
  voice?: { ok: boolean; modelo?: string };
  storage?: {
    database: string;
    memory: { ok: boolean; detail: string } | null;
  };
  model: { provider: string; name: string };
  connectors: ConnectorStatus[];
};

export type Thread = {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  running?: boolean; // el asistente sigue trabajando en este hilo
};

export type ApprovalAction = {
  name: string;
  args: Record<string, unknown>;
  connector?: string | null;
  allowed: ("approve" | "edit" | "reject")[];
  blocked_reason?: string | null;
  warnings?: string[];
};

export type Approval = { interrupt_id: string; actions: ApprovalAction[] };

export type PendingApproval = Approval & { thread_id: string; title: string };

export type Decision =
  | { type: "approve" }
  | { type: "edit"; args: Record<string, unknown> }
  | { type: "reject"; message?: string };

export type StoredMessage =
  | { role: "user"; text: string }
  | { role: "assistant"; text: string; tools: ToolTrace[] }
  | {
      role: "tool";
      id: string;
      name: string;
      chars: number;
      ok: boolean;
      files?: GeneratedFile[];
      sub?: SubCall[];
    };

// El servidor se reinició (sesión nueva) o está arrancando: se recarga la página, que
// muestra la pantalla de arranque y toma la sesión nueva. Con freno para no entrar en bucle.
function checkSession(r: Response): void {
  if (r.status !== 401 && r.status !== 503) return;
  try {
    const last = Number(sessionStorage.getItem("recarga") ?? 0);
    if (Date.now() - last < 10000) return;
    sessionStorage.setItem("recarga", String(Date.now()));
  } catch {
    /* sin almacenamiento: se recarga igual */
  }
  window.location.reload();
}

export type Health = {
  listo: boolean;
  paso: string;
  error: string | null;
  asistente?: string;
};

export async function fetchHealth(): Promise<Health> {
  const r = await fetch("/api/health", { cache: "no-store" });
  if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
  return r.json() as Promise<Health>;
}

async function get<T>(path: string): Promise<T> {
  const r = await fetch(path, { headers: { "X-Session-Token": TOKEN } });
  checkSession(r);
  if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
  return r.json() as Promise<T>;
}

// Dictado local (8.3): WAV de 16 kHz → texto, transcrito en la Mac.
export async function transcribe(wav: Blob): Promise<string> {
  const r = await fetch("/api/transcribe", {
    method: "POST",
    headers: { "Content-Type": "audio/wav", "X-Session-Token": TOKEN },
    body: wav,
  });
  checkSession(r);
  if (!r.ok) {
    const detail = await r.json().catch(() => null);
    throw new Error(detail?.detail ?? `El dictado falló (${r.status}).`);
  }
  return ((await r.json()) as { texto: string }).texto;
}

// Archivos generados: se piden con la cabecera de sesión y se muestran como blob local.
export async function fetchFileBlob(id: string): Promise<string> {
  const r = await fetch(`/api/files/${encodeURIComponent(id)}`, {
    headers: { "X-Session-Token": TOKEN },
  });
  checkSession(r);
  if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
  return URL.createObjectURL(await r.blob());
}

export const fetchStatus = () => get<Status>("/api/status");

// Paneles del modo HUD (10.2): agenda de hoy y compromisos abiertos (sin modelo).
export type HudData = {
  generado: string;
  agenda: {
    ok: boolean;
    detalle: string;
    eventos: {
      titulo: string;
      inicio: string;
      fin: string;
      dia_completo: boolean;
      lugar: string;
      fuentes: string[];
    }[];
  };
  compromisos: {
    ok: boolean;
    detalle: string;
    cruzado?: boolean; // cruzados con Asignaciones (9.2): solo sin tarea y dudosos
    totales?: { sin_tarea: number; dudoso: number; con_tarea: number };
    items: {
      texto: string;
      reunion: string;
      fecha: string | null;
      clase?: "sin_tarea" | "dudoso";
      vencido?: boolean;
      tarea?: string | null;
    }[];
  };
};
export const fetchHud = () => get<HudData>("/api/hud");
export const fetchThreads = () => get<Thread[]>("/api/threads");
export const fetchThread = (id: string) =>
  get<{
    id: string;
    messages: StoredMessage[];
    pending_approval: Approval | null;
    running: boolean;
  }>(`/api/threads/${encodeURIComponent(id)}`);
export const fetchApprovals = () => get<PendingApproval[]>("/api/approvals");

export type ChatEvent =
  | { event: "thread"; data: { id: string } }
  | { event: "token"; data: { text: string } }
  | { event: "tool_start"; data: ToolTrace }
  | {
      event: "tool_end";
      data: {
        id: string;
        name: string;
        chars: number;
        ok: boolean;
        files?: GeneratedFile[];
        sub?: SubCall[];
      };
    }
  | { event: "approval"; data: Approval }
  | { event: "error"; data: { message: string } }
  | { event: "stopped"; data: Record<string, never> }
  | { event: "done"; data: Record<string, never> };

// SSE sobre POST: EventSource solo admite GET, así que se lee el flujo a mano.
export function streamChat(
  message: string,
  threadId: string | null,
  onEvent: (e: ChatEvent) => void,
  signal?: AbortSignal,
  voz = false, // turno de voz: el backend razona menos para responder antes
): Promise<void> {
  return streamPost(
    "/api/chat",
    { message, thread_id: threadId, voz },
    onEvent,
    signal,
  );
}

export function streamDecision(
  threadId: string,
  decisions: Decision[],
  onEvent: (e: ChatEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  return streamPost(
    `/api/approvals/${encodeURIComponent(threadId)}`,
    { decisions },
    onEvent,
    signal,
  );
}

// Retoma un turno en curso (o recién terminado): llega todo desde su inicio.
export function followThread(
  threadId: string,
  onEvent: (e: ChatEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  return streamPost(
    `/api/threads/${encodeURIComponent(threadId)}/stream`,
    undefined,
    onEvent,
    signal,
  );
}

// Cerrar la pestaña no detiene al asistente; esto sí.
export const stopThread = (threadId: string) =>
  send<{ stopped: boolean }>(
    "POST",
    `/api/threads/${encodeURIComponent(threadId)}/stop`,
  );

async function streamPost(
  path: string,
  body: unknown,
  onEvent: (e: ChatEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const r = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json", "X-Session-Token": TOKEN },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  });
  checkSession(r);
  if (!r.ok || !r.body) {
    let detail = `${r.status} ${r.statusText}`;
    try {
      detail = ((await r.json()) as { detail?: string }).detail ?? detail;
    } catch {
      /* sin cuerpo JSON */
    }
    throw new Error(detail);
  }

  const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let sep: number;
    while ((sep = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      const parsed = parseBlock(block);
      if (parsed) onEvent(parsed);
    }
  }
}

function parseBlock(block: string): ChatEvent | null {
  let event = "";
  const data: string[] = [];
  for (const line of block.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  }
  if (!event) return null;
  return {
    event,
    data: data.length ? JSON.parse(data.join("\n")) : {},
  } as ChatEvent;
}

// --- memoria (7.6) -------------------------------------------------------------------

export type Memory = {
  id: string;
  texto: string;
  tipo: string;
  estado: "activa" | "pendiente";
  fuente: string;
  hilo: string | null;
  creado: string;
  actualizado: string;
  motivo: string | null;
};

async function send<T>(
  method: string,
  path: string,
  body?: unknown,
): Promise<T> {
  const r = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json", "X-Session-Token": TOKEN },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  checkSession(r);
  if (!r.ok) {
    let detail = `${r.status} ${r.statusText}`;
    try {
      detail = ((await r.json()) as { detail?: string }).detail ?? detail;
    } catch {
      /* sin cuerpo JSON */
    }
    throw new Error(detail);
  }
  return r.json() as Promise<T>;
}

export const fetchMemories = () => get<Memory[]>("/api/memories");
export const editMemory = (id: string, texto: string) =>
  send<Memory>("PATCH", `/api/memories/${encodeURIComponent(id)}`, { texto });
export const approveMemory = (id: string) =>
  send<Memory>("POST", `/api/memories/${encodeURIComponent(id)}/approve`);
export const deleteMemory = (id: string) =>
  send<{ ok: boolean }>("DELETE", `/api/memories/${encodeURIComponent(id)}`);

// --- búsqueda documental (H4c) ------------------------------------------------------

export type KnowledgeSource = {
  estado: string;
  ultimo: string | null;
  duracion_s: number | null;
  nuevos: number;
  borrados: number;
  progreso: string | null;
  error: string | null;
  documentos: number;
  fragmentos: number;
};

export const fetchKnowledge = () =>
  get<{ disponible: boolean; fuentes: Record<string, KnowledgeSource> }>(
    "/api/knowledge",
  );
export const reindexKnowledge = () =>
  send<{ ok: boolean }>("POST", "/api/knowledge/reindex");

// --- tareas en segundo plano (7.7) ------------------------------------------------------

export type JobRun = {
  id: string;
  tarea_id: string;
  hilo: string;
  estado:
    | "en_cola"
    | "en_curso"
    | "esperando_aprobacion"
    | "terminada"
    | "fallida"
    | "cancelada";
  creado: string;
  inicio: string | null;
  fin: string | null;
  vence: string | null;
  pasos: number;
  tokens: number;
  tipo?: "tarea" | "investigacion";
  resultado: string | null;
  error: string | null;
  titulo: string;
  recurrencia: string | null;
};

export type Schedule = {
  id: string;
  titulo: string;
  recurrencia: string;
  recurrencia_texto: string | null;
  proxima: string | null;
};

export type Jobs = {
  ejecuciones: JobRun[];
  programadas: Schedule[];
  version?: number;
};

// Con `since`, el servidor responde cuando algo cambia (sondeo largo): no depende de
// temporizadores, que Chrome congela en las pestañas de fondo.
export const fetchJobs = (since?: number) =>
  get<Jobs>(since === undefined ? "/api/jobs" : `/api/jobs?since=${since}`);
export const cancelJob = (id: string) =>
  send<{ ok: boolean }>("POST", `/api/jobs/${encodeURIComponent(id)}/cancel`);
export const retryJob = (id: string) =>
  send<{ ok: boolean; id: string; hilo: string }>(
    "POST",
    `/api/jobs/${encodeURIComponent(id)}/retry`,
  );
export const cancelSchedule = (id: string) =>
  send<{ ok: boolean }>(
    "POST",
    `/api/jobs/schedules/${encodeURIComponent(id)}/cancel`,
  );

// --- Briefing diario (9.1) y portafolio de proyectos (10.2) ---------------------------
export type RiskLevel = "alto" | "medio" | null;
export type ProjectRisk = {
  nombre: string;
  enlace: string;
  tablero: string;
  nivel: RiskLevel;
  motivos: string[];
  fase: string;
  responsable: string | null;
};
export type BoardStats = {
  key: string;
  nombre: string;
  enlace: string;
  total: number;
  activos: number;
  completados: number;
  en_riesgo: number;
  atencion: number;
  vencidos: number;
  avance_promedio: number | null;
  esperado_promedio: number | null;
  por_fase: { fase: string; n: number }[];
  por_riesgo: { nivel: string; n: number }[] | null;
  por_grupo: {
    grupo: string;
    n: number;
    avance_promedio: number | null;
    en_riesgo: number;
  }[];
  avance:
    | {
        id: string;
        nombre: string;
        enlace: string;
        real: number | null;
        esperado: number | null;
        desvio: number | null;
        nivel: RiskLevel;
        fase: string;
      }[]
    | null;
};
export type TrendPoint = {
  fecha: string;
  key: string;
  avance_promedio: number | null;
  en_riesgo: number | null;
  atencion: number | null;
};
export type PortfolioData = {
  ok: boolean;
  detalle: string;
  generado?: string;
  tableros: BoardStats[];
  en_riesgo?: ProjectRisk[];
  tendencia?: TrendPoint[];
};
export type AssignmentRow = {
  nombre: string;
  enlace: string;
  estado: string;
  responsable: string;
  entrega: string | null;
  prioridad: string | null;
  dias_atraso?: number | null;
};
export type BriefingData = {
  fecha: string;
  generado: string;
  destacado: string | null;
  dia: {
    agenda: {
      ok: boolean;
      detalle: string;
      eventos: {
        titulo: string;
        inicio: string;
        fin: string;
        dia_completo: boolean;
        lugar: string;
        enlace: string | null;
        asistentes: number;
        solapa: boolean;
      }[];
      huecos?: { inicio: string; fin: string; minutos: number }[];
    };
    asignaciones: {
      ok: boolean;
      detalle: string;
      tablero?: string;
      enlace?: string;
      pendientes_total?: number;
      vencidas_total?: number;
      vencidas?: AssignmentRow[];
      vencen_hoy?: AssignmentRow[];
      bloqueadas?: AssignmentRow[];
    };
  };
  preparar: {
    evento: string;
    inicio: string;
    minuta: string;
    minuta_fecha: string | null;
    motivo: string;
    compromisos: string[];
    pendientes: string[];
  }[];
  proyectos: {
    ok: boolean;
    detalle: string;
    en_riesgo?: ProjectRisk[];
    en_riesgo_total?: number;
    cambios?: {
      nombre: string;
      enlace: string;
      tablero: string;
      cambio: string;
      peor: boolean;
    }[];
    primera_foto?: boolean;
    tableros?: BoardStats[];
  };
  reuniones: {
    titulo: string;
    fecha: string | null;
    compromisos: string[];
    pendientes: string[];
  }[];
  seguimiento?: {
    ok: boolean;
    detalle: string;
    totales?: { sin_tarea: number; dudoso: number; con_tarea: number };
    sin_tarea?: BriefCommitment[];
    dudosos?: BriefCommitment[];
  };
  estrategia?: {
    ok: boolean;
    detalle: string;
    agenda?: Pick<Suggestion, "id" | "etiqueta" | "titulo" | "motivo" | "hueco" | "pedido">[];
    agenda_total?: number;
    radar?: Pick<Drift, "nombre" | "enlace" | "tablero" | "nivel" | "senales">[];
    radar_total?: number;
    huecos_estrategicos?: number;
    criticos_sin_tiempo?: number;
  };
  semana?: WeeklyData; // solo el día de la revisión (viernes)
};
export type BriefCommitment = {
  id: string;
  que: string;
  quien: string | null;
  cuando: string | null;
  vencido: boolean;
  reunion: string;
  reunion_fecha: string;
  certeza: string;
  tarea?: { nombre: string; enlace: string; estado: string } | null;
};
export type BriefingResponse = {
  briefing: BriefingData | null;
  fechas: string[];
};
export const fetchBriefing = (fecha?: string) =>
  get<BriefingResponse>(
    fecha
      ? `/api/briefing?fecha=${encodeURIComponent(fecha)}`
      : "/api/briefing",
  );
export const runBriefing = () =>
  send<BriefingResponse>("POST", "/api/briefing/run");
// --- Compromisos sin seguimiento (9.2) ---------------------------------------------
export type Commitment = {
  id: string;
  que: string;
  quien: string | null;
  cuando: string | null;
  vencido: boolean;
  reunion: string;
  reunion_fecha: string;
  clase: "sin_tarea" | "dudoso" | "con_tarea";
  certeza: "alta" | "media" | "baja";
  tarea?: {
    nombre: string;
    enlace: string;
    estado: string;
    responsable: string | null;
    completada: boolean;
  };
};
export type CommitmentsData = {
  ok: boolean;
  detalle?: string;
  desde?: string;
  tablero?: string;
  enlace_tablero?: string;
  totales?: { sin_tarea: number; dudoso: number; con_tarea: number };
  compromisos: Commitment[];
};
export const fetchCommitments = () => get<CommitmentsData>("/api/compromisos");
export const dismissCommitment = (id: string) =>
  send<{ ok: boolean }>("POST", `/api/compromisos/${id}/no-aplica`);
export const restoreCommitment = (id: string) =>
  send<{ ok: boolean }>("DELETE", `/api/compromisos/${id}/no-aplica`);

export const fetchPortfolio = (fresh = false) =>
  get<PortfolioData>(fresh ? "/api/portafolio?fresh=true" : "/api/portafolio");

// --- Procesamiento estratégico (H10) --------------------------------------------------
export type Link = { texto: string; enlace: string | null };
export type Suggestion = {
  id: string;
  tipo: string;
  etiqueta: string;
  titulo: string;
  motivo: string;
  detalles: string[];
  evidencia: Link[];
  duracion: number | null;
  hueco: { inicio: string; fin: string } | null;
  asistentes: { nombre: string; correo: string | null }[];
  orden_del_dia: string[];
  puntaje: number;
  pedido: string;
};
export type Drift = {
  id: string;
  nombre: string;
  enlace: string | null;
  tablero: string;
  responsable: string | null;
  nivel: "alto" | "medio";
  nivel_hoy: string | null;
  senales: { tipo: string; texto: string }[];
  fin: string | null;
  fin_proyectado: string | null;
  retraso_dias: number | null;
};
export type AlignProject = {
  id: string;
  nombre: string;
  enlace: string | null;
  tablero: string;
  avance: number | null;
  nivel: string | null;
  certeza: "alta" | "posible" | "fijada";
};
export type Initiative = {
  num: string;
  nombre: string;
  descripcion: string;
  ano: number | null;
  unidad: string;
  prioridad: string;
  recursos: string;
  vigente: boolean;
  estado: "cubierta" | "posible" | "sin_proyecto";
  proyectos: AlignProject[];
};
export type StrategyData = {
  ok: boolean;
  generado: string;
  detalle: string;
  agenda: Suggestion[];
  agenda_total: number;
  descartadas: number;
  radar: Drift[];
  historial_fotos: number;
  tiempo: {
    desde: string;
    dias: number;
    horas_reunion: number;
    capacidad_horas: number;
    fraccion_reuniones: number | null;
    fraccion_operativo: number | null;
    por_grupo: { grupo: string; horas: number }[];
    por_proyecto: { nombre: string; enlace: string | null; horas: number; reuniones: number }[];
    criticos_sin_tiempo: { nombre: string; enlace: string | null; responsable: string | null }[];
    criticos_total: number;
    proxima_semana: { horas_reunion: number; fraccion_reuniones: number | null; carga_alta: boolean };
    carga_alta: boolean;
  };
  personas: {
    carga: {
      clave: string;
      persona: string;
      correo: string | null;
      proyectos: { nombre: string; enlace: string | null; nivel: string | null }[];
      en_riesgo: number;
      atencion: number;
      asignaciones: number;
      vencidas: number;
      sobrecargado: boolean;
    }[];
    enfriandose: {
      clave: string;
      persona: string;
      correo: string | null;
      dias: number | null;
      motivo: string;
      proyectos: { nombre: string; enlace: string | null; nivel: string | null }[];
    }[];
  };
  alineacion: {
    ok: boolean;
    detalle: string;
    documento?: string;
    ano_vigente?: number;
    ejes?: {
      id: string;
      titulo: string;
      objetivo: string;
      iniciativas: Initiative[];
      proyectos: number;
      en_riesgo: number;
      avance_promedio: number | null;
    }[];
    huecos?: Pick<Initiative, "num" | "nombre" | "ano" | "unidad" | "prioridad" | "recursos">[];
    sin_iniciativa?: { id: string; nombre: string; enlace: string | null; tablero: string; nivel: string | null }[];
    totales?: {
      iniciativas: number;
      vigentes: number;
      vigentes_cubiertas: number;
      vigentes_sin_proyecto: number;
      proyectos: number;
      proyectos_sin_iniciativa: number;
    };
    iniciativas?: { num: string; nombre: string }[];
  };
};

export const fetchStrategy = (fresh = false) =>
  get<StrategyData>(fresh ? "/api/estrategia?fresh=true" : "/api/estrategia");
export const dismissSuggestion = (id: string) =>
  send<{ ok: boolean }>("POST", `/api/estrategia/${id}/descartar`);
export const restoreSuggestion = (id: string) =>
  send<{ ok: boolean }>("DELETE", `/api/estrategia/${id}/descartar`);
// iniciativa: número, "ninguna" (no corresponde a ninguna) o null (volver al cruce).
export const fixAlignment = (proyecto: string, iniciativa: string | null) =>
  send<{ ok: boolean }>("POST", "/api/estrategia/alineacion", { proyecto, iniciativa });

// --- Revisión semanal (H10 entrega 2) ---------------------------------------------------
export type WeeklyRow = {
  nombre: string;
  enlace: string | null;
  tablero: string;
  motivo?: string;
  de?: number;
  a?: number;
  puntos?: number;
};
export type WeeklyData = {
  ok: boolean;
  detalle: string;
  desde?: string;
  hasta?: string;
  base?: string | null;
  proyectos?: {
    avanzaron: WeeklyRow[];
    se_atrasaron: WeeklyRow[];
    mejoraron: WeeklyRow[];
    avanzaron_total: number;
    se_atrasaron_total: number;
    mejoraron_total: number;
  };
  reuniones?: {
    eventos: number;
    horas: number;
    grabadas: number;
    compromisos_nuevos: number;
    sin_tarea: number;
  };
  asignaciones?: { pendientes: number; vencidas: number };
  radar_alto?: number;
  prioridades?: { texto: string; porque: string; enlace: string | null }[];
  proxima_semana?: Pick<Suggestion, "id" | "etiqueta" | "titulo" | "motivo" | "hueco" | "pedido">[];
};
export const fetchWeekly = (fresh = false) =>
  get<WeeklyData>(fresh ? "/api/semana?fresh=true" : "/api/semana");
export const exportWeekly = () =>
  send<{ id: string; nombre: string; pdf?: string }>("POST", "/api/semana/documento");
