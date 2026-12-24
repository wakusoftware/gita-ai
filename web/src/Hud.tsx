// Modo HUD (spec 10.2): pantalla completa con la voz al centro. Diseño original: anillos,
// rejilla y paneles con esquinas marcadas; no reproduce la interfaz de ninguna película.
// Todo lo que se ve aquí está también en el modo chat.
import { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  fetchHud,
  fetchPortfolio,
  type HudData,
  type PortfolioData,
  type Status,
  type ToolTrace,
} from "./api";
import { PortfolioBoards, RiskList } from "./Portfolio";
import { useVoiceCapture, type VoiceState } from "./Dictation";

export type HudTurn = {
  question: string | null;
  answer: string;
  tools: ToolTrace[];
  pending: boolean;
  approval: boolean;
  error?: string;
};

const STATE_TEXT: Record<VoiceState, string> = {
  idle: "En espera · pulsa el orbe o Espacio para hablar",
  listening: "Escuchando… pulsa de nuevo para enviar",
  transcribing: "Transcribiendo en tu Mac…",
  thinking: "Consultando tus fuentes…",
  speaking: "Respondiendo · pulsa para cortar",
};

// Nombre de la fuente para el "escaneo" de cada consulta.
function sourceOf(t: ToolTrace): string {
  const n = `${t.connector ?? ""} ${t.name}`.toLowerCase();
  if (n.includes("agenda") || n.includes("calendar")) return "Agenda";
  if (n.includes("monday")) return "Monday";
  if (n.includes("carbonio") || n.includes("mail") || n.includes("files"))
    return "Carbonio";
  if (n.includes("plaud") || n.includes("reunion") || n.includes("minuta"))
    return "Plaud";
  if (n.includes("buscar_web") || n.includes("leer_pagina")) return "Web";
  if (n.includes("documento")) return "Documentos";
  if (n.includes("memoria") || n.includes("recuerd")) return "Memoria";
  if (n.includes("sandbox") || n.includes("python") || n.includes("ejecutar"))
    return "Análisis";
  return t.name.replace(/_/g, " ");
}

// Las instrucciones internas de una tarea o investigación no se muestran: solo su título.
function questionLabel(text: string): string {
  const task = text.match(
    /^\[(Tarea en segundo plano|Investigación profunda): «([^»]*)»\]/,
  );
  if (task) return `${task[1]}: ${task[2]}`;
  if (text.startsWith("Here is a summary of the conversation"))
    return "Conversación resumida";
  return text;
}

function hour(iso: string): string {
  if (!iso || !iso.includes("T")) return "Todo el día";
  const d = new Date(iso);
  return d.toLocaleTimeString("es-VE", { hour: "numeric", minute: "2-digit" });
}

