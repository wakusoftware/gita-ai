// Respuesta hablada (spec 8.2): el backend resume en dos o tres frases genéricas, sin nombres
// ni cifras, y las sintetiza por la Realtime API. Llega PCM de 16 bits mono a 24 kHz en trozos;
// se reproduce a medida que llega para que el primer audio suene cuanto antes.
import { TOKEN } from "./api";

export type Playback = {
  done: Promise<void>;
  stop: () => void;
  text: Promise<string>;
  level: () => number; // volumen de la voz (0–1), para el orbe del HUD
};

export const speak = (threadId: string): Playback =>
  playFrom("/api/voice/speak", { thread_id: threadId });

// «Escúchalo» (9.1): el briefing en voz, solo con conteos y sin nombres (armado sin modelo).
export const speakBriefing = (): Playback => playFrom("/api/briefing/speak");

function playFrom(path: string, payload?: unknown): Playback {
  const controller = new AbortController();
  const ctx = new AudioContext();
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 512;
  analyser.connect(ctx.destination);
  const wave = new Float32Array(analyser.fftSize);
  const level = () => {
    analyser.getFloatTimeDomainData(wave);
    let sum = 0;
    for (let i = 0; i < wave.length; i++) sum += wave[i] * wave[i];
    return Math.min(1, Math.sqrt(sum / wave.length) * 5);
  };
  let stopped = false;
  let resolveText: (t: string) => void = () => {};
  const text = new Promise<string>((r) => (resolveText = r));

  const stop = () => {
    stopped = true;
    controller.abort();
    void ctx.close().catch(() => {});
  };

  const done = (async () => {
    const r = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Session-Token": TOKEN },
      body: payload === undefined ? undefined : JSON.stringify(payload),
      signal: controller.signal,
    });
    if (!r.ok || !r.body) {
      const detail = await r.json().catch(() => null);
      throw new Error(detail?.detail ?? `La voz falló (${r.status}).`);
    }
    resolveText(decodeURIComponent(r.headers.get("X-Voz-Texto") ?? ""));
    const rate = Number(r.headers.get("X-Voz-Rate") ?? 24000);
    const reader = r.body.getReader();
    let at = ctx.currentTime + 0.05;
    let leftover: Uint8Array | null = null;
    let last: AudioBufferSourceNode | null = null;
    for (;;) {
      const { value, done: end } = await reader.read();
      if (end || stopped) break;
      let bytes = value;
      if (leftover) {
        const joined = new Uint8Array(leftover.length + bytes.length);
        joined.set(leftover);
        joined.set(bytes, leftover.length);
        bytes = joined;
        leftover = null;
      }
      if (bytes.length % 2) {
        leftover = bytes.slice(bytes.length - 1);
        bytes = bytes.slice(0, bytes.length - 1);
      }
      if (!bytes.length) continue;
      const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.length);
      const samples = new Float32Array(bytes.length / 2);
      for (let i = 0; i < samples.length; i++)
        samples[i] = view.getInt16(i * 2, true) / 0x8000;
      const buffer = ctx.createBuffer(1, samples.length, rate);
      buffer.copyToChannel(samples, 0);
      const source = ctx.createBufferSource();
      source.buffer = buffer;
      source.connect(analyser);
      at = Math.max(at, ctx.currentTime);
      source.start(at);
      at += buffer.duration;
      last = source;
    }
    if (last && !stopped)
      await new Promise<void>((res) => (last!.onended = () => res()));
    if (!stopped) void ctx.close().catch(() => {});
  })().catch((e) => {
    if (stopped || (e as Error).name === "AbortError") return;
    throw e;
  });

  return { done, stop, text, level };
}

// Acuse inmediato (8.2): una frase genérica ya sintetizada («Déjame revisar.») que suena al
// terminar de hablar, mientras el asistente consulta. No lleva datos del usuario.
export function playAck(): { stop: () => void } {
  const controller = new AbortController();
  let ctx: AudioContext | null = null;
  void (async () => {
    const r = await fetch("/api/voice/ack", {
      headers: { "X-Session-Token": TOKEN },
      signal: controller.signal,
    });
    if (!r.ok) return;
    const rate = Number(r.headers.get("X-Voz-Rate") ?? 24000);
    const bytes = new Uint8Array(await r.arrayBuffer());
    if (controller.signal.aborted || bytes.length < 2) return;
    const view = new DataView(
      bytes.buffer,
      0,
      bytes.length - (bytes.length % 2),
    );
    const samples = new Float32Array(view.byteLength / 2);
    for (let i = 0; i < samples.length; i++)
      samples[i] = view.getInt16(i * 2, true) / 0x8000;
    ctx = new AudioContext();
    const buffer = ctx.createBuffer(1, samples.length, rate);
    buffer.copyToChannel(samples, 0);
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(ctx.destination);
    source.onended = () => void ctx?.close().catch(() => {});
    source.start();
  })().catch(() => {});
  return {
    stop: () => {
      controller.abort();
      void ctx?.close().catch(() => {});
    },
  };
}
