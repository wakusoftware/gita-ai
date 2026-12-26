// Modo HUD (spec 10.2): pantalla completa con la voz al centro. Diseño original: anillos,
// rejilla y paneles con esquinas marcadas; no reproduce la interfaz de ninguna película.
// Todo lo que se ve aquí está también en el modo chat.
import { lazy, Suspense, useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  fetchBriefing,
  fetchHud,
  fetchPortfolio,
  type BriefingData,
  type GeneratedFile,
  type HudData,
  type PortfolioData,
  type Status,
  type ToolTrace,
} from "./api";
import { HudBriefing } from "./HudBriefing";
import { HudStrategy } from "./HudStrategy";
import { PortfolioBoards, RiskList } from "./Portfolio";
import { useVoiceCapture, type VoiceState } from "./Dictation";
// three.js solo se descarga al entrar al HUD.
const Orb3D = lazy(() => import("./Orb3D"));
const HudStage = lazy(() => import("./HudStage"));
const HudChart = lazy(() => import("./HudChart"));

// Panel que se ilumina cuando el asistente consulta cada fuente (la línea de luz del orbe).
const PANEL_OF: Record<string, string> = {
  Agenda: "hud-agenda",
  Plaud: "hud-commit",
  Monday: "hud-risk",
};
const panelFor = (source: string) => PANEL_OF[source] ?? "hud-detail";

type Beam = { panel: string; d: string; x: number; y: number };

// Una fuente sigue "encendida" un momento después de terminar, para que se vea el pulso.
function useLingering(keys: string[], ms: number): string[] {
  const [shown, setShown] = useState<string[]>([]);
  const joined = keys.join("|");
  useEffect(() => {
    const now = joined ? joined.split("|") : [];
    setShown((prev) => [...new Set([...prev, ...now])]);
    const t = setTimeout(() => setShown(now), ms);
    return () => clearTimeout(t);
  }, [joined, ms]);
  return shown;
}

export type HudTurn = {
  question: string | null;
  answer: string;
  tools: ToolTrace[];
  pending: boolean;
  approval: boolean;
  error?: string;
};

