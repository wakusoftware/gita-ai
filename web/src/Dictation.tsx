// Dictado local (spec 8.3): el navegador graba, convierte a WAV mono de 16 kHz y lo envía a
// /api/transcribe; whisper.cpp lo transcribe en la Mac. El texto se agrega al cuadro del
// chat para revisarlo antes de enviar. El audio no sale de la Mac ni se guarda.
import { useEffect, useRef, useState } from "react";
import { transcribe } from "./api";

const TARGET_RATE = 16_000;
const MAX_SECONDS = 120;

type State = "idle" | "recording" | "transcribing";

export function DictationButton({
  enabled,
  disabled,
  onText,
  onError,
}: {
  enabled: boolean; // el servidor de dictado responde
  disabled: boolean; // el chat está ocupado
  onText: (text: string) => void;
  onError: (message: string) => void;
}) {
  const [state, setState] = useState<State>("idle");
  const [seconds, setSeconds] = useState(0);
  const recorder = useRef<Recorder | null>(null);
  const timer = useRef<number | null>(null);

  const stopTimer = () => {
    if (timer.current !== null) window.clearInterval(timer.current);
    timer.current = null;
  };

  const finish = async () => {
    const rec = recorder.current;
    recorder.current = null;
    stopTimer();
    if (!rec) return;
    setState("transcribing");
    try {
      const wav = await rec.stop();
      const text = await transcribe(wav);
      if (text) onText(text);
      else
        onError(
          "No se entendió el audio. Intenta de nuevo, más cerca del micrófono.",
        );
    } catch (e) {
      onError(e instanceof Error ? e.message : "El dictado falló.");
    } finally {
      setState("idle");
    }
  };

  const start = async () => {
    try {
      recorder.current = await Recorder.open();
    } catch {
      onError(
        "No hay permiso para usar el micrófono (configúralo en el navegador).",
      );
      return;
    }
    setSeconds(0);
    setState("recording");
    const started = Date.now();
    timer.current = window.setInterval(() => {
      const s = Math.floor((Date.now() - started) / 1000);
      setSeconds(s);
      if (s >= MAX_SECONDS) void finish();
    }, 250);
  };

  // Escape cancela la grabación sin transcribir.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && recorder.current) {
        recorder.current.cancel();
        recorder.current = null;
        stopTimer();
        setState("idle");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => () => recorder.current?.cancel(), []);

  const title = !enabled
    ? "Dictado local apagado (asistente whisper start)"
    : state === "recording"
      ? "Detener y transcribir (Esc cancela)"
      : "Dictar (se transcribe en tu Mac)";

  return (
    <button
      type="button"
      className={`dictate ${state}`}
      disabled={!enabled || disabled || state === "transcribing"}
      onClick={() => void (state === "recording" ? finish() : start())}
      title={title}
      aria-label={title}
    >
      {state === "recording" ? (
        <span className="dictate-time">
          <span className="rec-dot" />
          {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}
        </span>
      ) : state === "transcribing" ? (
        <span className="dictate-spin" />
      ) : (
        <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">
          <path d="M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM5 11a7 7 0 0 0 14 0M12 18v3M8 21h8" />
        </svg>
      )}
    </button>
  );
}

// Grabación con Web Audio: se acumulan muestras en float32 y al final se pasa a WAV de 16 kHz.
export class Recorder {
  private chunks: Float32Array[] = [];
  private constructor(
    private ctx: AudioContext,
    private stream: MediaStream,
    private node: ScriptProcessorNode,
    private source: MediaStreamAudioSourceNode,
  ) {}

  static async open(): Promise<Recorder> {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
      },
    });
    const ctx = new AudioContext();
    const source = ctx.createMediaStreamSource(stream);
    const node = ctx.createScriptProcessor(4096, 1, 1);
    const rec = new Recorder(ctx, stream, node, source);
    node.onaudioprocess = (e) =>
      rec.chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
    source.connect(node);
    node.connect(ctx.destination);
    return rec;
  }

  cancel() {
    this.node.disconnect();
    this.source.disconnect();
    this.stream.getTracks().forEach((t) => t.stop());
    void this.ctx.close();
  }

  async stop(): Promise<Blob> {
    const rate = this.ctx.sampleRate;
    this.cancel();
    const length = this.chunks.reduce((n, c) => n + c.length, 0);
    const all = new Float32Array(length);
    let offset = 0;
    for (const c of this.chunks) {
      all.set(c, offset);
      offset += c.length;
    }
    return encodeWav(resample(all, rate, TARGET_RATE), TARGET_RATE);
  }
}

