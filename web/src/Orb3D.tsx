// Orbe del HUD en 3D (rama 3d-hud): mismo lenguaje que el 2D —un solo color por estado,
// mucho negro— pero con volumen. Solo una esfera de vidrio oscuro: borde luminoso (fresnel),
// una luz interior que late y una superficie que fluye despacio (ruido en dos escalas) y se
// agita con la voz. Sin órbitas, partículas ni postproceso. Sin WebGL, vuelve el orbe 2D.
import { useEffect, useRef, useState, type ReactNode } from "react";
import * as THREE from "three";
import type { VoiceState } from "./Dictation";

const COLORS: Record<VoiceState, string> = {
  idle: "#5fd4ff",
  listening: "#7cf0c4",
  transcribing: "#ffb547",
  thinking: "#ffb547",
  speaking: "#5fd4ff",
};
// Por estado: velocidad del flujo, amplitud de base de la superficie y ritmo del latido.
const PACE: Record<VoiceState, { flow: number; amp: number; beat: number }> = {
  idle: { flow: 0.35, amp: 0.035, beat: 0.9 },
  listening: { flow: 0.7, amp: 0.045, beat: 1.4 },
  transcribing: { flow: 1.4, amp: 0.05, beat: 2.6 },
  thinking: { flow: 1.4, amp: 0.05, beat: 2.6 },
  speaking: { flow: 0.8, amp: 0.04, beat: 1.2 },
};

// Ruido simplex 3D (Ashima Arts, MIT), compacto.
const NOISE = /* glsl */ `
vec3 mod289(vec3 x){return x-floor(x*(1.0/289.0))*289.0;}
vec4 mod289(vec4 x){return x-floor(x*(1.0/289.0))*289.0;}
vec4 permute(vec4 x){return mod289(((x*34.0)+1.0)*x);}
vec4 taylorInvSqrt(vec4 r){return 1.79284291400159-0.85373472095314*r;}
float snoise(vec3 v){
  const vec2 C=vec2(1.0/6.0,1.0/3.0); const vec4 D=vec4(0.0,0.5,1.0,2.0);
  vec3 i=floor(v+dot(v,C.yyy)); vec3 x0=v-i+dot(i,C.xxx);
  vec3 g=step(x0.yzx,x0.xyz); vec3 l=1.0-g; vec3 i1=min(g.xyz,l.zxy); vec3 i2=max(g.xyz,l.zxy);
  vec3 x1=x0-i1+C.xxx; vec3 x2=x0-i2+C.yyy; vec3 x3=x0-D.yyy;
  i=mod289(i);
  vec4 p=permute(permute(permute(i.z+vec4(0.0,i1.z,i2.z,1.0))+i.y+vec4(0.0,i1.y,i2.y,1.0))+i.x+vec4(0.0,i1.x,i2.x,1.0));
  float n_=0.142857142857; vec3 ns=n_*D.wyz-D.xzx;
  vec4 j=p-49.0*floor(p*ns.z*ns.z); vec4 x_=floor(j*ns.z); vec4 y_=floor(j-7.0*x_);
  vec4 x=x_*ns.x+ns.yyyy; vec4 y=y_*ns.x+ns.yyyy; vec4 h=1.0-abs(x)-abs(y);
  vec4 b0=vec4(x.xy,y.xy); vec4 b1=vec4(x.zw,y.zw);
  vec4 s0=floor(b0)*2.0+1.0; vec4 s1=floor(b1)*2.0+1.0; vec4 sh=-step(h,vec4(0.0));
  vec4 a0=b0.xzyw+s0.xzyw*sh.xxyy; vec4 a1=b1.xzyw+s1.xzyw*sh.zzww;
  vec3 p0=vec3(a0.xy,h.x); vec3 p1=vec3(a0.zw,h.y); vec3 p2=vec3(a1.xy,h.z); vec3 p3=vec3(a1.zw,h.w);
  vec4 norm=taylorInvSqrt(vec4(dot(p0,p0),dot(p1,p1),dot(p2,p2),dot(p3,p3)));
  p0*=norm.x; p1*=norm.y; p2*=norm.z; p3*=norm.w;
  vec4 m=max(0.6-vec4(dot(x0,x0),dot(x1,x1),dot(x2,x2),dot(x3,x3)),0.0); m=m*m;
  return 42.0*dot(m*m,vec4(dot(p0,x0),dot(p1,x1),dot(p2,x2),dot(p3,x3)));
}`;

