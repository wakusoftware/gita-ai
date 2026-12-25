// Revisión semanal (H10 entrega 2): qué avanzó y qué se atrasó contra la semana anterior,
// la semana en reuniones, tres prioridades propuestas y la agenda sugerida. Mismo componente
// en la vista Briefing (tema chat) y en Estrategia del HUD. «Exportar a Word» lo arma el
// backend sin modelo.
import { useState } from "react";
import { exportWeekly, fetchFileBlob, type WeeklyData, type WeeklyRow } from "./api";

const day = (iso?: string | null) =>
  iso
    ? new Date(`${iso.slice(0, 10)}T12:00:00`).toLocaleDateString("es-VE", {
        day: "numeric",
        month: "long",
      })
    : "";

type Theme = "chat" | "hud";
const cls = (t: Theme) =>
  t === "hud"
    ? { list: "hud-list", muted: "hud-muted", btn: "hud-mini", err: "hud-error" }
    : { list: "b-list", muted: "muted", btn: "", err: "error-text" };

function Rows({
  rows,
  kind,
  theme,
}: {
  rows: WeeklyRow[];
  kind: "up" | "down" | "better";
  theme: Theme;
}) {
  return (
    <ul className={`${cls(theme).list} wk-rows`}>
      {rows.map((r, i) => (
        <li key={i} className={kind === "down" ? "warn" : ""}>
          <span>
            {r.enlace ? (
              <a href={r.enlace} target="_blank" rel="noreferrer noopener">
                {r.nombre}
              </a>
            ) : (
              r.nombre
            )}
            <em>
              {" "}
              · {r.tablero}
              {kind === "up" && r.de != null && r.a != null
                ? ` · ${Math.round(r.de)} % → ${Math.round(r.a)} % (+${r.puntos})`
                : r.motivo
                  ? ` · ${r.motivo}`
                  : ""}
            </em>
          </span>
        </li>
      ))}
    </ul>
  );
}

export function WeeklyReview({
  data,
  onAsk,
  theme = "chat",
}: {
  data: WeeklyData;
  onAsk?: (text: string) => void;
  theme?: Theme;
}) {
  const c = cls(theme);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!data.ok) return <p className={c.muted}>{data.detalle}</p>;
  const p = data.proyectos!;
  const r = data.reuniones!;

  const download = async () => {
    setBusy(true);
    setError(null);
    try {
      const file = await exportWeekly();
      const url = await fetchFileBlob(file.id);
      const a = document.createElement("a");
      a.href = url;
      a.download = file.nombre;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
    } catch (e) {
      setError(String((e as Error)?.message ?? e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="wk">
      <div className="wk-head">
        <span className={c.muted}>
          Del {day(data.desde)} al {day(data.hasta)}
          {data.base ? ` · comparado con la foto del ${day(data.base)}` : ""}
        </span>
        <button className={c.btn} onClick={() => void download()} disabled={busy}>
          {busy ? "Generando…" : "Exportar a Word"}
        </button>
      </div>
      {error && <p className={c.err}>{error}</p>}
      {data.detalle && <p className={`${c.muted} small`}>{data.detalle}</p>}

      <div className={theme === "hud" ? "hud-brief-stats" : "wk-stats"}>
        <div>
          <strong>{p.avanzaron_total}</strong>
          <span>proyectos avanzaron</span>
        </div>
        <div className={p.se_atrasaron_total ? "warn" : ""}>
          <strong>{p.se_atrasaron_total}</strong>
          <span>se atrasaron</span>
        </div>
        <div>
          <strong>{r.eventos}</strong>
          <span>reuniones ({r.horas} h)</span>
        </div>
        <div className={r.sin_tarea ? "warn" : ""}>
          <strong>
            {r.sin_tarea}/{r.compromisos_nuevos}
          </strong>
          <span>acuerdos nuevos sin tarea</span>
        </div>
        <div className={data.asignaciones?.vencidas ? "warn" : ""}>
          <strong>{data.asignaciones?.vencidas ?? 0}</strong>
          <span>asignaciones vencidas</span>
        </div>
      </div>

      {(data.prioridades ?? []).length > 0 && (
        <>
          <h3>Prioridades propuestas para la próxima semana</h3>
          <ol className="wk-prio">
            {data.prioridades!.map((x, i) => (
              <li key={i}>
                <strong>
                  {x.enlace ? (
                    <a href={x.enlace} target="_blank" rel="noreferrer noopener">
                      {x.texto}
                    </a>
                  ) : (
                    x.texto
                  )}
                </strong>
                <span className={c.muted}> · {x.porque}</span>
              </li>
            ))}
          </ol>
        </>
      )}

      <div className="wk-cols">
        <section>
          <h3>Qué avanzó</h3>
          {p.avanzaron.length === 0 ? (
            <p className={c.muted}>
              {data.base ? "Ningún proyecto subió su avance." : "Sin foto anterior."}
            </p>
          ) : (
            <Rows rows={p.avanzaron} kind="up" theme={theme} />
          )}
          {p.mejoraron.length > 0 && (
            <>
              <h4>Bajaron su nivel de riesgo</h4>
              <Rows rows={p.mejoraron} kind="better" theme={theme} />
            </>
          )}
        </section>
        <section>
          <h3>Qué se atrasó</h3>
          {p.se_atrasaron.length === 0 ? (
            <p className={c.muted}>Nada empeoró.</p>
          ) : (
            <Rows rows={p.se_atrasaron} kind="down" theme={theme} />
          )}
        </section>
      </div>

      {(data.proxima_semana ?? []).length > 0 && (
        <>
          <h3>Agenda sugerida para la próxima semana</h3>
          <ul className={c.list}>
            {data.proxima_semana!.map((s) => (
              <li key={s.id} className="b-sug">
                <span>
                  <strong>{s.titulo}</strong>
                  <em> · {s.motivo}</em>
                </span>
                {onAsk && s.hueco && (
                  <button className={theme === "hud" ? "hud-mini" : "link"} onClick={() => onAsk(s.pedido)}>
                    Agendar
                  </button>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
