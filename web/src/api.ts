// Cliente de la API del backend. El token de sesión llega inyectado en el HTML.

const metaToken = document
  .querySelector('meta[name="session-token"]')
  ?.getAttribute("content");
const TOKEN =
  metaToken && metaToken !== "__SESSION_TOKEN__"
    ? metaToken
    : (import.meta.env.VITE_SESSION_TOKEN ?? "");

export type ToolTrace = {
  id: string;
  name: string;
  args?: Record<string, unknown>;
  connector?: string | null;
  chars?: number;
  ok?: boolean;
  done: boolean;
};

export type ConnectorStatus = {
  name: string;
  state: "ok" | "error" | "disabled";
  detail: string;
  unclassified: string[];
};

export type Status = {
  assistant: string;
  model: { provider: string; name: string };
  connectors: ConnectorStatus[];
};

export type Thread = { id: string; title: string; created_at: string; updated_at: string };

export type StoredMessage =
  | { role: "user"; text: string }
  | { role: "assistant"; text: string; tools: ToolTrace[] }
  | { role: "tool"; id: string; name: string; chars: number; ok: boolean };

async function get<T>(path: string): Promise<T> {
  const r = await fetch(path, { headers: { "X-Session-Token": TOKEN } });
  if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
  return r.json() as Promise<T>;
}

export const fetchStatus = () => get<Status>("/api/status");
export const fetchThreads = () => get<Thread[]>("/api/threads");
export const fetchThread = (id: string) =>
  get<{ id: string; messages: StoredMessage[] }>(`/api/threads/${encodeURIComponent(id)}`);

export type ChatEvent =
  | { event: "thread"; data: { id: string } }
  | { event: "token"; data: { text: string } }
  | { event: "tool_start"; data: ToolTrace }
  | { event: "tool_end"; data: { id: string; name: string; chars: number; ok: boolean } }
  | { event: "error"; data: { message: string } }
  | { event: "done"; data: Record<string, never> };

// SSE sobre POST: EventSource solo admite GET, así que se lee el flujo a mano.
export async function streamChat(
  message: string,
  threadId: string | null,
  onEvent: (e: ChatEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const r = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Session-Token": TOKEN },
    body: JSON.stringify({ message, thread_id: threadId }),
    signal,
  });
  if (!r.ok || !r.body) throw new Error(`${r.status} ${r.statusText}`);

  const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let sep: number;
    while ((sep = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      const parsed = parseBlock(block);
      if (parsed) onEvent(parsed);
    }
  }
}

function parseBlock(block: string): ChatEvent | null {
  let event = "";
  const data: string[] = [];
  for (const line of block.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  }
  if (!event) return null;
  return { event, data: data.length ? JSON.parse(data.join("\n")) : {} } as ChatEvent;
}
