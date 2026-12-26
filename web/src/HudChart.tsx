// Ventana flotante del HUD con los gráficos que pide el usuario (spec 10.2). No es una ventana
// del navegador ni del sistema: es un objeto de la escena three.js, proyectado desde el orbe.
// El gráfico es el PNG del sandbox; el sombreador le invierte la claridad (sin cambiar los
// tonos) para que el fondo blanco no rompa el HUD. Se arrastra, la rueda cambia el tamaño y el
// doble clic la amplía. Sin WebGL se muestra la misma imagen en un panel normal.
import { useEffect, useRef, useState, type MutableRefObject } from "react";
import * as THREE from "three";
import { fetchFileBlob, type GeneratedFile } from "./api";

const ACCENT = "#5fd4ff";
const INK = "#cfe9f5";
const DIM = "#6f8da0";
const BAR = 38; // alto de la barra de título, en px
const PAD = 14;
const FOV = 35;
const BUTTON = 32;

type Action = "prev" | "next" | "zoom" | "close";
type Api = { load: (url: string) => void; close: () => void; zoom: () => void };

const CHART_VERTEX = /* glsl */ `
varying vec2 vUv;
void main(){ vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`;

// `uInvert`: 1 para gráficos de fondo claro (lo normal), 0 si ya vienen oscuros.
const CHART_FRAGMENT = /* glsl */ `
uniform sampler2D uMap; uniform float uReveal; uniform float uInvert; uniform float uOpacity;
uniform vec3 uAccent;
varying vec2 vUv;
void main(){
  float y = 1.0 - vUv.y;
  if (y > uReveal) discard;
  vec4 t = texture2D(uMap, vUv);
  vec3 c = mix(vec3(uInvert), t.rgb, t.a);
  float hi = max(c.r, max(c.g, c.b));
  float lo = min(c.r, min(c.g, c.b));
  // Claridad invertida (HSL) con el mismo tono: blanco -> negro, azul oscuro -> azul claro.
  c += uInvert * (1.0 - hi - lo);
  c = mix(vec3(0.81, 0.91, 0.96) * c, c, clamp((hi - lo) * 4.0, 0.0, 1.0));
  float edge = smoothstep(0.05, 0.0, uReveal - y) * step(uReveal, 0.999);
  c += uAccent * edge * 0.8;
  float a = clamp(max(c.r, max(c.g, c.b)) * 1.15, 0.0, 1.0);
  gl_FragColor = vec4(c / max(a, 0.001), a * uOpacity);
}`;

const ease = (t: number) => 1 - Math.pow(1 - t, 3);
const clamp = (v: number, lo: number, hi: number) =>
  Math.min(Math.max(v, lo), Math.max(lo, hi));
const label = (f: GeneratedFile) => f.titulo || f.nombre;

// ¿La imagen ya es oscura? Se miran las cuatro esquinas (el fondo de la figura).
function isDark(img: HTMLImageElement): boolean {
  const c = document.createElement("canvas");
  c.width = c.height = 16;
  const g = c.getContext("2d", { willReadFrequently: true });
  if (!g) return false;
  g.fillStyle = "#fff";
  g.fillRect(0, 0, 16, 16);
  g.drawImage(img, 0, 0, 16, 16);
  let sum = 0;
  for (const [x, y] of [[0, 0], [15, 0], [0, 15], [15, 15]]) {
    const d = g.getImageData(x, y, 1, 1).data;
    sum += (d[0] + d[1] + d[2]) / 3;
  }
  return sum / 4 < 90;
}

