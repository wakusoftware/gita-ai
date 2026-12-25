// Vista «Estrategia» del HUD (H10). Cuatro capas calculadas sin el modelo: agenda sugerida,
// radar de desvío, alineación con el plan estratégico y balance de tiempo y personas.
// «Agendar» abre una conversación con el pedido: el asistente propone el evento en la agenda
// de la asistente y pasa por la tarjeta de aprobación. Nada se agenda solo.
import { useEffect, useState } from "react";
import {
  dismissSuggestion,
  fetchStrategy,
  fetchWeekly,
  fixAlignment,
  type Initiative,
  type StrategyData,
  type Suggestion,
  type WeeklyData,
} from "./api";
import { WeeklyReview } from "./Weekly";

type Layer = "agenda" | "radar" | "alineacion" | "tiempo" | "semana";
const LAYERS: { id: Layer; label: string }[] = [
  { id: "agenda", label: "Agenda sugerida" },
  { id: "radar", label: "Radar" },
  { id: "alineacion", label: "Alineación" },
  { id: "tiempo", label: "Tiempo y personas" },
  { id: "semana", label: "Semana" },
];

const slot = (s: Suggestion["hueco"]) => {
  if (!s) return "Sin hueco propuesto";
  const a = new Date(s.inicio);
  const b = new Date(s.fin);
  const day = a.toLocaleDateString("es-VE", { weekday: "long", day: "numeric", month: "short" });
  const t = (d: Date) => d.toLocaleTimeString("es-VE", { hour: "numeric", minute: "2-digit" });
  return `${day} · ${t(a)}–${t(b)}`;
};
const pct = (x: number | null | undefined) => (x == null ? "—" : `${Math.round(x * 100)} %`);

export function HudStrategy({
  onAsk,
  onClose,
}: {
  onAsk: (text: string) => void;
  onClose: () => void;
}) {
  const [data, setData] = useState<StrategyData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [layer, setLayer] = useState<Layer>("agenda");
  const [loading, setLoading] = useState(false);
  const [week, setWeek] = useState<WeeklyData | null>(null);
  useEffect(() => {
    if (layer === "semana" && !week)
      fetchWeekly()
        .then(setWeek)
        .catch((e) => setWeek({ ok: false, detalle: String(e?.message ?? e) }));
  }, [layer, week]);

  const load = (fresh = false) => {
    setLoading(true);
    fetchStrategy(fresh)
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch((e) => setError(String(e?.message ?? e)))
      .finally(() => setLoading(false));
  };
  useEffect(() => load(), []);

  const dismiss = async (id: string) => {
    await dismissSuggestion(id);
    setData((d) => d && { ...d, agenda: d.agenda.filter((s) => s.id !== id) });
  };

  return (
    <div className="hud-expand hud-brief hud-strat" role="dialog" aria-label="Estrategia">
      <header>
        <h3>Estrategia</h3>
        <div className="hud-brief-actions">
          <button className="hud-mini" onClick={() => load(true)} disabled={loading}>
            {loading ? "Calculando…" : "Actualizar"}
          </button>
          <button className="hud-mini" onClick={onClose} title="Cerrar (Esc)">
            Cerrar
          </button>
        </div>
      </header>

      <nav className="hud-tabs" role="tablist">
        {LAYERS.map((l) => (
          <button
            key={l.id}
            role="tab"
            aria-selected={layer === l.id}
            className={layer === l.id ? "on" : ""}
            onClick={() => setLayer(l.id)}
          >
            {l.label}
            {data && <Count layer={l.id} data={data} />}
          </button>
        ))}
      </nav>

      {error && <p className="hud-error">{error}</p>}
      {!data && !error && <p className="hud-muted">Cruzando agenda, Monday, minutas y el plan…</p>}
      {data?.detalle && <p className="hud-muted small">{data.detalle}</p>}

      {data && layer === "agenda" && <AgendaLayer data={data} onAsk={onAsk} onDismiss={dismiss} />}
      {data && layer === "radar" && <RadarLayer data={data} />}
      {data && layer === "alineacion" && <AlignLayer data={data} onFixed={() => load(true)} />}
      {data && layer === "tiempo" && <TimeLayer data={data} />}
      {layer === "semana" &&
        (week ? (
          <WeeklyReview data={week} onAsk={onAsk} theme="hud" />
        ) : (
          <p className="hud-muted">Armando la revisión de la semana…</p>
        ))}
    </div>
  );
}