const CORE_VERTEX = /* glsl */ `
uniform float uTime; uniform float uAmp; uniform float uVoice;
varying vec3 vNormal; varying vec3 vView; varying float vFlow;
${NOISE}
void main(){
  // Dos escalas: ondas amplias y lentas (la "respiración") y detalle fino que trae la voz.
  vec3 q = normal + vec3(0.0, uTime * 0.12, uTime * 0.08);
  float broad = snoise(q * 0.9);
  float fine = snoise(normal * 2.6 + vec3(uTime * 0.5));
  float d = broad * uAmp + fine * uVoice * 0.12;
  vec3 pos = position + normal * d;
  vFlow = snoise(normal * 1.7 - vec3(uTime * 0.18)) * 0.5 + 0.5;
  vec4 mv = modelViewMatrix * vec4(pos, 1.0);
  vNormal = normalize(normalMatrix * normalize(normal + vec3(broad, fine, -broad) * (uAmp + uVoice * 0.1) * 1.5));
  vView = normalize(-mv.xyz);
  gl_Position = projectionMatrix * mv;
}`;

// Vidrio oscuro: borde luminoso, corrientes tenues de luz que recorren la superficie y un
// toque más claro en el filo (sin cambiar de color).
const CORE_FRAGMENT = /* glsl */ `
uniform vec3 uColor; uniform float uGlow;
varying vec3 vNormal; varying vec3 vView; varying float vFlow;
void main(){
  float facing = max(dot(vNormal, vView), 0.0);
  float rim = pow(1.0 - facing, 2.4);
  float streams = smoothstep(0.55, 0.95, vFlow) * (0.10 + uGlow * 0.25) * (1.0 - rim);
  vec3 c = uColor * (0.035 + rim * (0.85 + uGlow) + streams);
  c += vec3(1.0) * pow(rim, 6.0) * 0.18; // filo casi blanco, muy fino
  gl_FragColor = vec4(c, 0.4 + rim * 0.6);
}`;

// Luz interior: se ve a través del vidrio, más intensa al centro; late con el estado.
const HEART_FRAGMENT = /* glsl */ `
uniform vec3 uColor; uniform float uPulse;
varying vec3 vNormal; varying vec3 vView;
void main(){
  float facing = max(dot(vNormal, vView), 0.0);
  float glow = pow(facing, 3.0) * uPulse;
  gl_FragColor = vec4(uColor * glow, glow);
}`;

const HEART_VERTEX = /* glsl */ `
varying vec3 vNormal; varying vec3 vView;
void main(){
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  vNormal = normalize(normalMatrix * normal);
  vView = normalize(-mv.xyz);
  gl_Position = projectionMatrix * mv;
}`;

