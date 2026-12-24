// Portafolio de Proyectos GITA y GSI (spec 9.1 y 10.2): gráficos en SVG propio, sin librerías.
// Se usan en el HUD (tema "hud") y en la vista Briefing del chat (tema "chat"). Cada tablero
// trae columnas distintas: un gráfico sin datos no se dibuja. Nada pasa por el modelo.
import { useState, type MouseEvent, type ReactNode } from "react";
import type { BoardStats, ProjectRisk, TrendPoint } from "./api";

type Theme = "hud" | "chat";

// Fases: color fijo por fase (orden de config/briefing.yaml), de la más temprana (oscura) a
// la más avanzada (clara). Completado y Cancelado aparte.
const PHASES = [
  "En conceptualización",
  "Por iniciar",
  "Planeación",
  "En procura",
  "En ejecución",
  "Revisión",
  "En cierre",
];
const RAMP: Record<Theme, string[]> = {
  hud: [
    "#1d4e63",
    "#22637d",
    "#287a98",
    "#2f91b3",
    "#3aa9cd",
    "#4fc0e3",
    "#7fd8f2",
  ],
  chat: [
    "#2b4a66",
    "#30597c",
    "#376993",
    "#3f79a9",
    "#4a8abf",
    "#5b9bd0",
    "#76b0de",
  ],
};
const DONE: Record<Theme, string> = { hud: "#c0eefb", chat: "#a5cdea" };
const OFF: Record<Theme, string> = { hud: "#3d4a55", chat: "#55544f" };

// Riesgo: estado (rojo, ámbar, azul) siempre con su etiqueta y su número.
const RISK: Record<Theme, Record<string, string>> = {
  hud: {
    Alto: "#ff6b6b",
    Medio: "#ffb547",
    Bajo: "#5fd4ff",
    "Sin dato": "#3d4a55",
  },
  chat: {
    Alto: "#e5675e",
    Medio: "#d6a243",
    Bajo: "#4a9fd0",
    "Sin dato": "#55544f",
  },
};

function phaseColor(fase: string, theme: Theme): string {
  const i = PHASES.findIndex((p) => p.toLowerCase() === fase.toLowerCase());
  if (i >= 0) return RAMP[theme][i];
  if (/^complet/i.test(fase)) return DONE[theme];
  return OFF[theme];
}

function levelColor(nivel: string | null, theme: Theme): string {
  if (nivel === "alto") return RISK[theme].Alto;
  if (nivel === "medio") return RISK[theme].Medio;
  return theme === "hud" ? "#5fd4ff" : "#8fb8d8";
}

// Tooltip compartido por los gráficos de una tarjeta.
type Tip = { x: number; y: number; text: ReactNode } | null;
function useTip() {
  const [tip, setTip] = useState<Tip>(null);
  const bind = (text: ReactNode) => ({
    onMouseMove: (e: MouseEvent) => {
      const box = (e.currentTarget as Element)
        .closest(".pf-card")
        ?.getBoundingClientRect();
      if (box)
        setTip({ x: e.clientX - box.left, y: e.clientY - box.top, text });
    },
    onMouseLeave: () => setTip(null),
  });
  const node = tip && (
    <div className="pf-tip" style={{ left: tip.x + 12, top: tip.y + 12 }}>
      {tip.text}
    </div>
  );
  return { bind, node };
}

const pct = (n: number | null | undefined) =>
  n === null || n === undefined ? "—" : `${Math.round(n)} %`;

export function PortfolioBoards({
  boards,
  theme,
  compact = false,
  trend = [],
}: {
  boards: BoardStats[];
  theme: Theme;
  compact?: boolean;
  trend?: TrendPoint[];
}) {
  return (
    <div className={`pf pf-${theme} ${compact ? "pf-compact" : ""}`}>
      {boards.map((b) => (
        <BoardCard
          key={b.key}
          board={b}
          theme={theme}
          compact={compact}
          trend={trend.filter((t) => t.key === b.key)}
        />
      ))}
    </div>
  );
}