const ORB_2D = (
  <svg viewBox="0 0 200 200" aria-hidden="true">
    <circle className="ring r1" cx="100" cy="100" r="92" />
    <circle className="ring r2" cx="100" cy="100" r="78" />
    <circle className="ring r3" cx="100" cy="100" r="64" />
    <circle className="core" cx="100" cy="100" r="40" />
  </svg>
);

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
  onListenBriefing,
  onAsk,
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
  onListenBriefing: () => void;
  onAsk: (text: string) => void;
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
  const [brief, setBrief] = useState<BriefingData | null>(null);
  const [showBrief, setShowBrief] = useState(false);
  const [showStrategy, setShowStrategy] = useState(false);
  // Gráficos de la última respuesta que trajo alguno: se conservan al seguir conversando.
  const [charts, setCharts] = useState<GeneratedFile[]>([]);
  const [chartOpen, setChartOpen] = useState(false);
  const [chartMounted, setChartMounted] = useState(false); // sigue montada al cerrarse
  const today = new Date().toLocaleDateString("en-CA"); // AAAA-MM-DD local

  // Pantalla de entrada (H8 entrega 3): el briefing de hoy, una vez por día al entrar.
  useEffect(() => {
    fetchBriefing()
      .then((r) => {
        setBrief(r.briefing);
        const day = new Date().toLocaleDateString("en-CA");
        let seen: string | null = null;
        try {
          seen = localStorage.getItem("hud-briefing-visto");
        } catch {
          seen = null;
        }
        if (r.briefing?.fecha === day && seen !== day) {
          setShowBrief(true);
          try {
            localStorage.setItem("hud-briefing-visto", day);
          } catch {
            /* sin almacenamiento */
          }
        }
      })
      .catch(() => {});
  }, []);
  const [now, setNow] = useState(() => new Date());
  const orb = useRef<HTMLButtonElement | null>(null);
  const root = useRef<HTMLDivElement | null>(null);

  // Paralaje: el mouse mueve un poco el escenario y los paneles según su profundidad.
  const pointer = useRef({ x: 0, y: 0 });
  useEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const target = { x: 0, y: 0 };
    const onMove = (e: MouseEvent) => {
      target.x = (e.clientX / window.innerWidth) * 2 - 1;
      target.y = (e.clientY / window.innerHeight) * 2 - 1;
    };
    let frame = 0;
    const tick = () => {
      const p = pointer.current;
      p.x += (target.x - p.x) * 0.06;
      p.y += (target.y - p.y) * 0.06;
      root.current?.style.setProperty("--mx", p.x.toFixed(4));
      root.current?.style.setProperty("--my", p.y.toFixed(4));
      frame = requestAnimationFrame(tick);
    };
    window.addEventListener("mousemove", onMove);
    frame = requestAnimationFrame(tick);
    return () => {
      window.removeEventListener("mousemove", onMove);
      cancelAnimationFrame(frame);
    };
  }, []);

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
      if (chartOpen && !showBrief && !showStrategy && !expanded) setChartOpen(false);
      else if (showBrief) {
        if (voice === "speaking") onStopSpeaking();
        setShowBrief(false);
      } else if (showStrategy) setShowStrategy(false);
      else if (expanded) setExpanded(false);
      else onExit();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [voice, onExit, expanded, showBrief, showStrategy, chartOpen, onStopSpeaking]);

  // «Muéstrame los proyectos» (o el portafolio) amplía los gráficos.
  const question = turn?.question ?? "";
  useEffect(() => {
    if (
      /\b(mu[eé]strame|muestra|abre|ver|ens[eé]ñame)\b[^.?!]*\b(proyectos|portafolio)\b/i.test(
        question,
      )
    )
      setExpanded(true);
    // «Muéstrame la estrategia» o «¿qué debería agendar?» abren la vista Estrategia.
    if (
      /\b(mu[eé]strame|muestra|abre|ver)\b[^.?!]*\bestrategia\b/i.test(question) ||
      /\bqu[eé] (deber[ií]a|me sugieres|conviene) agendar\b/i.test(question)
    )
      setShowStrategy(true);
    // «Cierra el gráfico» y «muéstrame el gráfico otra vez», sobre la ventana flotante.
    if (/\b(cierra|quita|oculta)\b[^.?!]*\b(gr[aá]fic[oa]s?|ventana)\b/i.test(question))
      setChartOpen(false);
    else if (/\bgr[aá]fic[oa]s?\b[^.?!]*\b(otra vez|de nuevo|nuevamente)(?=\W|$)/i.test(question))
      showCharts();
  }, [question]);

  const showCharts = () => {
    setShowBrief(false);
    setShowStrategy(false);
    setExpanded(false);
    setChartMounted(true);
    setChartOpen(true);
  };
  // Un gráfico nuevo en la respuesta abre la ventana flotante en cuanto está listo.
  const fresh = (turn?.tools ?? [])
    .flatMap((t) => t.files ?? [])
    .filter((f) => f.tipo === "grafico" && f.inline);
  const freshIds = fresh.map((f) => f.id).join("|");
  useEffect(() => {
    if (!freshIds) return;
    setCharts(fresh);
    showCharts();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [freshIds]);

  // El orbe late con la voz: la tuya al escuchar, la del asistente al hablar.
  const micLevel = useRef(capture.level);
  micLevel.current = capture.level;
  const voiceLevel = useRef(playbackLevel);
  voiceLevel.current = playbackLevel;
  const orbLevel = useRef(0); // nivel suavizado, también para el orbe 3D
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
      orbLevel.current = smooth;
      orb.current?.style.setProperty("--lvl", smooth.toFixed(3));
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [voice]);

  const scanning = turn?.tools ?? [];
  const lit = useLingering(
    [...new Set(scanning.filter((t) => !t.done).map((t) => panelFor(sourceOf(t))))],
    1400,
  );

  // Líneas de luz del orbe al borde más cercano de cada panel encendido.
  const [beams, setBeams] = useState<Beam[]>([]);
  useEffect(() => {
    const measure = () => {
      const host = root.current?.getBoundingClientRect();
      const o = orb.current?.getBoundingClientRect();
      if (!host || !o || lit.length === 0) return setBeams([]);
      const cx = o.left + o.width / 2 - host.left;
      const cy = o.top + o.height / 2 - host.top;
      const r = o.width * 0.42;
      const out: Beam[] = [];
      for (const panel of lit) {
        const el = root.current?.querySelector(`.${panel}`);
        if (!el) continue;
        const b = el.getBoundingClientRect();
        const px = Math.min(Math.max(cx + host.left, b.left), b.right) - host.left;
        const py = Math.min(Math.max(cy + host.top, b.top), b.bottom) - host.top;
        const ang = Math.atan2(py - cy, px - cx);
        const sx = cx + Math.cos(ang) * r;
        const sy = cy + Math.sin(ang) * r;
        const mx = (sx + px) / 2;
        const my = (sy + py) / 2 - Math.abs(px - sx) * 0.12; // curva apenas
        out.push({ panel, d: `M${sx},${sy} Q${mx},${my} ${px},${py}`, x: px, y: py });
      }
      setBeams(out);
    };
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [lit]);
  const litClass = (panel: string) => (lit.includes(panel) ? " lit" : "");
  const connected = (status?.connectors ?? []).filter((c) => c.state === "ok");
  const name = status?.assistant ?? "Asistente";

  return (
    <div ref={root} className={chartOpen ? "hud with-chart" : "hud"} role="dialog" aria-label={`Modo HUD de ${name}`}>
      <Suspense fallback={<div className="hud-grid" aria-hidden="true" />}>
        <HudStage
          pointer={pointer}
          fallback={<div className="hud-grid" aria-hidden="true" />}
        />
      </Suspense>
      {beams.length > 0 && (
        <svg className="hud-beams" aria-hidden="true">
          {beams.map((b) => (
            <g key={b.panel}>
              <path className="beam-glow" d={b.d} />
              <path className="beam" d={b.d} />
              <circle className="beam-end" cx={b.x} cy={b.y} r="3" />
            </g>
          ))}
        </svg>
      )}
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
          {brief && (
            <button onClick={() => setShowBrief((v) => !v)} title="Briefing del día">
              Briefing
            </button>
          )}
          {charts.length > 0 && (
            <button
              onClick={() => (chartOpen ? setChartOpen(false) : showCharts())}
              title="Abrir o cerrar el último gráfico"
            >
              Gráfico
            </button>
          )}
          <button onClick={() => setShowStrategy((v) => !v)} title="Qué conviene hacer">
            Estrategia
          </button>
          <button onClick={onOpenChat}>Ver en el chat</button>
          <button onClick={onExit} title="Salir (Esc)">
            Salir
          </button>
        </div>
      </header>

      <section className={"hud-panel hud-agenda" + litClass("hud-agenda")}>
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
          <Suspense fallback={ORB_2D}>
            <Orb3D state={voice} level={() => orbLevel.current} fallback={ORB_2D} />
          </Suspense>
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

      <section className={"hud-panel hud-commit" + litClass("hud-commit")}>
        <h3>
          {panels?.compromisos.cruzado ? "Sin seguimiento" : "Compromisos abiertos"}
          {panels?.compromisos.totales && (
            <span className="hud-count">
              {panels.compromisos.totales.sin_tarea} sin tarea ·{" "}
              {panels.compromisos.totales.dudoso} dudosos
            </span>
          )}
        </h3>
        {!panels && <p className="hud-muted">Cargando…</p>}
        {panels && panels.compromisos.items.length === 0 && (
          <p className="hud-muted">
            {!panels.compromisos.ok
              ? panels.compromisos.detalle
              : panels.compromisos.cruzado
                ? "Todos los compromisos de las reuniones tienen tarea."
                : "Ninguno en las reuniones de los últimos dos meses."}
          </p>
        )}
        <ul className="hud-list">
          {panels?.compromisos.items.map((c, i) => (
            <li
              key={i}
              className={
                c.clase === "dudoso" ? "doubt" : c.vencido ? "warn" : ""
              }
            >
              <span>{c.texto}</span>
              <em>
                {c.clase === "dudoso" && c.tarea
                  ? `Dudoso · parecida a ${c.tarea} · `
                  : ""}
                {c.fecha &&
                  new Date(
                    c.fecha.length === 10 ? `${c.fecha}T12:00:00` : c.fecha,
                  ).toLocaleDateString("es-VE", {
                    day: "numeric",
                    month: "short",
                  }) + " · "}
                {c.reunion}
                {c.vencido ? " · vencido" : ""}
              </em>
            </li>
          ))}
        </ul>
      </section>

      <section className={"hud-panel hud-risk" + litClass("hud-risk")}>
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

      <section className={"hud-panel hud-portfolio" + litClass("hud-portfolio")}>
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

      {chartMounted && charts.length > 0 && (
        <Suspense fallback={null}>
          <HudChart
            files={charts}
            open={chartOpen}
            interactive={chartOpen && !showBrief && !showStrategy && !expanded}
            pointer={pointer}
            origin={() => orb.current?.getBoundingClientRect() ?? null}
            onClose={() => setChartOpen(false)}
            onClosed={() => setChartMounted(false)}
          />
        </Suspense>
      )}

      {showBrief && brief && !expanded && (
        <HudBriefing
          data={brief}
          isToday={brief.fecha === today}
          speaking={voice === "speaking"}
          canSpeak={voiceEnabled}
          onListen={onListenBriefing}
          onStop={onStopSpeaking}
          onClose={() => {
            if (voice === "speaking") onStopSpeaking();
            setShowBrief(false);
          }}
        />
      )}

      {showStrategy && !showBrief && (
        <HudStrategy
          onAsk={(text) => {
            setShowStrategy(false);
            onAsk(text);
          }}
          onClose={() => setShowStrategy(false)}
        />
      )}

      {expanded && portfolio?.ok && !showStrategy && (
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

      <section className={"hud-panel hud-detail" + litClass("hud-detail")}>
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
