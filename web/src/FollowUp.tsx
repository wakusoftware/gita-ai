// «Sin seguimiento» (spec 9.1 punto 5 y 9.2): compromisos de las reuniones de Plaud que no
// tienen tarea en Asignaciones. El cruce es local (embeddings) y aproximado: se muestra la
// certeza y, en los dudosos, la tarea parecida. El usuario elige cuáles crear —el pedido va
// al chat y cada creación pasa por su aprobación— o los marca como «no aplica».
import { useCallback, useEffect, useState } from "react";
import {
  dismissCommitment,
  fetchCommitments,
  restoreCommitment,
  type Commitment,
  type CommitmentsData,
} from "./api";

const SHOW = 8;

const day = (iso: string | null) =>
  iso
    ? new Date(`${iso.slice(0, 10)}T12:00:00`).toLocaleDateString("es-VE", {
        day: "numeric",
        month: "short",
      })
    : "";

function request(rows: Commitment[]): string {
  const lines = rows.map((c, i) => {
    const bits = [`reunión «${c.reunion}» del ${day(c.reunion_fecha)}`];
    if (c.quien) bits.push(`responsable según la minuta: ${c.quien}`);
    if (c.cuando) bits.push(`fecha en la minuta: ${c.cuando}`);
    return `${i + 1}. ${c.que} (${bits.join("; ")})`;
  });
  return [
    "Crea tareas en Asignaciones para estos compromisos de reuniones que no tienen seguimiento:",
    ...lines,
    "Propón un create_item por cada uno (Estado Pendiente, Fecha de Asignación hoy). Si no " +
      "está claro el responsable, la entrega, la prioridad o la gerencia, pregúntame antes " +
      "de proponer.",
  ].join("\n");
}

export function FollowUp({ onAsk }: { onAsk?: (text: string) => void }) {
  const [data, setData] = useState<CommitmentsData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [all, setAll] = useState(false);
  const [undo, setUndo] = useState<Commitment | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await fetchCommitments());
      setError(null);
    } catch (e) {
      setError(
        e instanceof Error ? e.message : "No se pudieron cruzar los compromisos.",
      );
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const toggle = (id: string) =>
    setPicked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const dismiss = async (c: Commitment) => {
    await dismissCommitment(c.id);
    setUndo(c);
    setPicked((prev) => {
      const next = new Set(prev);
      next.delete(c.id);
      return next;
    });
    setData((d) =>
      d ? { ...d, compromisos: d.compromisos.filter((x) => x.id !== c.id) } : d,
    );
  };

  const restore = async () => {
    if (!undo) return;
    await restoreCommitment(undo.id);
    setUndo(null);
    await load();
  };

  const rows = data?.compromisos ?? [];
  const missing = rows.filter((c) => c.clase === "sin_tarea");
  const doubtful = rows.filter((c) => c.clase === "dudoso");
  const chosen = rows.filter((c) => picked.has(c.id));

  return (
    <section className="followup">
      <h2>Sin seguimiento</h2>
      {!data && !error && <p className="muted">Cruzando minutas y tareas…</p>}
      {error && <p className="muted">{error}</p>}
      {data && !data.ok && <p className="muted">{data.detalle}</p>}
      {data?.ok && (
        <>
          <p className="muted small">
            Compromisos de las reuniones grabadas desde el {day(data.desde ?? null)}{" "}
            cruzados con{" "}
            <a href={data.enlace_tablero} target="_blank" rel="noreferrer">
              {data.tablero}
            </a>
            : {data.totales?.sin_tarea ?? 0} sin tarea ·{" "}
            {data.totales?.dudoso ?? 0} dudosos · {data.totales?.con_tarea ?? 0} con
            tarea. El cruce es aproximado.
            {data.detalle ? ` ${data.detalle}` : ""}
          </p>
          {missing.length === 0 && doubtful.length === 0 && (
            <p className="muted">Todos los compromisos tienen tarea.</p>
          )}
          {doubtful.length > 0 && (
            <>
              <h4>Dudosos: puede que ya tengan tarea</h4>
              <ul className="fu-list">
                {doubtful.map((c) => (
                  <Row
                    key={c.id}
                    c={c}
                    picked={picked.has(c.id)}
                    onPick={() => toggle(c.id)}
                    onDismiss={() => void dismiss(c)}
                  />
                ))}
              </ul>
            </>
          )}
          {missing.length > 0 && (
            <>
              <h4>Sin tarea</h4>
              <ul className="fu-list">
                {(all ? missing : missing.slice(0, SHOW)).map((c) => (
                  <Row
                    key={c.id}
                    c={c}
                    picked={picked.has(c.id)}
                    onPick={() => toggle(c.id)}
                    onDismiss={() => void dismiss(c)}
                  />
                ))}
              </ul>
              {missing.length > SHOW && (
                <button className="fu-more" onClick={() => setAll((v) => !v)}>
                  {all ? "Ver menos" : `Ver los ${missing.length}`}
                </button>
              )}
            </>
          )}
          <div className="fu-bar">
            <button
              disabled={chosen.length === 0 || !onAsk}
              onClick={() => {
                onAsk?.(request(chosen));
                setPicked(new Set());
              }}
              title="Abre una conversación nueva; cada tarea pasa por tu aprobación"
            >
              Crear tareas{chosen.length ? ` (${chosen.length})` : ""}
            </button>
            {undo && (
              <span className="muted small">
                «{undo.que.slice(0, 60)}
                {undo.que.length > 60 ? "…" : ""}» marcado como no aplica ·{" "}
                <button className="link" onClick={() => void restore()}>
                  Deshacer
                </button>
              </span>
            )}
          </div>
        </>
      )}
    </section>
  );
}

function Row({
  c,
  picked,
  onPick,
  onDismiss,
}: {
  c: Commitment;
  picked: boolean;
  onPick: () => void;
  onDismiss: () => void;
}) {
  return (
    <li className={c.vencido ? "warn" : ""}>
      <input
        type="checkbox"
        checked={picked}
        onChange={onPick}
        aria-label={`Elegir: ${c.que}`}
      />
      <span>
        {c.que}
        <em>
          {" "}
          · {c.reunion} ({day(c.reunion_fecha)})
          {c.quien ? ` · ${c.quien}` : ""}
          {c.cuando ? ` · para el ${day(c.cuando)}` : ""}
          {c.vencido ? " · vencido" : ""}
        </em>
        {c.tarea && (
          <em className="fu-task">
            {" "}
            Parecida a{" "}
            <a href={c.tarea.enlace} target="_blank" rel="noreferrer">
              {c.tarea.nombre}
            </a>{" "}
            ({c.tarea.estado}) · certeza {c.certeza}
          </em>
        )}
      </span>
      <button className="fu-na" onClick={onDismiss} title="No necesita tarea">
        No aplica
      </button>
    </li>
  );
}
