// Vista Briefing (spec 9.1 y 10.1): el resumen del día, los anteriores y el portafolio.
// Todo sale de /api/briefing y /api/portafolio, armado sin el modelo salvo el párrafo
// «Lo más importante».
import { useCallback, useEffect, useState } from "react";
import {
  fetchBriefing,
  fetchPortfolio,
  runBriefing,
  type AssignmentRow,
  type BriefingData,
  type PortfolioData,
} from "./api";
import { FollowUp } from "./FollowUp";
import { PortfolioBoards, RiskList } from "./Portfolio";
import { WeeklyReview } from "./Weekly";

const hour = (iso: string) =>
  iso && iso.includes("T")
    ? new Date(iso).toLocaleTimeString("es-VE", {
        hour: "numeric",
        minute: "2-digit",
      })
    : "Todo el día";
const day = (iso: string | null) =>
  iso
    ? new Date(iso.length === 10 ? `${iso}T12:00:00` : iso).toLocaleDateString(
        "es-VE",
        {
          weekday: "short",
          day: "numeric",
          month: "short",
        },
      )
    : "";

export function BriefingView({
  onAsk,
}: {
  onAsk?: (text: string) => void; // abre una conversación nueva con este pedido
}) {
  const [data, setData] = useState<BriefingData | null>(null);
  const [dates, setDates] = useState<string[]>([]);
  const [portfolio, setPortfolio] = useState<PortfolioData | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (fecha?: string) => {
    try {
      const r = await fetchBriefing(fecha);
      setData(r.briefing);
      setDates(r.fechas);
      setError(null);
    } catch (e) {
      setError(
        e instanceof Error ? e.message : "No se pudo cargar el briefing.",
      );
    }
  }, []);

  useEffect(() => {
    void load();
    fetchPortfolio()
      .then(setPortfolio)
      .catch(() => {});
  }, [load]);

  const generate = async () => {
    setBusy(true);
    try {
      const r = await runBriefing();
      setData(r.briefing);
      setDates(r.fechas);
      setPortfolio(await fetchPortfolio());
      setError(null);
    } catch (e) {
      setError(
        e instanceof Error ? e.message : "No se pudo generar el briefing.",
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="briefing">
      <div className="briefing-bar">
        <select
          value={data?.fecha ?? ""}
          onChange={(e) => void load(e.target.value)}
          disabled={dates.length === 0}
          aria-label="Día del briefing"
        >
          {dates.length === 0 && (
            <option value="">Sin briefings guardados</option>
          )}
          {dates.map((f) => (
            <option key={f} value={f}>
              {day(f)}
            </option>
          ))}
        </select>
        <button onClick={() => void generate()} disabled={busy}>
          {busy ? "Generando… (unos segundos)" : "Generar ahora"}
        </button>
        {data && (
          <span className="muted">
            Generado {day(data.generado)} a las {hour(data.generado)}
          </span>
        )}
      </div>
      {error && <p className="error-text">{error}</p>}
      {!data && !error && (
        <p className="muted">
          Todavía no hay briefing. Se genera solo de lunes a viernes a la hora
          configurada, o pulsa «Generar ahora».
        </p>
      )}
      {data && <BriefingBody data={data} onAsk={onAsk} />}

      <FollowUp onAsk={onAsk} />

      <h2 className="briefing-h">Portafolio de proyectos</h2>
      {!portfolio && <p className="muted">Cargando…</p>}
      {portfolio && !portfolio.ok && (
        <p className="muted">{portfolio.detalle}</p>
      )}
      {portfolio?.ok && (
        <PortfolioBoards
          boards={portfolio.tableros}
          theme="chat"
          trend={portfolio.tendencia}
        />
      )}
    </div>
  );
}

function BriefingBody({
  data,
  onAsk,
}: {
  data: BriefingData;
  onAsk?: (text: string) => void;
}) {
  const { agenda, asignaciones: a } = data.dia;
  const p = data.proyectos;
  const st = data.estrategia;
  return (
    <>
      {data.destacado && (
        <section className="briefing-top">
          <h2>Lo más importante</h2>
          <p>{data.destacado}</p>
        </section>
      )}

      {data.semana && (
        <section className="briefing-week">
          <h2>Revisión de la semana</h2>
          <WeeklyReview data={data.semana} onAsk={onAsk} />
        </section>
      )}

      <div className="briefing-grid">
        <section>
          <h2>Tu día</h2>
          {!agenda.ok && <p className="muted">{agenda.detalle}</p>}
          {agenda.ok && agenda.eventos.length === 0 && (
            <p className="muted">Sin reuniones hoy.</p>
          )}
          <ul className="b-list">
            {agenda.eventos.map((e, i) => (
              <li key={i} className={e.solapa ? "warn" : ""}>
                <span className="b-time">
                  {e.dia_completo ? "Todo el día" : hour(e.inicio)}
                </span>
                <span>
                  {e.enlace ? (
                    <a href={e.enlace} target="_blank" rel="noreferrer">
                      {e.titulo}
                    </a>
                  ) : (
                    e.titulo
                  )}
                  {e.solapa && <em className="warn"> · se solapa</em>}
                  {e.lugar && <em> · {e.lugar}</em>}
                </span>
              </li>
            ))}
          </ul>
          {(agenda.huecos ?? []).length > 0 && (
            <p className="muted small">
              Libre:{" "}
              {agenda
                .huecos!.map((h) => `${hour(h.inicio)}–${hour(h.fin)}`)
                .join(" · ")}
            </p>
          )}
          {agenda.detalle && agenda.ok && (
            <p className="muted small">{agenda.detalle}</p>
          )}

          <h3>
            Asignaciones{" "}
            {a.enlace && (
              <a
                href={a.enlace}
                target="_blank"
                rel="noreferrer"
                className="small"
              >
                abrir tablero
              </a>
            )}
          </h3>
          {!a.ok && <p className="muted">{a.detalle}</p>}
          {a.ok && (
            <>
              <p className="muted small">
                {a.vencidas_total ?? 0} vencidas · {a.vencen_hoy?.length ?? 0}{" "}
                vencen hoy · {a.bloqueadas?.length ?? 0} bloqueadas ·{" "}
                {a.pendientes_total ?? 0} pendientes en total
              </p>
              <Assignments title="Vencidas" rows={a.vencidas} />
              <Assignments title="Vencen hoy" rows={a.vencen_hoy} />
              <Assignments title="Bloqueadas" rows={a.bloqueadas} />
            </>
          )}
        </section>

        <section>
          <h2>Para preparar</h2>
          {data.preparar.length === 0 && (
            <p className="muted">
              Ninguna reunión de hoy tiene minutas anteriores relacionadas.
            </p>
          )}
          {data.preparar.map((x, i) => (
            <div key={i} className="b-card">
              <strong>
                {hour(x.inicio)} · {x.evento}
              </strong>
              <em>
                Última minuta: {x.minuta} ({day(x.minuta_fecha)}, {x.motivo})
              </em>
              {x.compromisos.length > 0 && (
                <ul>
                  {x.compromisos.map((c, j) => (
                    <li key={j}>{c}</li>
                  ))}
                </ul>
              )}
            </div>
          ))}

          <h2>Reuniones recientes</h2>
          {data.reuniones.length === 0 && (
            <p className="muted">Sin grabaciones en las últimas 48 horas.</p>
          )}
          {data.reuniones.map((m, i) => (
            <div key={i} className="b-card">
              <strong>{m.titulo}</strong>
              <em>{day(m.fecha)}</em>
              {m.compromisos.length > 0 && (
                <ul>
                  {m.compromisos.map((c, j) => (
                    <li key={j}>{c}</li>
                  ))}
                </ul>
              )}
            </div>
          ))}
        </section>
      </div>

      <section>
        <h2>Proyectos</h2>
        {!p.ok && <p className="muted">{p.detalle}</p>}
        {p.ok && (
          <>
            <h3>
              En riesgo o con atención{" "}
              <span className="muted small">
                ({p.en_riesgo?.length ?? 0} de {p.en_riesgo_total ?? 0})
              </span>
            </h3>
            <RiskList items={p.en_riesgo ?? []} />
            <h3>Cambios desde el último briefing</h3>
            {p.primera_foto ? (
              <p className="muted">
                Es el primer briefing con foto de los proyectos: los cambios se
                ven desde mañana.
              </p>
            ) : (p.cambios ?? []).length === 0 ? (
              <p className="muted">Sin cambios.</p>
            ) : (
              <ul className="b-list">
                {p.cambios!.map((c, i) => (
                  <li key={i} className={c.peor ? "warn" : ""}>
                    <span>
                      <a href={c.enlace} target="_blank" rel="noreferrer">
                        {c.nombre}
                      </a>
                      <em>
                        {" "}
                        · {c.tablero} · {c.cambio}
                      </em>
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </section>

      {st?.ok && (
        <div className="briefing-grid">
          <section>
            <h2>
              Sugerencias para tu agenda{" "}
              <span className="muted small">
                ({st.agenda?.length ?? 0} de {st.agenda_total ?? 0})
              </span>
            </h2>
            {(st.agenda ?? []).length === 0 && (
              <p className="muted">Nada que proponer hoy.</p>
            )}
            <ul className="b-list">
              {(st.agenda ?? []).map((s) => (
                <li key={s.id} className="b-sug">
                  <span>
                    <strong>{s.titulo}</strong>
                    <em>
                      {" "}
                      · {s.etiqueta}
                      {s.hueco ? ` · ${day(s.hueco.inicio)} ${hour(s.hueco.inicio)}` : ""}
                    </em>
                    <br />
                    <span className="muted small">{s.motivo}</span>
                  </span>
                  {onAsk && s.hueco && (
                    <button className="link" onClick={() => onAsk(s.pedido)}>
                      Agendar
                    </button>
                  )}
                </li>
              ))}
            </ul>
            <p className="muted small">
              Agendar abre una conversación: se crea en la agenda de la asistente
              solo con tu aprobación. Todas las sugerencias, en el HUD → Estrategia.
            </p>
          </section>
          <section>
            <h2>
              Se está desviando{" "}
              <span className="muted small">
                ({st.radar?.length ?? 0} de {st.radar_total ?? 0})
              </span>
            </h2>
            {(st.radar ?? []).length === 0 && (
              <p className="muted">Ningún proyecto se está desviando.</p>
            )}
            <ul className="b-list">
              {(st.radar ?? []).map((r, i) => (
                <li key={i} className={r.nivel === "alto" ? "warn" : ""}>
                  <span>
                    {r.enlace ? (
                      <a href={r.enlace} target="_blank" rel="noreferrer">
                        {r.nombre}
                      </a>
                    ) : (
                      r.nombre
                    )}
                    <em>
                      {" "}
                      · {r.tablero} · {r.senales[0]?.texto}
                    </em>
                  </span>
                </li>
              ))}
            </ul>
            {(st.huecos_estrategicos || st.criticos_sin_tiempo) && (
              <p className="muted small">
                {st.huecos_estrategicos
                  ? `${st.huecos_estrategicos} iniciativas vigentes del plan sin proyecto. `
                  : ""}
                {st.criticos_sin_tiempo
                  ? `${st.criticos_sin_tiempo} proyectos críticos sin reuniones esta semana.`
                  : ""}
              </p>
            )}
          </section>
        </div>
      )}
    </>
  );
}

function Assignments({
  title,
  rows,
}: {
  title: string;
  rows?: AssignmentRow[];
}) {
  if (!rows || rows.length === 0) return null;
  return (
    <>
      <h4>{title}</h4>
      <ul className="b-list">
        {rows.map((r, i) => (
          <li key={i}>
            <span>
              <a href={r.enlace} target="_blank" rel="noreferrer">
                {r.nombre}
              </a>
              <em>
                {" "}
                · {r.responsable}
                {r.dias_atraso ? ` · ${r.dias_atraso} días de atraso` : ""}
                {r.entrega && !r.dias_atraso
                  ? ` · entrega ${day(r.entrega)}`
                  : ""}
              </em>
            </span>
          </li>
        ))}
      </ul>
    </>
  );
}
