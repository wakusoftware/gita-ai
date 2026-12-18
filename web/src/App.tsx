import { useCallback, useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  fetchStatus,
  fetchThread,
  fetchThreads,
  streamChat,
  type Status,
  type StoredMessage,
  type Thread,
  type ToolTrace,
} from "./api";

type Turn =
  | { role: "user"; text: string }
  | { role: "assistant"; text: string; tools: ToolTrace[]; error?: string; pending?: boolean };

export default function App() {
  const [status, setStatus] = useState<Status | null>(null);
  const [threads, setThreads] = useState<Thread[]>([]);
  const [threadId, setThreadId] = useState<string | null>(null);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const abort = useRef<AbortController | null>(null);

  const refreshThreads = useCallback(() => {
    fetchThreads().then(setThreads).catch(() => undefined);
  }, []);

  useEffect(() => {
    fetchStatus()
      .then(setStatus)
      .catch((e: Error) => setLoadError(`No se pudo conectar con el backend (${e.message}).`));
    refreshThreads();
  }, [refreshThreads]);

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth" });
  }, [turns]);

  const openThread = async (id: string) => {
    if (busy) return;
    const t = await fetchThread(id);
    setThreadId(id);
    setTurns(fromStored(t.messages));
  };

  const newThread = () => {
    if (busy) return;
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

  const send = async () => {
    const message = input.trim();
    if (!message || busy) return;
    setInput("");
    setBusy(true);
    setTurns((prev) => [
      ...prev,
      { role: "user", text: message },
      { role: "assistant", text: "", tools: [], pending: true },
    ]);
    abort.current = new AbortController();
    try {
      await streamChat(
        message,
        threadId,
        (e) => {
          switch (e.event) {
            case "thread":
              setThreadId(e.data.id);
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
            case "error":
              updateLast((t) => (t.error = e.data.message));
              break;
            case "done":
              updateLast((t) => (t.pending = false));
              break;
          }
        },
        abort.current.signal,
      );
    } catch (err) {
      if ((err as Error).name !== "AbortError")
        updateLast((t) => (t.error = `Error de conexión: ${(err as Error).message}`));
    } finally {
      updateLast((t) => (t.pending = false));
      setBusy(false);
      refreshThreads();
    }
  };

  const stop = () => abort.current?.abort();

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand">{status?.assistant ?? "Asistente"}</div>
        <button className="new" onClick={newThread} disabled={busy}>
          + Nueva conversación
        </button>
        <nav className="threads">
          {threads.map((t) => (
            <button
              key={t.id}
              className={t.id === threadId ? "thread active" : "thread"}
              onClick={() => openThread(t.id)}
              title={t.title}
            >
              {t.title}
            </button>
          ))}
        </nav>
        <StatusPanel status={status} error={loadError} />
      </aside>

      <main className="chat">
        <div className="messages">
          {turns.length === 0 && (
            <div className="empty">
              <p>¿En qué te ayudo?</p>
              <p className="hint">Ejemplo: “¿Cómo va el proyecto X?”</p>
            </div>
          )}
          {turns.map((t, i) =>
            t.role === "user" ? (
              <div key={i} className="msg user">
                {t.text}
              </div>
            ) : (
              <div key={i} className="msg assistant">
                {t.tools.length > 0 && <ToolTraceView tools={t.tools} />}
                {t.text ? (
                  <Markdown remarkPlugins={[remarkGfm]}>{t.text}</Markdown>
                ) : (
                  t.pending && <span className="thinking">Consultando…</span>
                )}
                {t.error && <div className="error">{t.error}</div>}
              </div>
            ),
          )}
          <div ref={bottom} />
        </div>

        <form
          className="composer"
          onSubmit={(e) => {
            e.preventDefault();
            void send();
          }}
        >
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void send();
              }
            }}
            placeholder="Escribe tu pregunta (Enter para enviar, Shift+Enter para nueva línea)"
            rows={2}
            disabled={busy}
          />
          {busy ? (
            <button type="button" onClick={stop}>
              Detener
            </button>
          ) : (
            <button type="submit" disabled={!input.trim()}>
              Enviar
            </button>
          )}
        </form>
      </main>
    </div>
  );
}

function ToolTraceView({ tools }: { tools: ToolTrace[] }) {
  return (
    <details className="trace">
      <summary>
        Fuentes consultadas: {tools.length} {tools.length === 1 ? "herramienta" : "herramientas"}
      </summary>
      <ul>
        {tools.map((t) => (
          <li key={t.id}>
            <span className={!t.done ? "dot run" : t.ok === false ? "dot bad" : "dot ok"} />
            <code>
              {t.connector ? `${t.connector} · ` : ""}
              {t.name}
            </code>
            {t.done && t.chars !== undefined && <span className="muted"> {t.chars} caracteres</span>}
            {t.args && Object.keys(t.args).length > 0 && (
              <pre>{JSON.stringify(t.args, null, 2)}</pre>
            )}
          </li>
        ))}
      </ul>
    </details>
  );
}

function StatusPanel({ status, error }: { status: Status | null; error: string | null }) {
  if (error) return <div className="status error">{error}</div>;
  if (!status) return <div className="status muted">Cargando estado…</div>;
  return (
    <div className="status">
      <div className="status-title">Estado</div>
      <div className="row">
        <span className="dot ok" />
        Modelo: {status.model.name}
      </div>
      {status.connectors.map((c) => (
        <div key={c.name} className="row" title={c.detail}>
          <span className={c.state === "ok" ? "dot ok" : c.state === "error" ? "dot bad" : "dot off"} />
          {c.name}
          <span className="muted"> — {c.state === "disabled" ? "pendiente" : c.detail}</span>
        </div>
      ))}
    </div>
  );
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
        return { ...t, done: true, chars: r?.chars, ok: r?.ok };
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