export default function Hud({
  status,
  turn,
  voice,
  voiceEnabled,
  busy,
  spoken,
  error,
  playbackLevel,
  onStart,
  onUtterance,
  onStopSpeaking,
  onError,
  onExit,
  onOpenChat,
}: {
  status: Status | null;
  turn: HudTurn | null;
  voice: VoiceState;
  voiceEnabled: boolean;
  busy: boolean;
  spoken: string;
  error: string | null;
  playbackLevel: () => number;
  onStart: () => void;
  onUtterance: (text: string) => void;
  onStopSpeaking: () => void;
  onError: (message: string) => void;
  onExit: () => void;
  onOpenChat: () => void;
}) {
  const capture = useVoiceCapture(
    {
      state: voice,
      enabled: voiceEnabled,
      disabled: busy,
      onStart,
      onUtterance,
      onStopSpeaking,
      onError,
    },
    true,
  );
  const [panels, setPanels] = useState<HudData | null>(null);
  const [portfolio, setPortfolio] = useState<PortfolioData | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [now, setNow] = useState(() => new Date());
  const orb = useRef<HTMLButtonElement | null>(null);

  // Paneles: al entrar, cada minuto y después de cada respuesta.
  const answered = turn && !turn.pending ? turn.answer : null;
  useEffect(() => {
    let alive = true;
    const load = () =>
      fetchHud()
        .then((d) => alive && setPanels(d))
        .catch(() => {});
    const loadPortfolio = () =>
      fetchPortfolio()
        .then((d) => alive && setPortfolio(d))
        .catch(() => {});
    void load();
    void loadPortfolio();
    const t = setInterval(() => {
      void load();
      void loadPortfolio(); // el backend guarda 5 minutos: no golpea Monday
    }, 60_000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [answered]);

  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 15_000);
    return () => clearInterval(t);
  }, []);

  // Esc cierra el portafolio ampliado y, si no, sale del HUD (si no está escuchando).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || voice === "listening") return;
      if (expanded) setExpanded(false);
      else onExit();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [voice, onExit, expanded]);

  // «Muéstrame los proyectos» (o el portafolio) amplía los gráficos.
  const question = turn?.question ?? "";
  useEffect(() => {
    if (
      /\b(mu[eé]strame|muestra|abre|ver|ens[eé]ñame)\b[^.?!]*\b(proyectos|portafolio)\b/i.test(
        question,
      )
    )
      setExpanded(true);
  }, [question]);

  // El orbe late con la voz: la tuya al escuchar, la del asistente al hablar.
  const micLevel = useRef(capture.level);
  micLevel.current = capture.level;
  const voiceLevel = useRef(playbackLevel);
  voiceLevel.current = playbackLevel;
  useEffect(() => {
    let frame = 0;
    let smooth = 0;
    const tick = () => {
      const raw =
        voice === "listening"
          ? micLevel.current()
          : voice === "speaking"
            ? voiceLevel.current()
            : 0;
      smooth = smooth * 0.75 + raw * 0.25;
      orb.current?.style.setProperty("--lvl", smooth.toFixed(3));
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [voice]);

  const scanning = turn?.tools ?? [];
  const connected = (status?.connectors ?? []).filter((c) => c.state === "ok");
  const name = status?.assistant ?? "Asistente";

  return (
    <div className="hud" role="dialog" aria-label={`Modo HUD de ${name}`}>
      <div className="hud-grid" aria-hidden="true" />
      <header className="hud-top">
        <div className="hud-brand">
          <span className="hud-dot" /> {name.toUpperCase()} · MODO HUD
        </div>
        <div className="hud-clock">
          {now.toLocaleDateString("es-VE", {
            weekday: "long",
            day: "numeric",
            month: "long",
          })}{" "}
          ·{" "}
          {now.toLocaleTimeString("es-VE", {
            hour: "numeric",
            minute: "2-digit",
          })}
        </div>
        <div className="hud-links">
          <span className="hud-chip">{connected.length} fuentes en línea</span>
          <button onClick={onOpenChat}>Ver en el chat</button>
          <button onClick={onExit} title="Salir (Esc)">
            Salir
          </button>
        </div>
      </header>

      <section className="hud-panel hud-agenda">
        <h3>Agenda de hoy</h3>
        {!panels && <p className="hud-muted">Cargando…</p>}
        {panels && panels.agenda.eventos.length === 0 && (
          <p className="hud-muted">
            {panels.agenda.ok ? "Sin eventos hoy." : panels.agenda.detalle}
          </p>
        )}
        <ul className="hud-list">
          {panels?.agenda.eventos.map((e, i) => {
            const past = e.fin && e.fin.includes("T") && new Date(e.fin) < now;
            return (
              <li key={i} className={past ? "past" : ""}>
                <span className="hud-time">{hour(e.inicio)}</span>
                <span>
                  {e.titulo}
                  {e.lugar && <em> · {e.lugar}</em>}
                </span>
              </li>
            );
          })}
        </ul>
        {panels?.agenda.detalle && panels.agenda.eventos.length > 0 && (
          <p className="hud-muted small">{panels.agenda.detalle}</p>
        )}
      </section>

      <section className="hud-center">
        <button
          ref={orb}
          className={`hud-orb ${voice}`}
          onClick={capture.toggle}
          disabled={
            !voiceEnabled ||
            voice === "transcribing" ||
            voice === "thinking" ||
            (voice === "idle" && busy)
          }
          aria-label={STATE_TEXT[voice]}
          title={STATE_TEXT[voice]}
        >
          <svg viewBox="0 0 200 200" aria-hidden="true">
            <circle className="ring r1" cx="100" cy="100" r="92" />
            <circle className="ring r2" cx="100" cy="100" r="78" />
            <circle className="ring r3" cx="100" cy="100" r="64" />
            <circle className="core" cx="100" cy="100" r="40" />
          </svg>
        </button>
        <div className="hud-state">
          {voiceEnabled
            ? STATE_TEXT[voice]
            : "Voz no disponible: enciende el dictado local (asistente whisper start)"}
        </div>
        {turn?.question && (
          <div className="hud-said" title={turn.question}>
            «{questionLabel(turn.question)}»
          </div>
        )}
        {spoken && voice === "speaking" && (
          <div className="hud-spoken">{spoken}</div>
        )}
        {scanning.length > 0 && (
          <div className="hud-scan">
            {scanning.map((t) => (
              <span
                key={t.id}
                className={`scan ${t.done ? (t.ok === false ? "bad" : "done") : "live"}`}
              >
                {sourceOf(t)}
              </span>
            ))}
          </div>
        )}
        {turn?.approval && (
          <button className="hud-alert" onClick={onOpenChat}>
            Acción pendiente de tu aprobación · abrir en el chat
          </button>
        )}
        {error && <div className="hud-error">{error}</div>}
      </section>

      <section className="hud-panel hud-commit">
        <h3>Compromisos abiertos</h3>
        {!panels && <p className="hud-muted">Cargando…</p>}
        {panels && panels.compromisos.items.length === 0 && (
          <p className="hud-muted">
            {panels.compromisos.ok
              ? "Ninguno en las reuniones de los últimos dos meses."
              : panels.compromisos.detalle}
          </p>
        )}
        <ul className="hud-list">
          {panels?.compromisos.items.map((c, i) => (
            <li key={i}>
              <span>{c.texto}</span>
              <em>
                {c.fecha &&
                  new Date(c.fecha).toLocaleDateString("es-VE", {
                    day: "numeric",
                    month: "short",
                  }) + " · "}
                {c.reunion}
              </em>
            </li>
          ))}
        </ul>
      </section>

      <section className="hud-panel hud-risk">
        <h3>Proyectos en riesgo</h3>
        {!portfolio && <p className="hud-muted">Cargando…</p>}
        {portfolio && !portfolio.ok && (
          <p className="hud-muted">
            {portfolio.detalle || "Sin datos de Monday."}
          </p>
        )}
        {portfolio?.ok && (
          <>
            <RiskList
              items={(portfolio.en_riesgo ?? []).filter(
                (p) => p.nivel === "alto",
              )}
              limit={6}
            />
            <p className="hud-muted small">
              {
                (portfolio.en_riesgo ?? []).filter((p) => p.nivel === "alto")
                  .length
              }{" "}
              en riesgo ·{" "}
              {
                (portfolio.en_riesgo ?? []).filter((p) => p.nivel === "medio")
                  .length
              }{" "}
              con atención
            </p>
          </>
        )}
      </section>

      <section className="hud-panel hud-portfolio">
        <h3>
          Portafolio
          {portfolio?.ok && (
            <button className="hud-mini" onClick={() => setExpanded(true)}>
              Ampliar
            </button>
          )}
        </h3>
        {portfolio?.ok ? (
          <PortfolioBoards boards={portfolio.tableros} theme="hud" compact />
        ) : (
          <p className="hud-muted">
            {portfolio ? portfolio.detalle : "Cargando…"}
          </p>
        )}
      </section>

      {expanded && portfolio?.ok && (
        <div
          className="hud-expand"
          role="dialog"
          aria-label="Portafolio de proyectos"
        >
          <header>
            <h3>Portafolio de proyectos</h3>
            <button
              className="hud-mini"
              onClick={() => setExpanded(false)}
              title="Cerrar (Esc)"
            >
              Cerrar
            </button>
          </header>
          <PortfolioBoards
            boards={portfolio.tableros}
            theme="hud"
            trend={portfolio.tendencia}
          />
          <h3>En riesgo o con atención ({portfolio.en_riesgo?.length ?? 0})</h3>
          <RiskList items={portfolio.en_riesgo ?? []} />
        </div>
      )}

      <section className="hud-panel hud-detail">
        <h3>Detalle</h3>
        {turn?.error && <p className="hud-error">{turn.error}</p>}
        {turn?.answer ? (
          <div className="hud-md">
            <Markdown remarkPlugins={[remarkGfm]}>{turn.answer}</Markdown>
          </div>
        ) : (
          <p className="hud-muted">
            Aquí aparece el detalle de cada respuesta.
          </p>
        )}
      </section>
    </div>
  );
}