function BoardCard({
  board,
  theme,
  compact,
  trend,
}: {
  board: BoardStats;
  theme: Theme;
  compact: boolean;
  trend: TrendPoint[];
}) {
  const { bind, node } = useTip();
  const rows = board.avance ?? [];
  return (
    <section className="pf-card">
      <header className="pf-head">
        <a href={board.enlace} target="_blank" rel="noreferrer">
          {board.nombre}
        </a>
        <span className="pf-dim">{board.activos} activos</span>
      </header>
      <div className="pf-kpis">
        <Kpi value={board.en_riesgo} label="en riesgo" tone="hi" />
        <Kpi value={board.atencion} label="atención" tone="mid" />
        <Kpi value={board.vencidos} label="cronograma vencido" />
        {board.avance_promedio !== null ? (
          <Kpi
            value={pct(board.avance_promedio)}
            label={`avance (esperado ${pct(board.esperado_promedio)})`}
          />
        ) : (
          <Kpi value={board.completados} label="completados" />
        )}
      </div>

      <div className="pf-row">
        {board.por_riesgo && (
          <RiskRing data={board.por_riesgo} theme={theme} bind={bind} />
        )}
        <PhaseBar
          data={board.por_fase}
          theme={theme}
          bind={bind}
          compact={compact}
        />
      </div>

      {rows.length > 0 && (
        <ProgressList
          rows={compact ? rows.slice(0, 3) : rows}
          total={rows.length}
          theme={theme}
          bind={bind}
        />
      )}
      {!compact && board.por_grupo.length > 0 && (
        <GroupBars data={board.por_grupo} theme={theme} bind={bind} />
      )}
      {!compact && <Trend points={trend} theme={theme} />}
      {node}
    </section>
  );
}

function Kpi({
  value,
  label,
  tone,
}: {
  value: number | string;
  label: string;
  tone?: "hi" | "mid";
}) {
  return (
    <div className={`pf-kpi ${tone ?? ""}`}>
      <strong>{value}</strong>
      <span>{label}</span>
    </div>
  );
}

type Bind = (text: ReactNode) => object;

// Anillo de riesgo de los proyectos activos, con 2 px de separación entre segmentos.
function RiskRing({
  data,
  theme,
  bind,
}: {
  data: { nivel: string; n: number }[];
  theme: Theme;
  bind: Bind;
}) {
  const total = data.reduce((s, d) => s + d.n, 0) || 1;
  const r = 34;
  const c = 2 * Math.PI * r;
  let offset = 0;
  const high = data.find((d) => d.nivel === "Alto")?.n ?? 0;
  return (
    <figure className="pf-ring" aria-label="Riesgo de los proyectos activos">
      <svg viewBox="0 0 90 90" role="img">
        <circle cx="45" cy="45" r={r} className="pf-track" />
        {data
          .filter((d) => d.n > 0)
          .map((d) => {
            const len = (d.n / total) * c;
            const seg = (
              <circle
                key={d.nivel}
                cx="45"
                cy="45"
                r={r}
                fill="none"
                stroke={RISK[theme][d.nivel] ?? OFF[theme]}
                strokeWidth="9"
                strokeDasharray={`${Math.max(len - 2, 0.5)} ${c}`}
                strokeDashoffset={-offset}
                transform="rotate(-90 45 45)"
                {...bind(
                  <>
                    <b>Riesgo {d.nivel}</b>: {d.n} de {total} activos
                  </>,
                )}
              />
            );
            offset += len;
            return seg;
          })}
        <text x="45" y="44" className="pf-ring-num">
          {high}
        </text>
        <text x="45" y="57" className="pf-ring-label">
          riesgo alto
        </text>
      </svg>
      <figcaption className="pf-legend">
        {data.map((d) => (
          <span key={d.nivel}>
            <i style={{ background: RISK[theme][d.nivel] ?? OFF[theme] }} />
            {d.nivel} <b>{d.n}</b>
          </span>
        ))}
      </figcaption>
    </figure>
  );
}