function Count({ layer, data }: { layer: Layer; data: StrategyData }) {
  const n =
    layer === "agenda"
      ? data.agenda.length
      : layer === "radar"
        ? data.radar.length
        : layer === "semana"
          ? null
          : layer === "alineacion"
          ? (data.alineacion.totales?.vigentes_sin_proyecto ?? null)
          : data.tiempo.criticos_sin_tiempo.length;
  return n ? <span className="hud-count"> · {n}</span> : null;
}

function AgendaLayer({
  data,
  onAsk,
  onDismiss,
}: {
  data: StrategyData;
  onAsk: (text: string) => void;
  onDismiss: (id: string) => void;
}) {
  if (!data.agenda.length)
    return <p className="hud-muted">Nada que proponer por ahora. Tu agenda cubre lo crítico.</p>;
  return (
    <>
      <p className="hud-muted small">
        {data.agenda.length} de {data.agenda_total} sugerencias, las de más peso primero.
        «Agendar» lo crea en la agenda de la asistente, siempre con tu aprobación.
        {data.descartadas ? ` ${data.descartadas} descartadas.` : ""}
      </p>
      <div className="strat-cards">
        {data.agenda.map((s) => (
          <article key={s.id} className={`strat-card k-${s.tipo}`}>
            <span className="strat-kind">{s.etiqueta}</span>
            <h4>{s.titulo}</h4>
            <p>{s.motivo}</p>
            {s.detalles.length > 0 && (
              <ul className="strat-details">
                {s.detalles.slice(0, 4).map((d, i) => (
                  <li key={i}>{d}</li>
                ))}
              </ul>
            )}
            <p className="strat-meta">
              <strong>{slot(s.hueco)}</strong>
              {s.duracion ? ` · ${s.duracion} min` : ""}
            </p>
            {s.asistentes.length > 0 && (
              <p className="strat-meta">
                Con:{" "}
                {s.asistentes.map((a) => a.nombre + (a.correo ? "" : " (sin correo)")).join(", ")}
              </p>
            )}
            {s.evidencia.length > 0 && (
              <p className="strat-ev">
                {s.evidencia.slice(0, 3).map((e, i) =>
                  e.enlace ? (
                    <a key={i} href={e.enlace} target="_blank" rel="noreferrer noopener">
                      {e.texto}
                    </a>
                  ) : (
                    <span key={i}>{e.texto}</span>
                  ),
                )}
              </p>
            )}
            <div className="strat-actions">
              {s.hueco && (
                <button className="hud-mini" onClick={() => onAsk(s.pedido)}>
                  Agendar
                </button>
              )}
              {!s.hueco && (
                <button className="hud-mini" onClick={() => onAsk(s.pedido)}>
                  Revisar en el chat
                </button>
              )}
              <button className="hud-mini" onClick={() => onDismiss(s.id)} title="No volver a sugerirla">
                Descartar
              </button>
            </div>
          </article>
        ))}
      </div>
    </>
  );
}

