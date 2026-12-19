import { useCallback, useEffect, useState } from "react";
import {
  approveMemory,
  deleteMemory,
  editMemory,
  fetchMemories,
  type Memory,
} from "./api";

const TYPE_LABELS: Record<string, string> = {
  preferencia: "Preferencia",
  dato_personal: "Dato personal",
  forma_de_trabajo: "Forma de trabajo",
  decision: "Decisión",
  persona: "Persona",
  proyecto: "Proyecto",
};

const SOURCE_LABELS: Record<string, string> = {
  usuario: "lo dijiste tú",
  explicito: "pediste recordarlo",
  contenido: "de contenido leído",
};

export function MemoryPanel({ onChange }: { onChange: () => void }) {
  const [items, setItems] = useState<Memory[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setItems(await fetchMemories());
      setError(null);
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const act = async (fn: () => Promise<unknown>) => {
    try {
      await fn();
      await load();
      onChange();
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e));
    }
  };

  const pending = items?.filter((m) => m.estado === "pendiente") ?? [];
  const active = items?.filter((m) => m.estado === "activa") ?? [];

  return (
    <div>
      <h2>Lo que recuerdo de ti</h2>
      <p className="muted">
        Lo que el asistente recuerda de ti entre conversaciones. Es contexto, no
        autoridad: nunca autoriza acciones. Lo que menciona a terceros o sale de
        correos y tareas espera tu aprobación.
      </p>
      {error && <div className="error">{error}</div>}
      {items === null && !error && <p className="muted">Cargando…</p>}

      {pending.length > 0 && (
        <section>
          <h3>Por aprobar ({pending.length})</h3>
          {pending.map((m) => (
            <MemoryRow
              key={m.id}
              m={m}
              onApprove={() => act(() => approveMemory(m.id))}
              onDelete={() => act(() => deleteMemory(m.id))}
              onEdit={(t) => act(() => editMemory(m.id, t))}
            />
          ))}
        </section>
      )}

      <section>
        <h3>Recuerdos activos ({active.length})</h3>
        {items !== null && active.length === 0 && (
          <p className="muted">
            Aún no hay recuerdos. Dile, por ejemplo: “recuerda que prefiero…”.
          </p>
        )}
        {active.map((m) => (
          <MemoryRow
            key={m.id}
            m={m}
            onDelete={() => act(() => deleteMemory(m.id))}
            onEdit={(t) => act(() => editMemory(m.id, t))}
          />
        ))}
      </section>
    </div>
  );
}

function MemoryRow({
  m,
  onApprove,
  onDelete,
  onEdit,
}: {
  m: Memory;
  onApprove?: () => void;
  onDelete: () => void;
  onEdit: (texto: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(m.texto);
  return (
    <div
      className={m.estado === "pendiente" ? "memory-row pending" : "memory-row"}
    >
      {editing ? (
        <textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          rows={2}
        />
      ) : (
        <div className="memory-text">{m.texto}</div>
      )}
      <div className="memory-meta muted">
        {TYPE_LABELS[m.tipo] ?? m.tipo} · {SOURCE_LABELS[m.fuente] ?? m.fuente}{" "}
        · {m.actualizado.slice(0, 10)}
        {m.motivo && <span className="memory-reason"> · {m.motivo}</span>}
      </div>
      <div className="memory-actions">
        {editing ? (
          <>
            <button
              className="ok"
              onClick={() => {
                onEdit(draft);
                setEditing(false);
              }}
            >
              Guardar
            </button>
            <button onClick={() => setEditing(false)}>Cancelar</button>
          </>
        ) : (
          <>
            {onApprove && (
              <button className="ok" onClick={onApprove}>
                Aprobar
              </button>
            )}
            <button onClick={() => setEditing(true)}>Editar</button>
            <button className="bad" onClick={onDelete}>
              {onApprove ? "Descartar" : "Borrar"}
            </button>
          </>
        )}
      </div>
    </div>
  );
}