// Barra apilada de fases (todos los proyectos del tablero).
function PhaseBar({
  data,
  theme,
  bind,
  compact,
}: {
  data: { fase: string; n: number }[];
  theme: Theme;
  bind: Bind;
  compact: boolean;
}) {
  const total = data.reduce((s, d) => s + d.n, 0) || 1;
  let x = 0;
  return (
    <figure className="pf-phases" aria-label="Proyectos por fase">
      <figcaption className="pf-sub">Por fase</figcaption>
      <svg viewBox="0 0 300 16" preserveAspectRatio="none" role="img">
        {data.map((d) => {
          const w = (d.n / total) * 300;
          const rect = (
            <rect
              key={d.fase}
              x={x}
              y="0"
              width={Math.max(w - 2, 1)}
              height="16"
              rx="3"
              fill={phaseColor(d.fase, theme)}
              {...bind(
                <>
                  <b>{d.fase}</b>: {d.n} {d.n === 1 ? "proyecto" : "proyectos"}
                </>,
              )}
            />
          );
          x += w;
          return rect;
        })}
      </svg>
      <div className="pf-legend">
        {(compact ? data.filter((d) => d.n > 0).slice(0, 5) : data).map((d) => (
          <span key={d.fase}>
            <i style={{ background: phaseColor(d.fase, theme) }} />
            {d.fase} <b>{d.n}</b>
          </span>
        ))}
      </div>
    </figure>
  );
}

// Avance real (barra) frente al esperado (marca), del más atrasado al menos.
function ProgressList({
  rows,
  total,
  theme,
  bind,
}: {
  rows: NonNullable<BoardStats["avance"]>;
  total: number;
  theme: Theme;
  bind: Bind;
}) {
  return (
    <figure className="pf-progress" aria-label="Avance real frente al esperado">
      <figcaption className="pf-sub">
        Avance real (barra) frente al esperado (marca)
        <span className="pf-caption-key">
          <span>
            <i className="pf-key" style={{ background: RISK[theme].Alto }} /> en
            riesgo
          </span>
          <span>
            <i className="pf-key" style={{ background: RISK[theme].Medio }} />{" "}
            atención
          </span>
        </span>
        {rows.length < total && (
          <span className="pf-dim">
            {" "}
            ({rows.length} de {total})
          </span>
        )}
      </figcaption>
      <ul>
        {rows.map((r) => (
          <li
            key={r.id}
            {...bind(
              <>
                <b>{r.nombre}</b>
                <br />
                Real {pct(r.real)} · esperado {pct(r.esperado)}
                {r.desvio !== null &&
                  r.desvio > 0 &&
                  ` · ${Math.round(r.desvio)} puntos atrás`}
                <br />
                {r.fase}
              </>,
            )}
          >
            <a
              href={r.enlace}
              target="_blank"
              rel="noreferrer"
              className="pf-name"
            >
              {r.nombre}
            </a>
            <svg
              viewBox="0 0 100 10"
              preserveAspectRatio="none"
              className="pf-bullet"
            >
              <rect
                x="0"
                y="2"
                width="100"
                height="6"
                rx="3"
                className="pf-track-bar"
              />
              {r.real !== null && (
                <rect
                  x="0"
                  y="2"
                  width={Math.min(Math.max(r.real, 0), 100)}
                  height="6"
                  rx="3"
                  fill={levelColor(r.nivel, theme)}
                />
              )}
              {r.esperado !== null && (
                <rect
                  x={Math.min(Math.max(r.esperado, 0), 100) - 0.6}
                  y="0"
                  width="1.2"
                  height="10"
                  className="pf-tick"
                />
              )}
            </svg>
            <span className="pf-val">
              {pct(r.real)}
              <span className="pf-dim"> / {pct(r.esperado)}</span>
            </span>
          </li>
        ))}
      </ul>
    </figure>
  );
}