function RadarLayer({ data }: { data: StrategyData }) {
  if (!data.radar.length) return <p className="hud-muted">Ningún proyecto se está desviando.</p>;
  return (
    <>
      <p className="hud-muted small">
        Estancados (sin cambios en Monday) y retrasos proyectados al ritmo medido entre fotos del
        briefing ({data.historial_fotos} fotos guardadas; con más historial, mejor proyección).
      </p>
      <ul className="hud-list strat-radar">
        {data.radar.map((r) => (
          <li key={r.id} className={r.nivel === "alto" ? "warn" : ""}>
            <span>
              {r.enlace ? (
                <a href={r.enlace} target="_blank" rel="noreferrer noopener">
                  {r.nombre}
                </a>
              ) : (
                r.nombre
              )}
            </span>
            <em>
              {r.tablero}
              {r.responsable ? ` · ${r.responsable}` : ""}
            </em>
            {r.senales.map((x, i) => (
              <em key={i} className={`sig s-${x.tipo}`}>
                {x.texto}
              </em>
            ))}
          </li>
        ))}
      </ul>
    </>
  );
}

const STATE_LABEL: Record<Initiative["estado"], string> = {
  cubierta: "Con proyecto",
  posible: "Posible",
  sin_proyecto: "Sin proyecto",
};

