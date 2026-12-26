import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { DictationButton, VoiceButton, type VoiceState } from "./Dictation";
import { playAck, speak, speakBriefing, type Playback } from "./voice";
import Hud, { type HudTurn } from "./Hud";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  fetchApprovals,
  fetchBriefing,
  fetchFileBlob,
  fetchStatus,
  fetchThread,
  fetchKnowledge,
  fetchMemories,
  reindexKnowledge,
  type KnowledgeSource,
  fetchThreads,
  streamChat,
  followThread,
  stopThread,
  streamDecision,
  type Approval,
  type ApprovalAction,
  type ChatEvent,
  type Decision,
  type GeneratedFile,
  type JobRun,
  type PendingApproval,
  type PrivacyStatus,
  type SandboxStatus,
  type Status,
  type StoredMessage,
  type Thread,
  type ToolTrace,
} from "./api";
import { MemoryPanel } from "./Memory";
import { BriefingView } from "./Briefing";
import { STATE_LABELS, TasksPanel, useJobs, type TaskNotice } from "./Tasks";

type Turn =
  | { role: "user"; text: string }
  | {
      role: "assistant";
      text: string;
      tools: ToolTrace[];
      error?: string;
      pending?: boolean;
      approval?: Approval;
      resolved?: string; // resumen de la decisión tomada sobre la aprobación
    };

