// Briefing como pantalla de entrada del HUD (spec 9.1 y 10.2, H8 entrega 3). Mismo
// contenido que la vista Briefing, condensado y con el estilo del HUD: lo más importante,
// los conteos del día y cuatro columnas. «Escúchalo» lo lee en voz solo con conteos.
import type { BriefingData } from "./api";

const hour = (iso: string) =>
  iso && iso.includes("T")
    ? new Date(iso).toLocaleTimeString("es-VE", {
        hour: "numeric",
        minute: "2-digit",
      })
    : "Todo el día";
const day = (iso: string | null | undefined) =>
  iso
    ? new Date(
        iso.length === 10 ? `${iso}T12:00:00` : iso,
      ).toLocaleDateString("es-VE", {
        weekday: "long",
        day: "numeric",
        month: "long",
      })
    : "";

export function HudBriefing({
  data,
  isToday,
  speaking,
  canSpeak,
  onListen,
  onStop,
  onClose,
}: {
  data: BriefingData;
  isToday: boolean;
  speaking: boolean;
  canSpeak: boolean;
  onListen: () => void;
  onStop: () => void;
  onClose: () => void;
}) {
  const { agenda, asignaciones: a } = data.dia;
  const events = agenda.eventos.filter((e) => !e.dia_completo);
  const p = data.proyectos;
  const s = data.seguimiento;
  const stats: { n: number | null | undefined; label: string; warn?: boolean }[] = [
    { n: agenda.ok ? events.length : null, label: "reuniones" },
    {
      n: agenda.ok ? events.filter((e) => e.solapa).length : null,
      label: "se solapan",
      warn: true,
    },
    { n: a.ok ? a.vencidas_total : null, label: "vencidas", warn: true },
    { n: a.ok ? a.vencen_hoy?.length : null, label: "vencen hoy" },
    { n: p.ok ? p.en_riesgo_total : null, label: "proyectos en riesgo o atención", warn: true },
    { n: s?.ok ? s.totales?.sin_tarea : null, label: "compromisos sin tarea" },
    {
      n: data.estrategia?.ok ? data.estrategia.agenda_total : null,
      label: "sugerencias de agenda",
    },
    {
      n: data.estrategia?.ok ? data.estrategia.radar_total : null,
      label: "proyectos desviándose",
      warn: true,
    },
  ];

  return (
    <div className="hud-expand hud-brief" role="dialog" aria-label="Briefing del día">
      <header>
        <h3>
          Briefing · {day(data.fecha)}
          {!isToday && <span className="hud-old"> · no es de hoy</span>}
        </h3>
        <div className="hud-brief-actions">
          {canSpeak &&
            (speaking ? (
              <button className="hud-mini on" onClick={onStop}>
                Detener
              </button>
            ) : (
              <button
                className="hud-mini"
                onClick={onListen}
                title="Solo conteos, sin nombres"
              >
                Escúchalo
              </button>
            ))}
          <button className="hud-mini" onClick={onClose} title="Ir al HUD (Esc)">
            Continuar
          </button>
        </div>
      </header>

      {data.destacado && <p className="hud-brief-lead">{data.destacado}</p>}

      <div className="hud-brief-stats">
        {stats
          .filter((x) => x.n !== null && x.n !== undefined)
          .map((x) => (
            <div key={x.label} className={x.warn && x.n ? "warn" : ""}>
              <strong>{x.n}</strong>
              <span>{x.label}</span>
            </div>
          ))}
      </div>

      <div className="hud-brief-cols">
        <section>
          <h4>Tu día</h4>
          {!agenda.ok && <p className="hud-muted">{agenda.detalle}</p>}
          {agenda.ok && events.length === 0 && (
            <p className="hud-muted">Sin reuniones hoy.</p>
          )}
          <ul className="hud-list">
            {events.map((e, i) => (
              <li key={i} className={e.solapa ? "warn" : ""}>
                <span>{e.titulo}</span>
                <em>
                  {hour(e.inicio)}
                  {e.solapa ? " · se solapa" : ""}
                </em>
              </li>
            ))}
            {(a.vencidas ?? []).slice(0, 3).map((r, i) => (
              <li key={`v${i}`} className="warn">
                <span>{r.nombre}</span>
                <em>
                  Vencida · {r.responsable}
                  {r.dias_atraso ? ` · ${r.dias_atraso} días` : ""}
                </em>
              </li>
            ))}
          </ul>
        </section>

        <section>
          <h4>Para preparar</h4>
          {data.preparar.length === 0 && (
            <p className="hud-muted">Sin minutas anteriores para las reuniones de hoy.</p>
          )}
          <ul className="hud-list">
            {data.preparar.map((x, i) => (
              <li key={i}>
                <span>{x.evento}</span>
                <em>
                  {hour(x.inicio)} · última minuta: {x.minuta}
                  {x.compromisos.length
                    ? ` · ${x.compromisos.length} compromisos abiertos`
                    : ""}
                </em>
              </li>
            ))}
          </ul>
        </section>

        <section>
          <h4>Proyectos</h4>
          {!p.ok && <p className="hud-muted">{p.detalle}</p>}
          <ul className="hud-list">
            {(p.en_riesgo ?? []).slice(0, 4).map((r, i) => (
              <li key={i} className={r.nivel === "alto" ? "warn" : ""}>
                <span>{r.nombre}</span>
                <em>
                  {r.tablero} · {r.motivos?.[0] ?? r.nivel}
                </em>
              </li>
            ))}
            {(p.cambios ?? []).slice(0, 3).map((c, i) => (
              <li key={`c${i}`} className={c.peor ? "warn" : ""}>
                <span>{c.nombre}</span>
                <em>Cambió: {c.cambio}</em>
              </li>
            ))}
          </ul>
        </section>

        {data.estrategia?.ok && (
          <section>
            <h4>Sugerencias y desvíos</h4>
            <ul className="hud-list">
              {(data.estrategia.agenda ?? []).map((x) => (
                <li key={x.id}>
                  <span>{x.titulo}</span>
                  <em>{x.etiqueta}</em>
                </li>
              ))}
              {(data.estrategia.radar ?? []).slice(0, 3).map((r, i) => (
                <li key={`r${i}`} className={r.nivel === "alto" ? "warn" : ""}>
                  <span>{r.nombre}</span>
                  <em>{r.senales[0]?.texto}</em>
                </li>
              ))}
            </ul>
            <p className="hud-muted small">Todo, en Estrategia.</p>
          </section>
        )}

        <section>
          <h4>Sin seguimiento</h4>
          {!s && <p className="hud-muted">Este briefing es anterior al cruce.</p>}
          {s && !s.ok && <p className="hud-muted">{s.detalle}</p>}
          <ul className="hud-list">
            {(s?.dudosos ?? []).slice(0, 2).map((c) => (
              <li key={c.id} className="doubt">
                <span>{c.que}</span>
                <em>Dudoso · parecida a {c.tarea?.nombre}</em>
              </li>
            ))}
            {(s?.sin_tarea ?? []).slice(0, 4).map((c) => (
              <li key={c.id} className={c.vencido ? "warn" : ""}>
                <span>{c.que}</span>
                <em>
                  {c.reunion}
                  {c.vencido ? " · vencido" : ""}
                </em>
              </li>
            ))}
          </ul>
        </section>
      </div>
    </div>
  );
}