// Proyectos activos por grupo (programa o subgerencia), con la parte en riesgo alto.
function GroupBars({
  data,
  theme,
  bind,
}: {
  data: BoardStats["por_grupo"];
  theme: Theme;
  bind: Bind;
}) {
  const max = Math.max(...data.map((d) => d.n), 1);
  return (
    <figure className="pf-groups" aria-label="Proyectos activos por grupo">
      <figcaption className="pf-sub">
        Activos por grupo ·{" "}
        <i className="pf-key" style={{ background: RISK[theme].Alto }} /> en
        riesgo alto
      </figcaption>
      <ul>
        {data.map((g) => (
          <li
            key={g.grupo}
            {...bind(
              <>
                <b>{g.grupo}</b>: {g.n} activos, {g.en_riesgo} en riesgo alto
                {g.avance_promedio !== null &&
                  ` · avance promedio ${pct(g.avance_promedio)}`}
              </>,
            )}
          >
            <span className="pf-name">{g.grupo}</span>
            <svg
              viewBox="0 0 100 10"
              preserveAspectRatio="none"
              className="pf-bullet"
            >
              <rect
                x="0"
                y="2"
                width={(g.n / max) * 100}
                height="6"
                rx="3"
                className="pf-group-bar"
              />
              {g.en_riesgo > 0 && (
                <rect
                  x="0"
                  y="2"
                  width={Math.max((g.en_riesgo / max) * 100 - 1, 0.8)}
                  height="6"
                  rx="3"
                  fill={RISK[theme].Alto}
                />
              )}
            </svg>
            <span className="pf-val">
              {g.n}
              {g.en_riesgo > 0 && (
                <span className="pf-dim"> · {g.en_riesgo}</span>
              )}
            </span>
          </li>
        ))}
      </ul>
    </figure>
  );
}

// Tendencia: se arma con la foto de cada briefing diario.
function Trend({ points, theme }: { points: TrendPoint[]; theme: Theme }) {
  if (points.length < 2) {
    return (
      <p className="pf-dim pf-note">
        Tendencia: se arma con cada briefing diario (hay {points.length}{" "}
        {points.length === 1 ? "día" : "días"}).
      </p>
    );
  }
  const series = [
    {
      label: "En riesgo alto",
      color: RISK[theme].Alto,
      values: points.map((p) => p.en_riesgo),
      fmt: (n: number) => `${n}`,
    },
    {
      label: "Avance promedio",
      color: levelColor(null, theme),
      values: points.map((p) => p.avance_promedio),
      fmt: (n: number) => pct(n),
    },
  ].filter((s) => s.values.some((v) => v !== null));
  return (
    <div className="pf-trend">
      {series.map((s) => (
        <Spark key={s.label} {...s} dates={points.map((p) => p.fecha)} />
      ))}
    </div>
  );
}

function Spark({
  label,
  color,
  values,
  fmt,
  dates,
}: {
  label: string;
  color: string;
  values: (number | null)[];
  fmt: (n: number) => string;
  dates: string[];
}) {
  const nums = values.filter((v): v is number => v !== null);
  const lo = Math.min(...nums);
  const hi = Math.max(...nums);
  const span = hi - lo || 1;
  const pts = values
    .map((v, i) =>
      v === null
        ? null
        : `${(i / Math.max(values.length - 1, 1)) * 100},${22 - ((v - lo) / span) * 18}`,
    )
    .filter(Boolean)
    .join(" ");
  const last = nums[nums.length - 1];
  return (
    <figure
      className="pf-spark"
      title={`${label}: ${dates[0]} → ${dates[dates.length - 1]}`}
    >
      <figcaption className="pf-sub">{label}</figcaption>
      <svg viewBox="0 0 100 24" preserveAspectRatio="none">
        <polyline
          points={pts}
          fill="none"
          stroke={color}
          strokeWidth="2"
          vectorEffect="non-scaling-stroke"
        />
      </svg>
      <span className="pf-val">{fmt(last)}</span>
    </figure>
  );
}

// Lista de proyectos en riesgo (briefing y HUD).
export function RiskList({
  items,
  limit,
}: {
  items: ProjectRisk[];
  limit?: number;
}) {
  const shown = limit ? items.slice(0, limit) : items;
  return (
    <ul className="risk-list">
      {shown.map((p) => (
        <li key={p.enlace} className={`risk-${p.nivel}`}>
          <span className="risk-tag">
            {p.nivel === "alto" ? "Riesgo" : "Atención"}
          </span>
          <a href={p.enlace} target="_blank" rel="noreferrer">
            {p.nombre}
          </a>
          <em>
            {p.tablero} · {p.motivos.join(" · ")}
          </em>
        </li>
      ))}
    </ul>
  );
}
