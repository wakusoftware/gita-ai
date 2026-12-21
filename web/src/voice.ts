// Respuesta hablada (spec 8.2): el backend resume en dos o tres frases genéricas, sin nombres
// ni cifras, y las sintetiza por la Realtime API. Llega PCM de 16 bits mono a 24 kHz en trozos;
// se reproduce a medida que llega para que el primer audio suene cuanto antes.
import { TOKEN } from "./api";

export type Playback = {
  done: Promise<void>;
  stop: () => void;
  text: Promise<string>;
};

export function speak(threadId: string): Playback {
  const controller = new AbortController();
  const ctx = new AudioContext();
  let stopped = false;
  let resolveText: (t: string) => void = () => {};
  const text = new Promise<string>((r) => (resolveText = r));

  const stop = () => {
    stopped = true;
    controller.abort();
    void ctx.close().catch(() => {});
  };

  const done = (async () => {
    const r = await fetch("/api/voice/speak", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Session-Token": TOKEN },
      body: JSON.stringify({ thread_id: threadId }),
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
      source.connect(ctx.destination);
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

  return { done, stop, text };
}