export default function Orb3D({
  state,
  level,
  fallback,
}: {
  state: VoiceState;
  level: () => number; // 0–1, ya suavizado
  fallback: ReactNode;
}) {
  const host = useRef<HTMLDivElement | null>(null);
  const stateRef = useRef(state);
  stateRef.current = state;
  const levelRef = useRef(level);
  levelRef.current = level;
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const el = host.current;
    if (!el) return;
    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "low-power" });
    } catch {
      setFailed(true);
      return;
    }
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.setClearColor(0x000000, 0);
    el.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(30, 1, 0.1, 50);
    camera.position.set(0, 0, 5.6);

    const color = new THREE.Color(COLORS[stateRef.current]);
    const target = new THREE.Color();

    const coreMat = new THREE.ShaderMaterial({
      uniforms: {
        uTime: { value: 0 },
        uAmp: { value: PACE.idle.amp },
        uVoice: { value: 0 },
        uColor: { value: color.clone() },
        uGlow: { value: 0 },
      },
      vertexShader: CORE_VERTEX,
      fragmentShader: CORE_FRAGMENT,
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
    });
    const core = new THREE.Mesh(new THREE.IcosahedronGeometry(1, 96), coreMat);

    const heartMat = new THREE.ShaderMaterial({
      uniforms: { uColor: { value: color.clone() }, uPulse: { value: 0.3 } },
      vertexShader: HEART_VERTEX,
      fragmentShader: HEART_FRAGMENT,
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
    });
    const heart = new THREE.Mesh(new THREE.IcosahedronGeometry(0.62, 24), heartMat);
    heart.renderOrder = 0;
    core.renderOrder = 1;
    scene.add(heart, core);

    const resize = () => {
      const size = Math.max(1, Math.min(el.clientWidth, el.clientHeight));
      renderer.setSize(size, size, false);
      renderer.domElement.style.width = "100%";
      renderer.domElement.style.height = "100%";
    };
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(el);

    const clock = new THREE.Clock();
    let flow = PACE.idle.flow;
    let amp = PACE.idle.amp;
    let beat = PACE.idle.beat;
    let phase = 0; // latido acumulado: cambiar de ritmo no produce saltos
    let time = 0;
    let lvl = 0;
    let frame = 0;
    const tick = () => {
      const dt = Math.min(clock.getDelta(), 0.05);
      const s = stateRef.current;
      const pace = PACE[s];
      const k = 1 - Math.exp(-dt * 2.5);
      flow += (pace.flow - flow) * k;
      amp += (pace.amp - amp) * k;
      beat += (pace.beat - beat) * k;
      target.set(COLORS[s]);
      color.lerp(target, k);
      lvl += (Math.min(1, Math.max(0, levelRef.current())) - lvl) * (1 - Math.exp(-dt * 14));
      const motion = still ? 0 : 1;
      time += dt * flow * motion;
      phase += dt * beat * motion;
      // Latido suave y asimétrico (sube rápido, baja lento), no un seno plano.
      const pulse = Math.pow((Math.sin(phase * Math.PI) + 1) / 2, 3);

      coreMat.uniforms.uTime.value = time;
      coreMat.uniforms.uAmp.value = amp * motion * (1 + pulse * 0.25);
      // Siempre "habla" un poco: un murmullo irregular (senos de frecuencias no múltiplos)
      // mueve el detalle fino como cuando hay voz, pero sutil. La voz real lo supera.
      const murmur =
        0.09 +
        0.05 * Math.sin(phase * 2.1) * Math.sin(phase * 0.73 + 1.1) +
        0.04 * Math.sin(phase * 3.37 + 0.4);
      coreMat.uniforms.uVoice.value = Math.max(lvl, murmur) * motion;
      coreMat.uniforms.uGlow.value = lvl * 1.3 + pulse * 0.2;
      (coreMat.uniforms.uColor.value as THREE.Color).copy(color);
      (heartMat.uniforms.uColor.value as THREE.Color).copy(color);
      heartMat.uniforms.uPulse.value = 0.16 + pulse * 0.14 + lvl * 0.5;
      const scale = 1 + lvl * 0.05 + pulse * 0.012;
      core.scale.setScalar(scale);
      heart.scale.setScalar(scale * (1 + lvl * 0.15));
      core.rotation.y += dt * 0.08 * motion; // giro lentísimo: el reflejo del borde se mueve

      renderer.render(scene, camera);
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);

    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      scene.traverse((o) => {
        const m = o as THREE.Mesh;
        m.geometry?.dispose();
        const mat = m.material as THREE.Material | THREE.Material[] | undefined;
        if (Array.isArray(mat)) mat.forEach((x) => x.dispose());
        else mat?.dispose();
      });
      renderer.dispose();
      renderer.domElement.remove();
    };
  }, []);

  if (failed) return <>{fallback}</>;
  return <div ref={host} className="orb3d" aria-hidden="true" />;
}