function resample(input: Float32Array, from: number, to: number): Float32Array {
  if (from === to) return input;
  const ratio = from / to;
  const out = new Float32Array(Math.floor(input.length / ratio));
  for (let i = 0; i < out.length; i++) {
    // Promedio de la ventana: filtro sencillo contra el aliasing al bajar la frecuencia.
    const start = Math.floor(i * ratio);
    const end = Math.min(input.length, Math.floor((i + 1) * ratio));
    let sum = 0;
    for (let j = start; j < end; j++) sum += input[j];
    out[i] = sum / Math.max(1, end - start);
  }
  return out;
}

function encodeWav(samples: Float32Array, rate: number): Blob {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const text = (o: number, s: string) =>
    [...s].forEach((ch, i) => view.setUint8(o + i, ch.charCodeAt(0)));
  text(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  text(8, "WAVE");
  text(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  text(36, "data");
  view.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buffer], { type: "audio/wav" });
}

// Voz (spec 8.2): pulsar para hablar. Se transcribe en la Mac, se envía como mensaje y la
// respuesta se escucha resumida (genérica) mientras el detalle queda en pantalla.
export type VoiceState =
  "idle" | "listening" | "transcribing" | "thinking" | "speaking";

export function VoiceButton({
  state,
  enabled,
  disabled,
  onStart,
  onUtterance,
  onStopSpeaking,
  onError,
}: {
  state: VoiceState;
  enabled: boolean;
  disabled: boolean;
  onStart: () => void;
  onUtterance: (text: string) => void;
  onStopSpeaking: () => void;
  onError: (message: string) => void;
}) {
  const recorder = useRef<Recorder | null>(null);

  const finish = async () => {
    const rec = recorder.current;
    recorder.current = null;
    if (!rec) return;
    try {
      const wav = await rec.stop();
      onUtterance(await transcribe(wav));
    } catch (e) {
      onError(e instanceof Error ? e.message : "No se pudo transcribir.");
      onUtterance("");
    }
  };

  const toggle = async () => {
    if (state === "speaking") return onStopSpeaking();
    if (state === "listening") return void finish();
    if (state !== "idle") return;
    try {
      recorder.current = await Recorder.open();
      onStart();
    } catch {
      onError(
        "No hay permiso para usar el micrófono (configúralo en el navegador).",
      );
    }
  };

  // Atajo: Ctrl+Espacio empieza y termina de hablar (o corta la respuesta hablada).
  const toggleRef = useRef(toggle);
  toggleRef.current = toggle;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey && e.code === "Space") {
        e.preventDefault();
        void toggleRef.current();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  useEffect(() => () => recorder.current?.cancel(), []);

  const titles: Record<VoiceState, string> = {
    idle: enabled
      ? "Hablar con el asistente (Ctrl+Espacio)"
      : "Voz no disponible",
    listening: "Escuchando… pulsa para enviar (Ctrl+Espacio)",
    transcribing: "Transcribiendo…",
    thinking: "Pensando…",
    speaking: "Hablando… pulsa para cortar",
  };
  const blocked =
    !enabled ||
    (state === "idle" && disabled) ||
    state === "transcribing" ||
    state === "thinking";

  return (
    <button
      type="button"
      className={`voice-btn ${state}`}
      disabled={blocked}
      onClick={() => void toggle()}
      title={titles[state]}
      aria-label={titles[state]}
    >
      <span className="voice-orb" aria-hidden="true">
        <i />
        <i />
        <i />
      </span>
      <span className="voice-label">
        {state === "idle"
          ? "Voz"
          : state === "listening"
            ? "Escuchando"
            : state === "speaking"
              ? "Cortar"
              : "…"}
      </span>
    </button>
  );
}
