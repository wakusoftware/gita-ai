import { useEffect, useRef, useState } from "react";
import {
  cancelJob,
  retryJob,
  cancelSchedule,
  fetchJobs,
  type JobRun,
  type Jobs,
} from "./api";

export const STATE_LABELS: Record<JobRun["estado"], string> = {
  en_cola: "En cola",
  en_curso: "En curso",
  esperando_aprobacion: "Espera tu aprobación",
  terminada: "Terminada",
  fallida: "Fallida",
  cancelada: "Cancelada",
};

const ACTIVE = new Set(["en_cola", "en_curso", "esperando_aprobacion"]);

function when(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("es-VE", {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
  });
}

function duration(run: JobRun): string | null {
  if (!run.inicio) return null;
  const end = run.fin ? new Date(run.fin) : new Date();
  const min = Math.round(
    (end.getTime() - new Date(run.inicio).getTime()) / 60000,
  );
  if (min < 1) return "menos de 1 min";
  if (min < 60) return `${min} min`;
  return `${Math.floor(min / 60)} h ${min % 60} min`;
}

export type TaskNotice = { run: JobRun; text: string };

const NOTICE: Partial<Record<JobRun["estado"], string>> = {
  terminada: "Tarea terminada",
  fallida: "La tarea falló",
  esperando_aprobacion: "Una tarea espera tu aprobación",
};

// Sigue las tareas: cuenta las activas y avisa (en la página y con una notificación del
// sistema) cuando una termina, falla o pide aprobación.
export function useJobs(onNotice: (n: TaskNotice) => void) {
  const [jobs, setJobs] = useState<Jobs>({ ejecuciones: [], programadas: [] });
  const seen = useRef<Map<string, string> | null>(null);
  const notice = useRef(onNotice);
  notice.current = onNotice;

  const apply = useRef((data: Jobs) => {
    const before = seen.current;
    if (before) {
      for (const run of data.ejecuciones) {
        const label = NOTICE[run.estado];
        if (label && before.get(run.id) !== run.estado)
          notice.current({ run, text: label });
      }
    }
    seen.current = new Map(data.ejecuciones.map((r) => [r.id, r.estado]));
    setJobs(data);
  });

  useEffect(() => {
    let alive = true;
    // Sondeo largo: cada pedido queda abierto hasta que algo cambia en el servidor.
    const loop = async () => {
      let version: number | undefined;
      while (alive) {
        try {
          const data = await fetchJobs(version);
          if (!alive) return;
          version = data.version;
          apply.current(data);
        } catch {
          version = undefined;
          await new Promise((r) => setTimeout(r, 3000));
        }
      }
    };
    void loop();
    // Al volver a la pestaña, todo al día de inmediato.
    const onVisible = () => {
      if (document.visibilityState === "visible")
        void fetchJobs().then(
          (d) => alive && apply.current(d),
          () => undefined,
        );
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", onVisible);
    return () => {
      alive = false;
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", onVisible);
    };
  }, []);

  const refresh = async () => apply.current(await fetchJobs());
  const active = jobs.ejecuciones.filter((r) => ACTIVE.has(r.estado)).length;
  const waiting = jobs.ejecuciones.filter(
    (r) => r.estado === "esperando_aprobacion",
  ).length;
  return { jobs, refresh, active, waiting };
}

export function TasksPanel({
  jobs,
  refresh,
  onOpen,
}: {
  jobs: Jobs;
  refresh: () => Promise<void>;
  onOpen: (threadId: string) => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const [permission, setPermission] = useState(
    typeof Notification === "undefined" ? "denied" : Notification.permission,
  );

  const act = async (fn: () => Promise<unknown>) => {
    try {
      await fn();
      await refresh();
      setError(null);
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e));
    }
  };

  const active = jobs.ejecuciones.filter((r) => ACTIVE.has(r.estado));
  const done = jobs.ejecuciones.filter((r) => !ACTIVE.has(r.estado));

  return (
    <div>
      <h2>Tareas en segundo plano</h2>
      <p className="muted">
        Pedidos largos que el asistente trabaja por su cuenta, hasta 24 horas,
        en su propia conversación. Siguen aunque cierres la página o se reinicie
        el asistente. Si una tarea necesita escribir algo, se detiene y espera
        tu aprobación. Para crear una, pídesela al asistente («hazlo en segundo
        plano», «cada lunes a las 8…»).
      </p>
      {permission === "default" && (
        <button
          className="link-button"
          onClick={() =>
            void Notification.requestPermission().then(setPermission)
          }
        >
          Activar avisos de macOS cuando una tarea termine
        </button>
      )}
      {error && <div className="error">{error}</div>}

      <h3>En marcha ({active.length})</h3>
      {active.length === 0 && <p className="muted">Ninguna.</p>}
      {active.map((r) => (
        <RunRow key={r.id} run={r} onOpen={onOpen}>
          <button
            className="bad"
            onClick={() => void act(() => cancelJob(r.id))}
          >
            Cancelar
          </button>
        </RunRow>
      ))}

      {jobs.programadas.length > 0 && (
        <>
          <h3>Recurrentes</h3>
          {jobs.programadas.map((s) => (
            <div key={s.id} className="memory-row">
              <div>
                <strong>{s.titulo}</strong>
              </div>
              <div className="memory-meta muted">
                {s.recurrencia_texto ?? s.recurrencia} · próxima:{" "}
                {when(s.proxima)}
              </div>
              <div className="memory-actions">
                <button
                  className="bad"
                  onClick={() => void act(() => cancelSchedule(s.id))}
                >
                  Desactivar
                </button>
              </div>
            </div>
          ))}
        </>
      )}

      <h3>Recientes</h3>
      {done.length === 0 && (
        <p className="muted">Todavía no hay tareas terminadas.</p>
      )}
      {done.map((r) => (
        <RunRow key={r.id} run={r} onOpen={onOpen}>
          {(r.estado === "fallida" || r.estado === "cancelada") && (
            <button onClick={() => void act(() => retryJob(r.id))}>
              Reintentar
            </button>
          )}
        </RunRow>
      ))}
    </div>
  );
}

function RunRow({
  run,
  onOpen,
  children,
}: {
  run: JobRun;
  onOpen: (threadId: string) => void;
  children?: React.ReactNode;
}) {
  const d = duration(run);
  return (
    <div className={`memory-row task ${run.estado}`}>
      <div className="task-head">
        <strong>
          {run.tipo === "investigacion" && (
            <span className="kind-badge">Investigación</span>
          )}
          {run.titulo}
        </strong>
        <span className={`task-state ${run.estado}`}>
          {STATE_LABELS[run.estado]}
        </span>
      </div>
      <div className="memory-meta muted">
        {run.inicio
          ? `Empezó ${when(run.inicio)}`
          : `Creada ${when(run.creado)}`}
        {d ? ` · ${d}` : ""}
        {run.pasos ? ` · ${run.pasos} consultas` : ""}
        {run.estado === "en_curso" && run.vence
          ? ` · plazo ${when(run.vence)}`
          : ""}
      </div>
      {run.resultado && <div className="task-result">{run.resultado}</div>}
      {run.error && <div className="memory-reason">{run.error}</div>}
      <div className="memory-actions">
        <button
          className={run.estado === "esperando_aprobacion" ? "ok" : ""}
          onClick={() => onOpen(run.hilo)}
        >
          {run.estado === "esperando_aprobacion"
            ? "Revisar y aprobar"
            : "Abrir conversación"}
        </button>
        {children}
      </div>
    </div>
  );
}
