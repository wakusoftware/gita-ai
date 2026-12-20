import { useEffect, useState, type ReactNode } from "react";
import { fetchHealth, type Health } from "./api";

// Pantalla de arranque: el servidor ya escucha, pero conecta servicios (red, base de datos,
// conectores, privacidad). Se muestra el paso actual hasta que el asistente está listo.
export function Startup({ children }: { children: ReactNode }) {
  const [health, setHealth] = useState<Health | null>(null);
  const [offline, setOffline] = useState(false);
  const [done, setDone] = useState<string[]>([]);

  useEffect(() => {
    let alive = true;
    let timer: number | undefined;
    const poll = async () => {
      try {
        const h = await fetchHealth();
        if (!alive) return;
        setOffline(false);
        setHealth((prev) => {
          if (prev && prev.paso !== h.paso && !prev.listo)
            setDone((d) => (d.includes(prev.paso) ? d : [...d, prev.paso]));
          return h;
        });
        if (h.listo || h.error) return;
      } catch {
        if (alive) setOffline(true);
      }
      timer = window.setTimeout(poll, 800);
    };
    void poll();
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, []);

  if (health?.listo) return <>{children}</>;

  const title = health?.error
    ? "No se pudo arrancar"
    : offline
      ? "Conectando con el asistente…"
      : "Arrancando…";
  return (
    <div className="startup">
      <div className="startup-card">
        <div className="startup-brand">{health?.asistente ?? "Asistente"}</div>
        {!health?.error && <div className="startup-spinner" aria-hidden />}
        <h1>{title}</h1>
        {health?.error ? (
          <>
            <p className="startup-error">{health.error}</p>
            <p className="muted">
              Revisa <code>docker compose logs asistente</code>.
            </p>
            <button onClick={() => window.location.reload()}>Reintentar</button>
          </>
        ) : (
          <ul className="startup-steps">
            {done.map((s) => (
              <li key={s} className="ok">
                {s}
              </li>
            ))}
            <li className="now">
              {offline ? "Esperando al servidor" : (health?.paso ?? "Iniciando")}
            </li>
          </ul>
        )}
      </div>
    </div>
  );
}