export default function HudChart({
  files,
  open,
  interactive,
  pointer,
  origin,
  onClose,
  onClosed,
}: {
  files: GeneratedFile[];
  open: boolean; // en false se cierra con animación y al final avisa con onClosed
  interactive: boolean; // false cuando otra vista del HUD la tapa
  pointer: MutableRefObject<{ x: number; y: number }>;
  origin: () => DOMRect | null; // el orbe, de donde sale la proyección
  onClose: () => void;
  onClosed: () => void;
}) {
  const host = useRef<HTMLDivElement | null>(null);
  const api = useRef<Api | null>(null);
  const [index, setIndex] = useState(files.length - 1);
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState(false);
  const [flat, setFlat] = useState(false); // sin WebGL

  // Un gráfico nuevo (o corregido) pasa al frente.
  const ids = files.map((f) => f.id).join("|");
  useEffect(() => setIndex(files.length - 1), [ids, files.length]);
  const at = Math.min(index, files.length - 1);
  const file = files[at];
  const step = (d: number) => setIndex((at + d + files.length) % files.length);

  const live = useRef({ file, at, count: files.length, interactive, origin, onClose, onClosed, step, error });
  live.current = { file, at, count: files.length, interactive, origin, onClose, onClosed, step, error };

  useEffect(() => {
    let alive = true;
    let created: string | null = null;
    setUrl(null);
    setError(false);
    fetchFileBlob(file.id)
      .then((u) => {
        created = u;
        if (alive) setUrl(u);
        else URL.revokeObjectURL(u);
      })
      .catch(() => alive && setError(true));
    return () => {
      alive = false;
      if (created) URL.revokeObjectURL(created);
    };
  }, [file.id]);

  useEffect(() => {
    if (url) api.current?.load(url);
  }, [url]);

  useEffect(() => {
    if (open) return;
    if (api.current) api.current.close();
    else live.current.onClosed();
  }, [open]);

  useEffect(() => {
    const el = host.current;
    if (!el) return;
    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "low-power" });
    } catch {
      setFlat(true);
      return;
    }
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const dpr = Math.min(window.devicePixelRatio, 2);
    renderer.setPixelRatio(dpr);
    renderer.setClearColor(0x000000, 0);
    el.appendChild(renderer.domElement);
    const canvas = renderer.domElement;

    // En z = 0 una unidad de la escena es un píxel, con el origen en el centro de la pantalla.
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(FOV, 1, 10, 10000);
    let W = 1;
    let H = 1;

    const win = new THREE.Group();
    scene.add(win);
    const unit = new THREE.PlaneGeometry(1, 1);
    const back = new THREE.Mesh(
      unit,
      new THREE.MeshBasicMaterial({ color: "#06141f", transparent: true, opacity: 0.97, depthWrite: false }),
    );
    const chartMat = new THREE.ShaderMaterial({
      uniforms: {
        uMap: { value: null as THREE.Texture | null },
        uReveal: { value: 0 },
        uInvert: { value: 1 },
        uOpacity: { value: 1 },
        uAccent: { value: new THREE.Color(ACCENT).convertLinearToSRGB() },
      },
      vertexShader: CHART_VERTEX,
      fragmentShader: CHART_FRAGMENT,
      transparent: true,
      depthWrite: false,
    });
    const chart = new THREE.Mesh(unit, chartMat);
    chart.position.z = 6; // el gráfico flota un poco por delante del marco
    chart.visible = false;

    // Marco, esquinas, título y botones: un lienzo 2D como textura, nítido a cualquier tamaño.
    const paper = document.createElement("canvas");
    const pen = paper.getContext("2d");
    const newPaperMap = () => {
      const t = new THREE.CanvasTexture(paper);
      t.colorSpace = THREE.SRGBColorSpace;
      t.generateMipmaps = false;
      t.minFilter = THREE.LinearFilter;
      return t;
    };
    let paperMap = newPaperMap();
    const frameMat = new THREE.MeshBasicMaterial({ map: paperMap, transparent: true, depthWrite: false });
    const frame = new THREE.Mesh(unit, frameMat);
    frame.position.z = 10;
    back.renderOrder = 1;
    chart.renderOrder = 2;
    frame.renderOrder = 3;
    win.add(back, chart, frame);

    // Haz de proyección del orbe a las esquinas de la ventana.
    const beamGeo = new THREE.BufferGeometry();
    const beamPos = new Float32Array(4 * 3 * 3);
    const beamCol = new Float32Array(4 * 3 * 4);
    const accent = new THREE.Color(ACCENT);
    for (let i = 0; i < 12; i++)
      beamCol.set([accent.r, accent.g, accent.b, i % 3 === 0 ? 1 : 0.12], i * 4);
    beamGeo.setAttribute("position", new THREE.BufferAttribute(beamPos, 3));
    beamGeo.setAttribute("color", new THREE.BufferAttribute(beamCol, 4));
    const beamMat = new THREE.MeshBasicMaterial({
      vertexColors: true,
      transparent: true,
      opacity: 0,
      depthWrite: false,
      side: THREE.DoubleSide,
      blending: THREE.AdditiveBlending,
    });
    const beam = new THREE.Mesh(beamGeo, beamMat);
    beam.frustumCulled = false;
    beam.renderOrder = 0;
    scene.add(beam);

    let aspect = 1.6; // del gráfico; se ajusta al cargar
    let user = 1; // tamaño elegido con la rueda
    let big = false; // ampliada al centro
    let moved: { x: number; y: number } | null = null; // posición elegida al arrastrar
    let size = { w: 400, h: 300 };
    const pos = new THREE.Vector2();
    let hover: Action | null = null;
    let painted = "";
    let shown = 0; // 0 cerrada, 1 abierta
    let reveal = 0;
    let closing = false;
    let ended = false;
    let texture: THREE.Texture | null = null;

    const orbCenter = () => {
      const o = live.current.origin();
      if (!o) return { x: 0, y: H * 0.15, left: W * 0.4 };
      return { x: o.left + o.width / 2 - W / 2, y: H / 2 - (o.top + o.height / 2), left: o.left };
    };

    // Sitio y tamaño: a la izquierda del orbe, que queda libre para seguir hablando; ampliada
    // o en pantallas angostas, al centro.
    const layout = () => {
      const narrow = W < 900;
      const free = Math.max(320, orbCenter().left - 40);
      const maxW = big ? W * 0.86 : narrow ? W - 24 : Math.min(free, 760);
      const maxH = big ? H * 0.84 : H * (narrow ? 0.6 : 0.66);
      const fit = Math.min(maxW - PAD * 2, (maxH - BAR - PAD * 2) * aspect) * (big ? 1 : user);
      const cw = Math.max(240, Math.min(fit, W - 24 - PAD * 2, (H - 24 - BAR - PAD * 2) * aspect));
      const w = cw + PAD * 2;
      const h = cw / aspect + BAR + PAD * 2;
      const home = big || narrow ? { x: 0, y: 0 } : { x: 24 + maxW / 2 - W / 2, y: -8 };
      const p = !big && moved ? moved : home;
      const x = clamp(p.x, -W / 2 + w / 2 + 8, W / 2 - w / 2 - 8);
      const y = clamp(p.y, -H / 2 + h / 2 + 8, H / 2 - h / 2 - 8);
      return { w, h, cw, ch: cw / aspect, x, y };
    };

    const actions = (): Action[] =>
      live.current.count > 1 ? ["prev", "next", "zoom", "close"] : ["zoom", "close"];

    const paint = (w: number, h: number) => {
      const { file: f, at: i, count, error: bad } = live.current;
      const note = bad ? "Gráfico no disponible" : texture ? "" : "Cargando gráfico…";
      const key = [Math.round(w), Math.round(h), f.id, i, count, hover, big, note].join("|");
      if (key === painted || !pen) return;
      painted = key;
      const pw = Math.ceil(w * dpr);
      const ph = Math.ceil(h * dpr);
      if (paper.width !== pw || paper.height !== ph) {
        paper.width = pw;
        paper.height = ph;
        // Una textura no puede cambiar de tamaño: se crea otra.
        paperMap.dispose();
        paperMap = newPaperMap();
        frameMat.map = paperMap;
      }
      const g = pen;
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.clearRect(0, 0, w, h);
      g.strokeStyle = "rgba(95, 212, 255, 0.4)";
      g.lineWidth = 1;
      g.strokeRect(0.5, 0.5, w - 1, h - 1);
      g.fillStyle = "rgba(95, 212, 255, 0.07)";
      g.fillRect(1, 1, w - 2, BAR - 1);
      g.beginPath();
      g.moveTo(1, BAR + 0.5);
      g.lineTo(w - 1, BAR + 0.5);
      g.strokeStyle = "rgba(95, 212, 255, 0.22)";
      g.stroke();
      g.strokeStyle = ACCENT;
      g.lineWidth = 2;
      for (const [cx, cy, dx, dy] of [[1, 1, 1, 1], [w - 1, 1, -1, 1], [1, h - 1, 1, -1], [w - 1, h - 1, -1, -1]]) {
        g.beginPath();
        g.moveTo(cx + dx * 16, cy);
        g.lineTo(cx, cy);
        g.lineTo(cx, cy + dy * 16);
        g.stroke();
      }
      const list = actions();
      const text = count > 1 ? `${label(f)}  ·  ${i + 1}/${count}` : label(f);
      const room = w - 28 - list.length * BUTTON;
      g.font = "600 12px ui-sans-serif, system-ui, sans-serif";
      g.textBaseline = "middle";
      g.textAlign = "left";
      g.fillStyle = INK;
      let cut = text;
      while (cut.length > 1 && g.measureText(cut + "…").width > room) cut = cut.slice(0, -1);
      g.fillText(g.measureText(text).width > room ? cut + "…" : text, 14, BAR / 2 + 1);
      list.forEach((a, n) => {
        const cx = w - (list.length - n) * BUTTON + BUTTON / 2 - 4;
        const cy = BAR / 2;
        g.strokeStyle = hover === a ? ACCENT : DIM;
        g.lineWidth = 1.6;
        g.beginPath();
        if (a === "close") {
          g.moveTo(cx - 5, cy - 5);
          g.lineTo(cx + 5, cy + 5);
          g.moveTo(cx + 5, cy - 5);
          g.lineTo(cx - 5, cy + 5);
        } else if (a === "zoom") {
          const s = big ? 3.5 : 5.5;
          g.rect(cx - s, cy - s, s * 2, s * 2);
        } else {
          const s = a === "prev" ? 1 : -1;
          g.moveTo(cx + 3 * s, cy - 6);
          g.lineTo(cx - 3 * s, cy);
          g.lineTo(cx + 3 * s, cy + 6);
        }
        g.stroke();
      });
      if (note) {
        g.fillStyle = DIM;
        g.textAlign = "center";
        g.fillText(note, w / 2, (h + BAR) / 2);
      }
      paperMap.needsUpdate = true;
    };

    const act = (a: Action) => {
      if (a === "close") live.current.onClose();
      else if (a === "zoom") big = !big;
      else live.current.step(a === "next" ? 1 : -1);
    };

    // --- puntero: rayo contra la ventana; fuera de ella, los clics siguen a los paneles ---
    const ray = new THREE.Raycaster();
    const ndc = new THREE.Vector2();
    const aim = (e: MouseEvent) => {
      ndc.set((e.clientX / W) * 2 - 1, 1 - (e.clientY / H) * 2);
      ray.setFromCamera(ndc, camera);
    };
    const hit = (e: MouseEvent): { action: Action | null } | null => {
      if (!live.current.interactive || closing || shown < 0.6) return null;
      // Los botones de teclado (DOM) van por encima de la ventana.
      if ((e.target as Element | null)?.closest?.(".hud-chart-keys")) return null;
      aim(e);
      const uv = ray.intersectObject(back)[0]?.uv;
      if (!uv) return null;
      const fromRight = (1 - uv.x) * size.w - 4;
      const list = actions();
      const n = list.length - 1 - Math.floor(fromRight / BUTTON);
      const onBar = (1 - uv.y) * size.h < BAR;
      return { action: onBar && fromRight >= 0 && n >= 0 ? list[n] : null };
    };
    const ground = new THREE.Plane(new THREE.Vector3(0, 0, 1), 0);
    const onPlane = (e: MouseEvent) => {
      aim(e);
      const p = new THREE.Vector3();
      return ray.ray.intersectPlane(ground, p) ? p : null;
    };
    const swallow = (e: Event) => {
      e.preventDefault();
      e.stopPropagation();
    };
    let drag: { dx: number; dy: number } | null = null;
    let took = false; // el gesto empezó en la ventana: su clic no llega a los paneles
    const onMove = (e: PointerEvent) => {
      if (drag) {
        const p = onPlane(e);
        if (p) moved = { x: p.x - drag.dx, y: p.y - drag.dy };
        swallow(e);
        return;
      }
      const h = hit(e);
      hover = h?.action ?? null;
      // El lienzo solo recibe el puntero cuando está sobre la ventana.
      canvas.style.pointerEvents = h ? "auto" : "none";
      canvas.style.cursor = hover ? "pointer" : big ? "default" : "grab";
    };
    const onDown = (e: PointerEvent) => {
      const h = hit(e);
      took = !!h;
      if (!h || e.button !== 0) return;
      swallow(e);
      if (h.action) return;
      const p = onPlane(e);
      if (!p || big) return;
      drag = { dx: p.x - pos.x, dy: p.y - pos.y };
      canvas.style.cursor = "grabbing";
    };
    const onUp = () => {
      drag = null;
    };
    const onClick = (e: MouseEvent) => {
      if (!took || e.detail === 0) return; // detail 0: teclado
      took = false;
      swallow(e);
      const h = hit(e);
      if (h?.action) act(h.action);
    };
    const onDouble = (e: MouseEvent) => {
      const h = hit(e);
      if (!h) return;
      swallow(e);
      if (!h.action) act("zoom");
    };
    const onWheel = (e: WheelEvent) => {
      if (!hit(e)) return;
      swallow(e);
      if (!big) user = clamp(user * Math.exp(-e.deltaY * 0.0012), 0.5, 2.2);
    };
    window.addEventListener("pointermove", onMove, true);
    window.addEventListener("pointerdown", onDown, true);
    window.addEventListener("pointerup", onUp, true);
    window.addEventListener("pointercancel", onUp, true);
    window.addEventListener("click", onClick, true);
    window.addEventListener("dblclick", onDouble, true);
    window.addEventListener("wheel", onWheel, { capture: true, passive: false });

    let disposed = false;
    let request = 0;
    api.current = {
      load: (src) => {
        const mine = ++request;
        const img = new Image();
        img.onload = () => {
          if (disposed || mine !== request) return;
          const next = new THREE.Texture(img);
          next.colorSpace = THREE.NoColorSpace; // el sombreador trabaja en sRGB directo
          next.anisotropy = renderer.capabilities.getMaxAnisotropy();
          next.needsUpdate = true;
          texture?.dispose();
          texture = next;
          chartMat.uniforms.uMap.value = next;
          chartMat.uniforms.uInvert.value = isDark(img) ? 0 : 1;
          aspect = clamp(img.naturalWidth / Math.max(1, img.naturalHeight), 0.4, 4);
          reveal = still ? 1 : 0;
        };
        img.onerror = () => mine === request && setError(true);
        img.src = src;
      },
      close: () => {
        closing = true;
        canvas.style.pointerEvents = "none";
      },
      zoom: () => act("zoom"),
    };

    const resize = () => {
      W = Math.max(1, el.clientWidth);
      H = Math.max(1, el.clientHeight);
      renderer.setSize(W, H, false);
      canvas.style.width = "100%";
      canvas.style.height = "100%";
      camera.aspect = W / H;
      camera.position.z = H / 2 / Math.tan((FOV * Math.PI) / 360);
      camera.updateProjectionMatrix();
    };
    resize();
    const first = layout();
    pos.set(first.x, first.y);
    size = { w: first.w, h: first.h };
    const observer = new ResizeObserver(resize);
    observer.observe(el);

    const corner = new THREE.Vector3();
    let last = performance.now();
    let time = 0;
    let frameId = 0;
    const tick = (now: number) => {
      const dt = Math.min((now - last) / 1000, 0.05);
      last = now;
      time += dt;
      shown = still ? (closing ? 0 : 1) : clamp(shown + (closing ? -dt / 0.35 : dt / 0.7), 0, 1);
      if (closing && shown === 0) {
        if (!ended) {
          ended = true;
          live.current.onClosed();
        }
        return;
      }
      if (shown > 0.75) reveal = Math.min(1, reveal + dt / 0.8);

      const goal = layout();
      const k = still ? 1 : 1 - Math.exp(-dt * 12);
      const follow = drag ? 1 : k;
      pos.x += (goal.x - pos.x) * follow;
      pos.y += (goal.y - pos.y) * follow;
      size.w += (goal.w - size.w) * k;
      size.h += (goal.h - size.h) * k;
      if (Math.abs(goal.w - size.w) < 0.5 && Math.abs(goal.h - size.h) < 0.5)
        size = { w: goal.w, h: goal.h };

      // Sale del orbe como una línea de luz, se abre en alto y luego aparece el gráfico.
      const travel = ease(clamp(shown / 0.65, 0, 1));
      const unfold = ease(clamp((shown - 0.35) / 0.65, 0, 1));
      const from = orbCenter();
      const { x: mx, y: my } = still ? { x: 0, y: 0 } : pointer.current;
      const bob = still || drag ? 0 : Math.sin(time * 0.9) * 4;
      win.position.set(
        from.x + (pos.x - from.x) * travel + (still ? 0 : mx * 8),
        from.y + (pos.y - from.y) * travel + bob * travel,
        (1 - travel) * -400,
      );
      const lean = big || still ? 0 : clamp(-pos.x / W, -0.5, 0.5) * 0.22;
      win.rotation.set(my * 0.03, lean + mx * 0.05, 0);
      win.scale.set(0.08 + 0.92 * travel, Math.max(0.006, unfold), 1);

      back.scale.set(size.w, size.h, 1);
      frame.scale.set(size.w, size.h, 1);
      chart.scale.set(size.w - PAD * 2, size.h - BAR - PAD * 2, 1);
      chart.position.y = -BAR / 2;
      chart.visible = !!texture && !live.current.error;
      chartMat.uniforms.uReveal.value = ease(reveal);
      chartMat.uniforms.uOpacity.value = unfold;
      paint(size.w, size.h);
      win.updateMatrixWorld(true);

      // Haz: fuerte al abrir y cerrar; tenue mientras la ventana está abierta.
      const pts = [[-0.5, 0.5], [0.5, 0.5], [0.5, -0.5], [-0.5, -0.5]].map(([cx, cy]) =>
        corner.set(cx * size.w, cy * size.h, 0).applyMatrix4(win.matrixWorld).toArray(),
      );
      for (let i = 0; i < 4; i++) {
        beamPos.set([from.x, from.y, -2], i * 9);
        beamPos.set(pts[i], i * 9 + 3);
        beamPos.set(pts[(i + 1) % 4], i * 9 + 6);
      }
      beamGeo.attributes.position.needsUpdate = true;
      beamMat.opacity = big ? 0 : 0.035 + 0.22 * Math.sin(Math.PI * Math.min(1, shown));

      renderer.render(scene, camera);
      frameId = requestAnimationFrame(tick);
    };
    frameId = requestAnimationFrame(tick);

    return () => {
      disposed = true;
      api.current = null;
      cancelAnimationFrame(frameId);
      observer.disconnect();
      window.removeEventListener("pointermove", onMove, true);
      window.removeEventListener("pointerdown", onDown, true);
      window.removeEventListener("pointerup", onUp, true);
      window.removeEventListener("pointercancel", onUp, true);
      window.removeEventListener("click", onClick, true);
      window.removeEventListener("dblclick", onDouble, true);
      window.removeEventListener("wheel", onWheel, true);
      texture?.dispose();
      paperMap.dispose();
      unit.dispose();
      beamGeo.dispose();
      for (const m of [back.material, chartMat, frameMat, beamMat]) m.dispose();
      renderer.dispose();
      canvas.remove();
    };
  }, [pointer]);

  if (flat)
    return (
      <figure className="hud-chart-flat">
        <header>
          <span>{label(file)}</span>
          {files.length > 1 && (
            <button className="hud-mini" onClick={() => step(1)}>
              Siguiente
            </button>
          )}
          <button className="hud-mini" onClick={onClose}>
            Cerrar
          </button>
        </header>
        {url && <img src={url} alt={label(file)} />}
        {error && <p className="hud-muted">Gráfico no disponible.</p>}
      </figure>
    );
  return (
    <div role="group" aria-label={`Gráfico: ${label(file)}`}>
      <div ref={host} className="hud-chart" aria-hidden="true" />
      {/* Los mismos controles para teclado y lector de pantalla: visibles al enfocarlos. */}
      <div className="hud-chart-keys">
        {files.length > 1 && (
          <>
            <button onClick={() => step(-1)}>Gráfico anterior</button>
            <button onClick={() => step(1)}>Gráfico siguiente</button>
          </>
        )}
        <button onClick={() => api.current?.zoom()}>Cambiar tamaño del gráfico</button>
        <button onClick={onClose}>Cerrar gráfico</button>
      </div>
    </div>
  );
}