function AlignLayer({ data, onFixed }: { data: StrategyData; onFixed: () => void }) {
  const a = data.alineacion;
  const [onlyCurrent, setOnlyCurrent] = useState(true);
  if (!a.ok) return <p className="hud-muted">{a.detalle}</p>;
  const t = a.totales;
  const fix = async (project: string, initiative: string | null) => {
    await fixAlignment(project, initiative);
    onFixed();
  };
  return (
    <>
      <div className="hud-brief-stats">
        <div>
          <strong>{t?.vigentes_cubiertas ?? 0}/{t?.vigentes ?? 0}</strong>
          <span>iniciativas del año {a.ano_vigente} con proyecto</span>
        </div>
        <div className={t?.vigentes_sin_proyecto ? "warn" : ""}>
          <strong>{t?.vigentes_sin_proyecto ?? 0}</strong>
          <span>vigentes sin proyecto</span>
        </div>
        <div>
          <strong>{t?.proyectos_sin_iniciativa ?? 0}</strong>
          <span>proyectos sin iniciativa del plan</span>
        </div>
      </div>
      <p className="hud-muted small">
        {a.documento}: cruce aproximado por parecido (embeddings locales). «Posible» es para
        confirmar.{" "}
        <label className="strat-check">
          <input
            type="checkbox"
            checked={onlyCurrent}
            onChange={(e) => setOnlyCurrent(e.target.checked)}
          />{" "}
          solo las vigentes
        </label>
      </p>
      <div className="strat-axes">
        {(a.ejes ?? []).map((e) => (
          <section key={e.id}>
            <h4>
              Eje {e.id}: {e.titulo}
            </h4>
            <p className="hud-muted small">
              {e.proyectos} proyectos · avance medio {e.avance_promedio == null ? "—" : `${Math.round(e.avance_promedio)} %`}
              {e.en_riesgo ? ` · ${e.en_riesgo} en riesgo` : ""}
            </p>
            <ul className="strat-inits">
              {e.iniciativas
                .filter((i) => !onlyCurrent || i.vigente)
                .map((i) => (
                  <li key={i.num} className={`st-${i.estado}`}>
                    <span className="strat-state">{STATE_LABEL[i.estado]}</span>
                    <span>
                      #{i.num} {i.nombre}
                    </span>
                    <em>
                      {i.unidad} · año {i.ano ?? "—"}
                      {i.prioridad ? ` · ${i.prioridad}` : ""}
                    </em>
                    {i.proyectos.map((p) => (
                      <em key={p.id} className="strat-proj">
                        →{" "}
                        {p.enlace ? (
                          <a href={p.enlace} target="_blank" rel="noreferrer noopener">
                            {p.nombre}
                          </a>
                        ) : (
                          p.nombre
                        )}
                        {p.avance != null ? ` (${Math.round(p.avance)} %)` : ""}
                        {p.certeza !== "fijada" && (
                          <>
                            {" "}
                            {p.certeza === "posible" && (
                              <button className="link" onClick={() => fix(p.id, i.num)}>
                                confirmar
                              </button>
                            )}{" "}
                            <button className="link" onClick={() => fix(p.id, "ninguna")}>
                              no corresponde
                            </button>
                          </>
                        )}
                      </em>
                    ))}
                  </li>
                ))}
            </ul>
          </section>
        ))}
      </div>
      {(a.sin_iniciativa?.length ?? 0) > 0 && (
        <>
          <h3>Proyectos sin iniciativa del plan ({a.sin_iniciativa?.length})</h3>
          <ul className="hud-list strat-orphans">
            {a.sin_iniciativa?.slice(0, 30).map((p) => (
              <li key={p.id} className={p.nivel === "alto" ? "warn" : ""}>
                <span>
                  {p.enlace ? (
                    <a href={p.enlace} target="_blank" rel="noreferrer noopener">
                      {p.nombre}
                    </a>
                  ) : (
                    p.nombre
                  )}
                </span>
                <em>{p.tablero}</em>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}

function TimeLayer({ data }: { data: StrategyData }) {
  const t = data.tiempo;
  const p = data.personas;
  const max = Math.max(1, ...t.por_grupo.map((g) => g.horas));
  return (
    <div className="hud-brief-cols">
      <section>
        <h4>Mi tiempo · últimos {t.dias} días</h4>
        <div className="hud-brief-stats">
          <div className={t.carga_alta ? "warn" : ""}>
            <strong>{pct(t.fraccion_reuniones)}</strong>
            <span>
              en reuniones ({t.horas_reunion} de {t.capacidad_horas} h)
            </span>
          </div>
          <div>
            <strong>{pct(t.fraccion_operativo)}</strong>
            <span>operativo (sin proyecto)</span>
          </div>
          <div className={t.proxima_semana.carga_alta ? "warn" : ""}>
            <strong>{t.proxima_semana.horas_reunion} h</strong>
            <span>reuniones próximos días</span>
          </div>
        </div>
        <ul className="strat-bars" aria-label="Horas por grupo">
          {t.por_grupo.map((g) => (
            <li key={g.grupo}>
              <span>{g.grupo}</span>
              <i style={{ width: `${(g.horas / max) * 100}%` }} />
              <em>{g.horas} h</em>
            </li>
          ))}
        </ul>
        <p className="hud-muted small">Reunión ↔ proyecto por el título: es aproximado.</p>
      </section>

      <section>
        <h4>
          Críticos sin tiempo · {t.criticos_sin_tiempo.length} de {t.criticos_total}
        </h4>
        <ul className="hud-list">
          {t.criticos_sin_tiempo.slice(0, 8).map((c, i) => (
            <li key={i} className="warn">
              <span>
                {c.enlace ? (
                  <a href={c.enlace} target="_blank" rel="noreferrer noopener">
                    {c.nombre}
                  </a>
                ) : (
                  c.nombre
                )}
              </span>
              <em>{c.responsable ?? "Sin responsable"}</em>
            </li>
          ))}
        </ul>
      </section>

      <section>
        <h4>Contactos que se enfrían</h4>
        {p.enfriandose.length === 0 && <p className="hud-muted">Ninguno.</p>}
        <ul className="hud-list">
          {p.enfriandose.map((c) => (
            <li key={c.clave}>
              <span>{c.persona}</span>
              <em>{c.motivo}</em>
            </li>
          ))}
        </ul>
      </section>

      <section>
        <h4>Carga por responsable</h4>
        <ul className="hud-list">
          {p.carga.slice(0, 10).map((c) => (
            <li key={c.clave} className={c.sobrecargado ? "warn" : ""}>
              <span>{c.persona}</span>
              <em>
                {c.proyectos.length} proyectos
                {c.en_riesgo ? ` · ${c.en_riesgo} en riesgo` : ""}
                {c.vencidas ? ` · ${c.vencidas} vencidas` : ""}
                {c.sobrecargado ? " · sobrecargado" : ""}
              </em>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}