export default function App() {
  const [status, setStatus] = useState<Status | null>(null);
  const [threads, setThreads] = useState<Thread[]>([]);
  const [threadId, setThreadId] = useState<string | null>(null);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const [research, setResearch] = useState(false); // modo investigación profunda
  const [dictationError, setDictationError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Siguiendo un turno que empezó antes (p. ej. tras recargar): la voz no espera por él.
  const [following, setFollowing] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [approvals, setApprovals] = useState<PendingApproval[]>([]);
  const [viewer, setViewer] = useState<GeneratedFile | null>(null);
  const [view, setView] = useState<"chat" | "memoria" | "tareas" | "briefing">(
    "chat",
  );
  const [notices, setNotices] = useState<(TaskNotice & { key: number })[]>([]);
  const [memoryPending, setMemoryPending] = useState(0);

  const refreshMemoryCount = useCallback(async () => {
    try {
      const items = await fetchMemories();
      setMemoryPending(items.filter((m) => m.estado === "pendiente").length);
    } catch {
      setMemoryPending(0); // memoria no disponible
    }
  }, []);

  useEffect(() => {
    void refreshMemoryCount();
    const t = setInterval(() => void refreshMemoryCount(), 15000);
    return () => clearInterval(t);
  }, [refreshMemoryCount]);
  const bottom = useRef<HTMLDivElement>(null);
  const abort = useRef<AbortController | null>(null);
  // Cada seguimiento de un turno tiene su número: al cambiar de conversación, los eventos
  // del seguimiento anterior se ignoran (el turno sigue en el servidor).
  const generation = useRef(0);

  const refreshThreads = useCallback(() => {
    fetchThreads()
      .then(setThreads)
      .catch(() => undefined);
    fetchApprovals()
      .then(setApprovals)
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    fetchStatus()
      .then(setStatus)
      .catch((e: Error) =>
        setLoadError(`No se pudo conectar con el backend (${e.message}).`),
      );
    refreshThreads();
  }, [refreshThreads]);

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth" });
  }, [turns]);

  // Al recargar la página se vuelve a la conversación abierta (y a su turno en curso).
  useEffect(() => {
    try {
      if (threadId) sessionStorage.setItem("hilo", threadId);
    } catch {
      /* sin almacenamiento: no pasa nada */
    }
  }, [threadId]);
  const restoredOnce = useRef(false);
  const textarea = useRef<HTMLTextAreaElement | null>(null);
  // El cuadro crece con el texto (escrito o dictado) hasta 5 líneas; luego hace scroll.
  useLayoutEffect(() => {
    const el = textarea.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight}px`;
    el.scrollTop = el.scrollHeight;
  }, [input, view]);

  // Deja de seguir el turno en pantalla sin detenerlo: el asistente termina en el servidor.
  const detach = () => {
    generation.current += 1;
    abort.current?.abort();
    abort.current = null;
    setBusy(false);
    setFollowing(false);
  };

  const openThread = async (id: string) => {
    const t = await fetchThread(id);
    detach();
    setView("chat");
    setThreadId(id);
    const restored = fromStored(t.messages);
    if (t.running) {
      restored.push({ role: "assistant", text: "", tools: [], pending: true });
      setTurns(restored);
      const controller = new AbortController();
      abort.current = controller;
      setFollowing(true);
      const mine = generation.current;
      await run((apply) => followThread(id, apply, controller.signal));
      if (generation.current === mine) setFollowing(false);
      return;
    }
    if (t.pending_approval) {
      const last = restored[restored.length - 1];
      if (last?.role === "assistant") last.approval = t.pending_approval;
      else
        restored.push({
          role: "assistant",
          text: "",
          tools: [],
          approval: t.pending_approval,
        });
    }
    setTurns(restored);
  };

  useEffect(() => {
    if (restoredOnce.current) return;
    restoredOnce.current = true;
    let saved: string | null = null;
    try {
      saved = sessionStorage.getItem("hilo");
    } catch {
      saved = null;
    }
    if (saved) void openThread(saved).catch(() => undefined);
  }, []);

  const newThread = () => {
    detach();
    try {
      sessionStorage.removeItem("hilo");
    } catch {
      /* sin almacenamiento */
    }
    setView("chat");
    setThreadId(null);
    setTurns([]);
  };

  const updateLast = (fn: (t: Extract<Turn, { role: "assistant" }>) => void) =>
    setTurns((prev) => {
      const next = [...prev];
      const last = next[next.length - 1];
      if (last?.role === "assistant") {
        const copy = { ...last, tools: [...last.tools] };
        fn(copy);
        next[next.length - 1] = copy;
      }
      return next;
    });

  const applyEvent = (e: ChatEvent) => {
    switch (e.event) {
      case "thread":
        setThreadId(e.data.id);
        // El servidor ya creó la conversación: aparece en Recientes, marcada como activa.
        refreshThreads();
        break;
      case "token":
        updateLast((t) => (t.text += e.data.text));
        break;
      case "tool_start":
        updateLast((t) => t.tools.push({ ...e.data, done: false }));
        break;
      case "tool_end":
        updateLast((t) => {
          const i = t.tools.findIndex((x) => x.id === e.data.id);
          if (i >= 0) t.tools[i] = { ...t.tools[i], ...e.data, done: true };
        });
        break;
      case "approval":
        updateLast((t) => (t.approval = e.data));
        break;
      case "error":
        updateLast((t) => (t.error = e.data.message));
        break;
      case "stopped":
        updateLast((t) => (t.error = "Detenido."));
        break;
      case "done":
        updateLast((t) => (t.pending = false));
        break;
    }
  };

  const run = async (
    start: (apply: (e: ChatEvent) => void) => Promise<void>,
  ) => {
    const mine = generation.current;
    const current = () => generation.current === mine;
    setBusy(true);
    refreshThreads();
    try {
      await start((e) => current() && applyEvent(e));
    } catch (err) {
      if (current() && (err as Error).name !== "AbortError")
        updateLast((t) => (t.error = `Error: ${(err as Error).message}`));
    } finally {
      if (current()) {
        updateLast((t) => (t.pending = false));
        setBusy(false);
      }
      refreshThreads();
    }
  };

  // `fresh`: en una conversación nueva (la voz, cuando la abierta sigue trabajando).
  const send = async (
    text?: string,
    voz = false,
    fresh = false,
  ): Promise<string | null> => {
    let message = (text ?? input).trim();
    if (!message || (busy && !fresh)) return null;
    if (text === undefined) setInput("");
    if (research && text === undefined) {
      message = `${RESEARCH_PREFIX} ${message}`;
      setResearch(false);
    }
    setTurns((prev) => [
      ...(fresh ? [] : prev),
      { role: "user", text: message },
      { role: "assistant", text: "", tools: [], pending: true },
    ]);
    const controller = new AbortController();
    abort.current = controller;
    const target = fresh ? null : threadId;
    let thread = target;
    await run((apply) =>
      streamChat(
        message,
        target,
        (e) => {
          if (e.event === "thread") thread = e.data.id;
          apply(e);
        },
        controller.signal,
        voz,
      ),
    );
    return thread;
  };

  // Voz (8.2): lo dicho se envía como mensaje y la respuesta se escucha resumida.
  const [voice, setVoice] = useState<VoiceState>("idle");
  const [spoken, setSpoken] = useState("");
  const [hud, setHud] = useState(false); // modo HUD (10.2)
  const playback = useRef<Playback | null>(null);
  const talk = async (text: string) => {
    if (!text.trim()) return setVoice("idle");
    setVoice("thinking");
    const ack = playAck(); // «Déjame revisar.» mientras consulta
    // Si la conversación abierta sigue trabajando (se retomó al recargar), no se espera por
    // ella: la pregunta va a una conversación nueva y aquella termina en el servidor.
    const fresh = busy && following;
    if (fresh) detach();
    const thread = await send(text, true, fresh);
    ack.stop();
    if (!thread) return setVoice("idle");
    setVoice("speaking");
    setSpoken("");
    const p = speak(thread);
    playback.current = p;
    void p.text.then(setSpoken).catch(() => {});
    try {
      await p.done;
    } catch (e) {
      setDictationError(e instanceof Error ? e.message : "La voz falló.");
    } finally {
      playback.current = null;
      setVoice("idle");
    }
  };
  // Lo que muestra el HUD: la última pregunta y la última respuesta de la conversación.
  const hudTurn = useMemo<HudTurn | null>(() => {
    const lastAnswer = [...turns].reverse().find((t) => t.role === "assistant");
    const lastQuestion = [...turns].reverse().find((t) => t.role === "user");
    if (!lastAnswer && !lastQuestion) return null;
    const a = lastAnswer?.role === "assistant" ? lastAnswer : null;
    return {
      question: lastQuestion?.text ?? null,
      answer: a?.text ?? "",
      tools: a?.tools ?? [],
      pending: !!a?.pending,
      approval: !!(a?.approval && !a.resolved),
      error: a?.error,
    };
  }, [turns]);

  // «Escúchalo» (9.1): el briefing en voz desde el HUD, solo con conteos.
  const listenBriefing = async () => {
    playback.current?.stop();
    setDictationError(null);
    setVoice("speaking");
    setSpoken("");
    const p = speakBriefing();
    playback.current = p;
    void p.text.then(setSpoken).catch(() => {});
    try {
      await p.done;
    } catch (e) {
      setDictationError(e instanceof Error ? e.message : "La voz falló.");
    } finally {
      if (playback.current === p) {
        playback.current = null;
        setVoice("idle");
      }
    }
  };

  const stopSpeaking = () => {
    playback.current?.stop();
    playback.current = null;
    setVoice("idle");
  };

  const decide = async (decisions: Decision[], summary: string) => {
    if (!threadId || busy) return;
    // La tarjeta queda resuelta y la continuación del asistente va en un turno nuevo.
    setTurns((prev) => [
      ...prev.map((t) =>
        t.role === "assistant" && t.approval && !t.resolved
          ? { ...t, resolved: summary }
          : t,
      ),
      { role: "assistant", text: "", tools: [], pending: true },
    ]);
    const controller = new AbortController();
    abort.current = controller;
    await run((apply) =>
      streamDecision(threadId, decisions, apply, controller.signal),
    );
  };

  // Una versión corregida en el mismo turno reemplaza a la anterior: se muestra solo la última.
  // Avisos de tareas: en la página y, si hay permiso, como notificación de macOS.
  const notify = useCallback((n: TaskNotice) => {
    const key = Date.now() + Math.random();
    setNotices((prev) => [...prev, { ...n, key }]);
    window.setTimeout(
      () => setNotices((prev) => prev.filter((x) => x.key !== key)),
      10000,
    );
    if (
      typeof Notification !== "undefined" &&
      Notification.permission === "granted"
    ) {
      const note = new Notification(n.text, {
        body: n.run.titulo,
        tag: n.run.id,
      });
      note.onclick = () => {
        window.focus();
        void openThreadRef.current(n.run.hilo);
      };
    }
    refreshThreads();
  }, []);
  const tasks = useJobs(notify);

  // Aviso del briefing diario (9.1): notificación de macOS cuando aparece uno nuevo.
  useEffect(() => {
    const check = () =>
      fetchBriefing()
        .then(({ briefing }) => {
          if (!briefing) return;
          let seen: string | null = null;
          try {
            seen = localStorage.getItem("briefing-visto");
            localStorage.setItem("briefing-visto", briefing.generado);
          } catch {
            return;
          }
          const fresh =
            Date.now() - new Date(briefing.generado).getTime() < 2 * 3600_000;
          if (seen === null || seen === briefing.generado || !fresh) return;
          if (
            typeof Notification !== "undefined" &&
            Notification.permission === "granted"
          ) {
            const note = new Notification("Tu briefing del día está listo", {
              body:
                briefing.destacado ??
                "Agenda, asignaciones y proyectos en riesgo.",
              tag: `briefing-${briefing.fecha}`,
            });
            note.onclick = () => {
              window.focus();
              setHud(false);
              setView("briefing");
            };
          }
        })
        .catch(() => {});
    void check();
    const t = setInterval(check, 5 * 60_000);
    return () => clearInterval(t);
  }, []);
  const currentRun = tasks.jobs.ejecuciones.find((r) => r.hilo === threadId);
  // Cuando cambia una tarea, la lista de conversaciones también (punto de "trabajando").
  useEffect(() => {
    refreshThreads();
  }, [tasks.jobs, refreshThreads]);
  // Al volver a la pestaña, la lista y las aprobaciones, al día.
  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState === "visible") refreshThreads();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [refreshThreads]);
  const openThreadRef = useRef(openThread);
  openThreadRef.current = openThread;

  const replaced = useMemo(() => {
    const last = new Map<string, string>();
    const all: GeneratedFile[] = [];
    for (const t of turns)
      if (t.role === "assistant")
        for (const tool of t.tools)
          for (const f of tool.files ?? []) all.push(f);
    for (const f of all)
      if (f.tipo === "documento" && f.serie)
        last.set(`${f.serie}:${f.version ?? 1}`, f.id);
    return new Set(
      all
        .filter(
          (f) =>
            f.tipo === "documento" &&
            f.serie &&
            last.get(`${f.serie}:${f.version ?? 1}`) !== f.id,
        )
        .map((f) => f.id),
    );
  }, [turns]);

  // Detener de verdad: el servidor cancela el turno y avisa por el mismo flujo.
  const stop = () => {
    if (threadId) void stopThread(threadId).catch(() => abort.current?.abort());
    else abort.current?.abort();
  };

  // Si en la conversación abierta empieza a trabajar algo en segundo plano (p. ej. una
  // investigación profunda lanzada desde aquí), se sigue en vivo sin recargar.
  useEffect(() => {
    if (busy || view !== "chat" || !threadId) return;
    if (threads.some((t) => t.id === threadId && t.running))
      void openThread(threadId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [threads, busy, threadId, view]);

  // Mientras algún hilo trabaja, la lista se refresca para mostrar cuándo termina.
  const anyRunning = busy || threads.some((t) => t.running);
  useEffect(() => {
    if (!anyRunning) return;
    const timer = setInterval(refreshThreads, 4000);
    return () => clearInterval(timer);
  }, [anyRunning, refreshThreads]);

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand">{status?.assistant ?? "Asistente"}</div>
        <button className="nav-item" onClick={newThread}>
          <Icon d={ICONS.plus} />
          Nueva conversación
        </button>
        <button
          className={view === "tareas" ? "nav-item active" : "nav-item"}
          onClick={() => setView((v) => (v === "tareas" ? "chat" : "tareas"))}
        >
          <Icon d={ICONS.tasks} />
          Tareas
          {tasks.waiting > 0 ? (
            <span className="badge">{tasks.waiting} por aprobar</span>
          ) : (
            tasks.active > 0 && (
              <span className="badge calm">{tasks.active} en curso</span>
            )
          )}
        </button>
        <button
          className={view === "briefing" ? "nav-item active" : "nav-item"}
          onClick={() =>
            setView((v) => (v === "briefing" ? "chat" : "briefing"))
          }
        >
          <Icon d={ICONS.briefing} />
          Briefing
        </button>
        <button
          className="nav-item"
          onClick={() => {
            // El HUD usa su propia conversación: la voz nunca cae en una investigación u
            // otra conversación larga que esté abierta (sigue en Recientes).
            newThread();
            setHud(true);
          }}
          title="Pantalla completa con la voz al centro"
        >
          <Icon d={ICONS.hud} />
          Modo HUD
        </button>
        <button
          className={view === "memoria" ? "nav-item active" : "nav-item"}
          onClick={() => setView((v) => (v === "memoria" ? "chat" : "memoria"))}
        >
          <Icon d={ICONS.memory} />
          Memoria
          {memoryPending > 0 && (
            <span className="badge">{memoryPending} por aprobar</span>
          )}
        </button>
        {approvals.length > 0 && (
          <button
            className="nav-item warn"
            onClick={() => openThread(approvals[0].thread_id)}
            title={approvals.map((a) => a.title).join("\n")}
          >
            <Icon d={ICONS.alert} />
            {approvals.length}{" "}
            {approvals.length === 1
              ? "aprobación pendiente"
              : "aprobaciones pendientes"}
          </button>
        )}
        <div className="section-label">Recientes</div>
        <nav className="threads">
          {threads.map((t) => (
            <button
              key={t.id}
              className={
                (t.id === threadId ? "thread active" : "thread") +
                (t.running ? " running" : "")
              }
              onClick={() => void openThread(t.id)}
              title={t.running ? `${t.title}\n(trabajando…)` : t.title}
            >
              {t.running && (
                <span className="working-dot" aria-label="trabajando" />
              )}
              {t.title}
            </button>
          ))}
        </nav>
        <StatusPanel status={status} error={loadError} />
      </aside>

      {view === "memoria" ? (
        <main className="chat">
          <div className="topbar">
            <span className="title">Memoria</span>
          </div>
          <div className="memory">
            <div className="column">
              <MemoryPanel onChange={refreshMemoryCount} />
            </div>
          </div>
        </main>
      ) : view === "briefing" ? (
        <main className="chat">
          <div className="topbar">
            <span className="title">Briefing</span>
          </div>
          <div className="memory">
            <div className="column wide">
              <BriefingView
                onAsk={(text) => {
                  newThread();
                  void send(text, false, true);
                }}
              />
            </div>
          </div>
        </main>
      ) : view === "tareas" ? (
        <main className="chat">
          <div className="topbar">
            <span className="title">Tareas</span>
          </div>
          <div className="memory">
            <div className="column">
              <TasksPanel
                jobs={tasks.jobs}
                refresh={tasks.refresh}
                onOpen={(id) => void openThread(id)}
              />
            </div>
          </div>
        </main>
      ) : (
        <main className="chat">
          <div className="topbar">
            <span className="title">
              {threads.find((t) => t.id === threadId)?.title ??
                "Nueva conversación"}
            </span>
          </div>
          <div className="messages">
            <div className="column">
              {turns.length === 0 && (
                <div className="empty">
                  <h1>
                    {status?.user
                      ? `Hola ${status.user}, ¿En qué te ayudo?`
                      : "¿En qué te ayudo?"}
                  </h1>
                </div>
              )}
              {turns.map((t, i) =>
                t.role === "user" ? (
                  <UserMessage key={i} text={t.text} run={currentRun} />
                ) : (
                  <div key={i} className="msg assistant">
                    {t.tools.length > 0 && <ToolTraceView tools={t.tools} />}
                    <GeneratedFiles
                      files={t.tools
                        .flatMap((x) => x.files ?? [])
                        .filter((f) => !replaced.has(f.id))}
                      onOpen={setViewer}
                    />
                    {t.text ? (
                      <Markdown remarkPlugins={[remarkGfm]}>{t.text}</Markdown>
                    ) : (
                      t.pending && (
                        <span className="thinking">Consultando…</span>
                      )
                    )}
                    {t.approval && (
                      <ApprovalCard
                        approval={t.approval}
                        resolved={t.resolved}
                        disabled={busy}
                        onDecide={decide}
                      />
                    )}
                    {t.error && <div className="error">{t.error}</div>}
                    {t.text && !t.pending && <MessageActions text={t.text} />}
                  </div>
                ),
              )}
              <div ref={bottom} />
            </div>
          </div>

          <div className="composer-wrap">
            <div className="column">
              <form
                className="composer"
                onSubmit={(e) => {
                  e.preventDefault();
                  void send();
                }}
              >
                <textarea
                  ref={textarea}
                  value={input}
                  onChange={(e) => {
                    setInput(e.target.value);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey) {
                      e.preventDefault();
                      void send();
                    }
                  }}
                  placeholder={
                    research
                      ? "¿Qué quieres investigar a fondo?"
                      : "Escribe tu pregunta"
                  }
                  rows={1}
                  disabled={busy}
                />
                <div className="composer-actions">
                  {!hud && (
                    <VoiceButton
                      state={voice}
                      enabled={!!status?.dictation?.ok && !!status?.voice?.ok}
                      disabled={busy}
                      onStart={() => {
                        setDictationError(null);
                        setVoice("listening");
                      }}
                      onUtterance={(text) => {
                        if (text) void talk(text);
                        else setVoice("idle");
                      }}
                      onStopSpeaking={stopSpeaking}
                      onError={setDictationError}
                    />
                  )}
                  <DictationButton
                    enabled={!!status?.dictation?.ok}
                    disabled={busy}
                    onText={(text) => {
                      setDictationError(null);
                      setInput((prev) =>
                        prev.trim() ? `${prev.trimEnd()} ${text}` : text,
                      );
                      textarea.current?.focus();
                    }}
                    onError={setDictationError}
                  />
                  <button
                    type="button"
                    className={research ? "mode-toggle on" : "mode-toggle"}
                    onClick={() => setResearch((v) => !v)}
                    disabled={busy}
                    title="Investigación profunda: varias búsquedas y un informe con citas"
                  >
                    <Icon d={ICONS.research} />
                    <span>Investigación profunda</span>
                  </button>
                  {busy ? (
                    <button
                      type="button"
                      className="send stop"
                      onClick={stop}
                      title="Detener"
                    >
                      <Icon d={ICONS.stop} />
                    </button>
                  ) : (
                    <button
                      type="submit"
                      className="send"
                      disabled={!input.trim()}
                      title="Enviar (Enter)"
                    >
                      <Icon d={ICONS.send} />
                    </button>
                  )}
                </div>
              </form>
              {dictationError && (
                <div className="dictation-error" role="alert">
                  {dictationError}
                  <button type="button" onClick={() => setDictationError(null)}>
                    ×
                  </button>
                </div>
              )}
              <div className="disclaimer">
                El asistente puede equivocarse: verifica en la fuente lo
                importante. Shift+Enter para nueva línea.
              </div>
            </div>
          </div>
        </main>
      )}
      {notices.length > 0 && (
        <div className="toasts">
          {notices.map((n) => (
            <button
              key={n.key}
              className={`toast ${n.run.estado}`}
              onClick={() => {
                setNotices((prev) => prev.filter((x) => x.key !== n.key));
                void openThread(n.run.hilo);
              }}
            >
              <strong>{n.text}</strong>
              <span>{n.run.titulo}</span>
            </button>
          ))}
        </div>
      )}
      {hud && (
        <Hud
          status={status}
          turn={hudTurn}
          voice={voice}
          voiceEnabled={!!status?.dictation?.ok && !!status?.voice?.ok}
          busy={busy && !following}
          spoken={spoken}
          error={dictationError}
          playbackLevel={() => playback.current?.level() ?? 0}
          onStart={() => {
            setDictationError(null);
            setVoice("listening");
          }}
          onUtterance={(text) => {
            if (text) void talk(text);
            else setVoice("idle");
          }}
          onStopSpeaking={stopSpeaking}
          onError={setDictationError}
          onExit={() => setHud(false)}
          onOpenChat={() => setHud(false)}
          onListenBriefing={() => void listenBriefing()}
          onAsk={(text) => {
            // «Agendar» desde Estrategia: conversación nueva en el chat, con la aprobación.
            setHud(false);
            newThread();
            void send(text, false, true);
          }}
        />
      )}
      {viewer && (
        <DocumentViewer
          file={viewer}
          busy={busy}
          onClose={() => setViewer(null)}
          onRequest={(text) => {
            void send(
              `Cambios en el documento «${viewer.nombre}» (versión ${viewer.version ?? 1}): ${text}`,
            );
          }}
        />
      )}
    </div>
  );
}

function ToolTraceView({ tools }: { tools: ToolTrace[] }) {
  return (
    <details className="trace">
      <summary>
        Fuentes consultadas: {tools.length}{" "}
        {tools.length === 1 ? "herramienta" : "herramientas"}
      </summary>
      <ul>
        {tools.map((t) => (
          <li key={t.id}>
            <span
              className={
                !t.done ? "dot run" : t.ok === false ? "dot bad" : "dot ok"
              }
            />
            <code>
              {t.connector ? `${t.connector} · ` : ""}
              {t.name}
            </code>
            {t.done && t.chars !== undefined && (
              <span className="muted"> {t.chars} caracteres</span>
            )}
            {t.sub && t.sub.length > 0 && (
              <ul className="sub-calls">
                {t.sub.map((c, j) => (
                  <li key={j}>
                    <span className={c.ok ? "dot ok" : "dot bad"} />
                    <code>
                      {c.connector ? `${c.connector} · ` : ""}
                      {c.name}
                    </code>
                  </li>
                ))}
              </ul>
            )}
            {t.args && Object.keys(t.args).length > 0 && (
              <pre>{JSON.stringify(t.args, null, 2)}</pre>
            )}
          </li>
        ))}
      </ul>
    </details>
  );
}

function StatusPanel({
  status,
  error,
}: {
  status: Status | null;
  error: string | null;
}) {
  if (error) return <div className="status error">{error}</div>;
  if (!status) return <div className="status muted">Cargando estado…</div>;
  const bad =
    status.connectors.some((c) => c.state === "error") ||
    (status.privacy?.enabled &&
      status.privacy.detector !== "spacy" &&
      (!status.privacy.ok || status.privacy.degraded)) ||
    (status.storage && !status.storage.memory?.ok) ||
    (status.sandbox?.enabled && (!status.sandbox.ok || !!status.sandbox.error));
  return (
    <details className="status">
      <summary>
        <span className={bad ? "dot warn" : "dot ok"} />
        {bad ? "Estado: revisar" : "Todo conectado"}
        <span className="muted"> · {status.model.name}</span>
        <span className="chev">
          <Icon d={ICONS.chevron} />
        </span>
      </summary>
      <div className="status-rows">
        <div className="row">
          <span className="dot ok" />
          Modelo: {status.model.name}
        </div>
        {status.privacy && <PrivacyRow p={status.privacy} />}
        {status.sandbox && <SandboxRow s={status.sandbox} />}
        <KnowledgeRows />
        {status.storage && (
          <div className="row" title={status.storage.memory?.detail}>
            <span
              className={status.storage.memory?.ok ? "dot ok" : "dot bad"}
            />
            Memoria
            <span className="muted">
              {" "}
              —{" "}
              {status.storage.database === "postgres"
                ? "Postgres + pgvector"
                : "SQLite"}
              {status.storage.memory?.ok
                ? ", embeddings locales"
                : ", sin embeddings"}
            </span>
          </div>
        )}
        {status.connectors.map((c) => (
          <div key={c.name} className="row" title={c.detail}>
            <span
              className={
                c.state === "ok"
                  ? "dot ok"
                  : c.state === "error"
                    ? "dot bad"
                    : "dot off"
              }
            />
            {c.name}
            <span className="muted">
              {" "}
              — {c.state === "disabled" ? "pendiente" : c.detail}
            </span>
          </div>
        ))}
      </div>
    </details>
  );
}

function PrivacyRow({ p }: { p: PrivacyStatus }) {
  if (!p.enabled)
    return (
      <div className="row">
        <span className="dot off" />
        Privacidad<span className="muted"> — desactivada</span>
      </div>
    );
  const healthy = p.detector === "spacy" || (p.ok && !p.degraded);
  const detail =
    p.detector === "spacy"
      ? "spaCy"
      : healthy
        ? `${p.model} local${p.latencia_ms ? ` · ${p.latencia_ms} ms` : ""}`
        : "degradada: Qwen no responde, se usa spaCy";
  return (
    <div className="row" title={p.error ?? detail}>
      <span className={healthy ? "dot ok" : "dot bad"} />
      Privacidad<span className="muted"> — {detail}</span>
    </div>
  );
}

function SandboxRow({ s }: { s: SandboxStatus }) {
  if (!s.enabled)
    return (
      <div className="row">
        <span className="dot off" />
        Sandbox de código<span className="muted"> — no configurado</span>
      </div>
    );
  const healthy = !!s.ok && !s.error;
  const detail = !s.ok
    ? "no responde"
    : s.error
      ? s.error
      : `${s.listos ?? 0} listo${s.listos === 1 ? "" : "s"}` +
        (s.preparando ? `, ${s.preparando} preparando` : "") +
        (s.en_uso ? ` · ${s.en_uso} en uso` : "");
  return (
    <div className="row" title={s.error ?? detail}>
      <span className={healthy ? "dot ok" : "dot bad"} />
      Sandbox de código<span className="muted"> — {detail}</span>
    </div>
  );
}

function GeneratedFiles({
  files,
  onOpen,
}: {
  files: GeneratedFile[];
  onOpen: (f: GeneratedFile) => void;
}) {
  if (files.length === 0) return null;
  return (
    <div className="generated">
      {files.map((f) =>
        f.inline ? (
          <GeneratedImage key={f.id} file={f} />
        ) : f.tipo === "documento" ? (
          <DocumentCard key={f.id} file={f} onOpen={() => onOpen(f)} />
        ) : (
          <FileChip key={f.id} file={f} />
        ),
      )}
    </div>
  );
}

function useFileUrl(id: string, load: boolean) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!load) return;
    let alive = true;
    let created: string | null = null;
    fetchFileBlob(id)
      .then((u) => {
        created = u;
        if (alive) setUrl(u);
        else URL.revokeObjectURL(u);
      })
      .catch(() => alive && setFailed(true));
    return () => {
      alive = false;
      if (created) URL.revokeObjectURL(created);
    };
  }, [id, load]);
  return { url, failed };
}

function GeneratedImage({ file }: { file: GeneratedFile }) {
  const { url, failed } = useFileUrl(file.id, true);
  if (failed)
    return <div className="file-chip muted">{file.nombre}: no disponible</div>;
  if (!url) return <div className="figure loading">Cargando gráfico…</div>;
  return (
    <figure className="figure">
      <img src={url} alt={file.titulo || file.nombre} />
      <figcaption>
        <a href={url} download={file.nombre}>
          Descargar {file.nombre}
        </a>
      </figcaption>
    </figure>
  );
}

function DocumentCard({
  file,
  onOpen,
}: {
  file: GeneratedFile;
  onOpen: () => void;
}) {
  const { url } = useFileUrl(file.vista_previa ?? "", !!file.vista_previa);
  const ext = file.nombre.split(".").pop()?.toUpperCase() ?? "";
  const viewable = !!file.pdf || isText(file);
  return (
    <div className="doc-card">
      <button
        className="doc-preview"
        onClick={onOpen}
        disabled={!viewable}
        title={viewable ? "Abrir en el visor" : "Sin vista disponible"}
      >
        {url ? (
          <img src={url} alt={`Vista previa de ${file.nombre}`} />
        ) : (
          <span className="doc-icon">{ext}</span>
        )}
      </button>
      <div className="doc-info">
        <FileChip file={file} />
        <span className="muted">
          Versión {file.version ?? 1}
          {file.paginas ? ` · ${file.paginas} páginas` : ""}
        </span>
        {viewable && (
          <button className="link-button" onClick={onOpen}>
            Abrir y pedir cambios
          </button>
        )}
      </div>
    </div>
  );
}

function isText(file: GeneratedFile): boolean {
  return /\.(md|txt)$/i.test(file.nombre);
}

function useFileText(id: string, load: boolean): string | null {
  const [text, setText] = useState<string | null>(null);
  useEffect(() => {
    if (!load) return;
    let alive = true;
    fetchFileBlob(id)
      .then(async (u) => {
        const t = await (await fetch(u)).text();
        URL.revokeObjectURL(u);
        if (alive) setText(t);
      })
      .catch(() => alive && setText("No se pudo cargar el documento."));
    return () => {
      alive = false;
    };
  }, [id, load]);
  return text;
}

function DocumentViewer({
  file,
  busy,
  onClose,
  onRequest,
}: {
  file: GeneratedFile;
  busy: boolean;
  onClose: () => void;
  onRequest: (text: string) => void;
}) {
  const textual = isText(file);
  const { url, failed } = useFileUrl(file.pdf ?? "", !!file.pdf && !textual);
  const content = useFileText(file.id, textual);
  const [text, setText] = useState("");
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  const submit = () => {
    if (!text.trim() || busy) return;
    onRequest(text.trim());
    setText("");
  };
  return (
    <aside className="viewer" aria-label={`Visor de ${file.nombre}`}>
      <div className="viewer-head">
        <div className="viewer-title">
          <strong>{file.nombre}</strong>
          <span className="muted"> · versión {file.version ?? 1}</span>
        </div>
        <FileChip file={file} />
        <button className="icon-button" onClick={onClose} title="Cerrar (Esc)">
          ✕
        </button>
      </div>
      <div className="viewer-body">
        {textual ? (
          content === null ? (
            <div className="muted pad">Cargando…</div>
          ) : file.nombre.endsWith(".md") ? (
            <div className="text-doc markdown">
              <Markdown remarkPlugins={[remarkGfm]}>{content}</Markdown>
            </div>
          ) : (
            <pre className="text-doc">{content}</pre>
          )
        ) : failed ? (
          <div className="muted pad">No se pudo cargar el documento.</div>
        ) : url ? (
          <iframe title={file.nombre} src={url} />
        ) : (
          <div className="muted pad">Cargando…</div>
        )}
      </div>
      <form
        className="viewer-ask"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <textarea
          value={text}
          placeholder="Pide cambios: «agrega una sección de riesgos», «resume la introducción»…"
          rows={2}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              submit();
            }
          }}
        />
        <button type="submit" disabled={busy || !text.trim()}>
          {busy ? "Trabajando…" : "Pedir cambios"}
        </button>
      </form>
    </aside>
  );
}

function FileChip({ file }: { file: GeneratedFile }) {
  const [busy, setBusy] = useState(false);
  const download = async () => {
    setBusy(true);
    try {
      const u = await fetchFileBlob(file.id);
      const a = document.createElement("a");
      a.href = u;
      a.download = file.nombre;
      a.click();
      setTimeout(() => URL.revokeObjectURL(u), 10_000);
    } finally {
      setBusy(false);
    }
  };
  return (
    <button className="file-chip" onClick={download} disabled={busy}>
      <span className="file-ext">
        {file.nombre.split(".").pop()?.toUpperCase()}
      </span>
      <span>{file.nombre}</span>
      <span className="muted">{formatBytes(file.bytes)}</span>
    </button>
  );
}

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

// Los mensajes internos de las tareas en segundo plano se muestran compactos: la instrucción
// completa queda plegada y el aviso de límite, como una nota.
const TASK_RE =
  /^\[(Tarea en segundo plano|Investigación profunda): «([^»]*)»\]\n([\s\S]*?)\n\n\(Trabajas sin el usuario delante[\s\S]*$/;
const RESEARCH_PREFIX = "Investigación profunda:";
const LIMIT_RE = /^\[Sistema\] La tarea se detuvo: ([^.]*)\./;

function UserMessage({ text, run }: { text: string; run?: JobRun }) {
  const task = TASK_RE.exec(text);
  if (task) {
    const estado = run?.estado; // sin dato (tarea antigua): sin estado
    return (
      <div className={`task-brief ${estado ?? ""}`}>
        <div className="task-brief-head">
          <Icon d={estado === "terminada" ? ICONS.check : ICONS.tasks} />
          <span>
            {task[1]}: <strong>{task[2]}</strong>
          </span>
          {estado && (
            <span className={`task-state ${estado}`}>
              {STATE_LABELS[estado]}
            </span>
          )}
        </div>
        <details>
          <summary>
            {task[1] === "Investigación profunda"
              ? "Ver el plan"
              : "Ver la instrucción"}
          </summary>
          <p>{task[3]}</p>
        </details>
      </div>
    );
  }
  if (text.startsWith("Here is a summary of the conversation to date"))
    return (
      <div className="task-note">
        La conversación anterior se resumió para ahorrar contexto.
      </div>
    );
  const limit = LIMIT_RE.exec(text);
  if (limit)
    return (
      <div className="task-note">
        La tarea se detuvo ({limit[1]}): entrega el resultado parcial.
      </div>
    );
  return <div className="msg user">{text}</div>;
}

function fromStored(messages: StoredMessage[]): Turn[] {
  const turns: Turn[] = [];
  const results = new Map(
    messages.flatMap((m) => (m.role === "tool" ? [[m.id, m] as const] : [])),
  );
  for (const m of messages) {
    if (m.role === "user") turns.push({ role: "user", text: m.text });
    if (m.role === "assistant") {
      const tools = m.tools.map((t) => {
        const r = results.get(t.id);
        return {
          ...t,
          done: true,
          chars: r?.chars,
          ok: r?.ok,
          files: r?.files,
          sub: r?.sub,
        };
      });
      const last = turns[turns.length - 1];
      // Un turno del asistente puede abarcar varios mensajes (llamadas y respuesta final).
      if (last?.role === "assistant") {
        last.tools.push(...tools);
        last.text += m.text;
      } else {
        turns.push({ role: "assistant", text: m.text, tools });
      }
    }
  }
  return turns;
}

const ACTION_LABELS: Record<string, string> = {
  crear_tarea: "Crear tarea en segundo plano",
  investigar: "Lanzar investigación profunda",
  buscar_web_con_datos: "Buscar en la web con datos de la conversación",
  create_item: "Crear asignación",
  change_item_column_values: "Actualizar asignación",
  create_update: "Comentar en asignación",
  delete_item: "Eliminar asignación (va a la papelera de Monday 30 días)",
  mail_send: "Enviar correo",
  mail_reply: "Responder correo",
  mail_save_draft: "Guardar borrador de correo",
  files_create_folder: "Crear carpeta en tars",
  files_upload: "Crear archivo en tars",
  files_update: "Reemplazar contenido de archivo en tars",
  files_rename: "Renombrar en tars",
  files_move: "Mover dentro de tars",
};

const DESTRUCTIVE = new Set(["delete_item"]);

function ApprovalCard({
  approval,
  resolved,
  disabled,
  onDecide,
}: {
  approval: Approval;
  resolved?: string;
  disabled: boolean;
  onDecide: (d: Decision[], summary: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(() =>
    JSON.stringify(
      approval.actions.map((a) => a.args),
      null,
      2,
    ),
  );
  const [comment, setComment] = useState("");
  const [rejecting, setRejecting] = useState(false);
  const [parseError, setParseError] = useState<string | null>(null);
  const blocked = approval.actions.some((a) => a.blocked_reason);

  if (resolved) return <div className="approval resolved">{resolved}</div>;

  const approve = () => {
    // Al confirmar una tarea en segundo plano se piden (una vez) los avisos de macOS.
    if (
      approval.actions.some((a) => a.name === "crear_tarea") &&
      typeof Notification !== "undefined" &&
      Notification.permission === "default"
    )
      void Notification.requestPermission();
    onDecide(
      approval.actions.map(() => ({ type: "approve" })),
      "✓ Aprobado",
    );
  };
  const reject = () =>
    onDecide(
      approval.actions.map(() => ({
        type: "reject",
        message: comment.trim() || undefined,
      })),
      `✗ Rechazado${comment.trim() ? `: ${comment.trim()}` : ""}`,
    );
  const saveEdit = () => {
    try {
      const parsed = JSON.parse(draft) as Record<string, unknown>[];
      if (!Array.isArray(parsed) || parsed.length !== approval.actions.length)
        throw new Error(
          `Se esperaba una lista con ${approval.actions.length} elemento(s).`,
        );
      setParseError(null);
      onDecide(
        parsed.map((args) => ({ type: "edit", args })),
        "✎ Editado y aprobado",
      );
    } catch (e) {
      setParseError((e as Error).message);
    }
  };

  return (
    <div
      className={
        approval.actions.some((a) => DESTRUCTIVE.has(a.name))
          ? "approval destructive"
          : "approval"
      }
    >
      <div className="approval-title">Requiere tu aprobación</div>
      {approval.actions.map((a, i) => (
        <ActionPreview key={i} action={a} />
      ))}
      {editing && (
        <>
          <textarea
            className="approval-edit"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            rows={Math.min(16, draft.split("\n").length + 1)}
          />
          {parseError && <div className="error">{parseError}</div>}
        </>
      )}
      {rejecting && (
        <input
          className="approval-comment"
          placeholder="Motivo del rechazo (opcional, se lo paso al asistente)"
          value={comment}
          onChange={(e) => setComment(e.target.value)}
        />
      )}
      <div className="approval-buttons">
        {!editing && !rejecting && (
          <>
            <button
              className="ok"
              onClick={approve}
              disabled={disabled || blocked}
            >
              Aprobar
            </button>
            <button
              onClick={() => setEditing(true)}
              disabled={disabled || blocked}
            >
              Editar
            </button>
            <button
              className="bad"
              onClick={() => setRejecting(true)}
              disabled={disabled}
            >
              Rechazar
            </button>
          </>
        )}
        {editing && (
          <>
            <button className="ok" onClick={saveEdit} disabled={disabled}>
              Guardar y aprobar
            </button>
            <button onClick={() => setEditing(false)}>Cancelar</button>
          </>
        )}
        {rejecting && (
          <>
            <button className="bad" onClick={reject} disabled={disabled}>
              Confirmar rechazo
            </button>
            <button onClick={() => setRejecting(false)}>Cancelar</button>
          </>
        )}
      </div>
    </div>
  );
}

function ActionPreview({ action }: { action: ApprovalAction }) {
  const { columnValues, body, content, ...rest } = action.args as Record<
    string,
    unknown
  >;
  let columns: Record<string, unknown> | null = null;
  if (typeof columnValues === "string") {
    try {
      columns = JSON.parse(columnValues) as Record<string, unknown>;
    } catch {
      columns = { columnValues };
    }
  } else if (columnValues && typeof columnValues === "object") {
    columns = columnValues as Record<string, unknown>;
  }
  return (
    <div className="action">
      <div className="action-head">
        <strong>{ACTION_LABELS[action.name] ?? action.name}</strong>
        <code>
          {action.connector ? `${action.connector} · ` : ""}
          {action.name}
        </code>
      </div>
      {action.blocked_reason && (
        <div className="error">
          No se puede aprobar: {action.blocked_reason}
        </div>
      )}
      {(action.warnings ?? []).map((w, i) => (
        <div key={i} className="warning">
          ⚠ {w}
        </div>
      ))}
      <dl>
        {Object.entries(rest)
          .filter(([k]) => !(k === "recurrencia" && rest.recurrencia_texto))
          .map(([k, v]) => (
            <Field key={k} name={FIELD_LABELS[k] ?? k} value={v} />
          ))}
        {columns &&
          Object.entries(columns).map(([k, v]) => (
            <Field key={k} name={`columna ${k}`} value={v} />
          ))}
        {typeof body === "string" && (
          <Field
            name={action.name.startsWith("mail_") ? "cuerpo" : "comentario"}
            value={body}
          />
        )}
        {typeof content === "string" && (
          <Field name="contenido" value={content} />
        )}
      </dl>
    </div>
  );
}

const FIELD_LABELS: Record<string, string> = {
  titulo: "título",
  instruccion: "instrucción",
  plazo_horas: "plazo (horas)",
  recurrencia_texto: "se repite",
  pregunta: "pregunta",
  subpreguntas: "plan",
  fuentes_internas: "fuentes internas",
  documento: "documento",
};

function Field({ name, value }: { name: string; value: unknown }) {
  return (
    <>
      <dt>{name}</dt>
      <dd>
        {Array.isArray(value) ? (
          <ol className="field-list">
            {value.map((v, i) => (
              <li key={i}>{String(v)}</li>
            ))}
          </ol>
        ) : typeof value === "boolean" ? (
          value ? (
            "sí"
          ) : (
            "no"
          )
        ) : typeof value === "string" ? (
          value
        ) : (
          JSON.stringify(value)
        )}
      </dd>
    </>
  );
}

const ICONS = {
  plus: "M12 5v14M5 12h14",
  tasks: "M12 7v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z",
  briefing: "M4 6h16M4 11h16M4 16h8M14 17l2.5 2.5L21 15",
  hud: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zm0 4a5 5 0 1 0 0 10 5 5 0 0 0 0-10zm0 4a1 1 0 1 0 0 2 1 1 0 0 0 0-2z",
  research:
    "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM21 21l-4.35-4.35M8 11h6M11 8v6",
  memory:
    "M9 4a3 3 0 0 0-3 3v.5A3 3 0 0 0 4 10.3a3 3 0 0 0 1 4.9A3 3 0 0 0 9 19a3 3 0 0 0 3-1.5V5.5A3 3 0 0 0 9 4zM15 4a3 3 0 0 1 3 3v.5a3 3 0 0 1 2 2.8 3 3 0 0 1-1 4.9A3 3 0 0 1 15 19a3 3 0 0 1-3-1.5",
  alert:
    "M12 9v4M12 17h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z",
  send: "M12 19V5M5 12l7-7 7 7",
  stop: "M6 6h12v12H6z",
  chevron: "M6 15l6-6 6 6",
  copy: "M9 9h10v10H9zM5 15V5h10",
  check: "M5 12l5 5L20 7",
};

function Icon({ d }: { d: string }) {
  return (
    <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">
      <path d={d} />
    </svg>
  );
}

function MessageActions({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="msg-actions">
      <button
        title={copied ? "Copiado" : "Copiar"}
        onClick={() => {
          void navigator.clipboard.writeText(text).then(() => {
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
          });
        }}
      >
        <Icon d={copied ? ICONS.check : ICONS.copy} />
      </button>
    </div>
  );
}

const SOURCE_NAMES: Record<string, string> = {
  conocimiento: "Documentos estratégicos",
  correo: "Correo (90 días)",
  tars: "Archivos de tars",
  monday: "Monday",
  plaud: "Reuniones (Plaud)",
};

function KnowledgeRows() {
  const [data, setData] = useState<Record<string, KnowledgeSource> | null>(
    null,
  );
  const load = useCallback(async () => {
    try {
      const r = await fetchKnowledge();
      setData(r.disponible ? r.fuentes : null);
    } catch {
      setData(null);
    }
  }, []);
  useEffect(() => {
    void load();
    const t = setInterval(() => void load(), 10000);
    return () => clearInterval(t);
  }, [load]);
  if (!data) return null;
  return (
    <>
      <div className="row status-sub">
        Búsqueda en documentos
        <button
          className="link-btn"
          onClick={() => void reindexKnowledge().then(load)}
          title="Revisar ahora todas las fuentes"
        >
          Reindexar
        </button>
      </div>
      {Object.entries(data).map(([name, s]) => {
        const dot =
          s.estado === "ok"
            ? "dot ok"
            : s.estado === "indexando"
              ? "dot run"
              : s.estado === "error"
                ? "dot bad"
                : "dot off";
        const detail =
          s.estado === "indexando"
            ? `indexando ${s.progreso ?? "…"}`
            : s.estado === "error"
              ? `error: ${s.error}`
              : s.estado === "ok" || s.documentos
                ? `${s.documentos} docs · ${s.fragmentos} fragmentos`
                : s.estado;
        return (
          <div key={name} className="row" title={s.error ?? detail}>
            <span className={dot} />
            {SOURCE_NAMES[name] ?? name}
            <span className="muted"> — {detail}</span>
          </div>
        );
      })}
    </>
  );
}
