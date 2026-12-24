// Escenario de fondo del HUD en 3D (rama 3d-hud): la cuadrícula plana pasa a ser un piso en
// perspectiva que se pierde detrás del orbe, con muy poco contraste y un paralaje leve con el
// mouse. Da sensación de espacio sin tocar la lectura de los paneles. Sin WebGL, se queda
// la cuadrícula CSS de siempre.
import { useEffect, useRef, useState, type MutableRefObject, type ReactNode } from "react";
import * as THREE from "three";

const FLOOR_VERTEX = /* glsl */ `
varying vec3 vWorld;
void main(){
  vec4 w = modelMatrix * vec4(position, 1.0);
  vWorld = w.xyz;
  gl_Position = projectionMatrix * viewMatrix * w;
}`;

// Líneas de 1 px con fwidth (nítidas a cualquier distancia) que se desvanecen hacia el
// horizonte y hacia los lados; avanzan muy despacio hacia quien mira.
const FLOOR_FRAGMENT = /* glsl */ `
uniform vec3 uColor; uniform float uTime; uniform vec3 uCam;
varying vec3 vWorld;
float grid(vec2 p, float size){
  vec2 g = abs(fract(p / size - 0.5) - 0.5) / fwidth(p / size);
  return 1.0 - min(min(g.x, g.y), 1.0);
}
void main(){
  vec2 p = vWorld.xz + vec2(0.0, uTime * 0.25);
  float minor = grid(p, 1.0) * 0.35;
  float major = grid(p, 5.0);
  float d = length(vWorld.xz - uCam.xz);
  float fade = smoothstep(55.0, 4.0, d) * smoothstep(18.0, 2.0, abs(vWorld.x));
  float a = max(minor * 0.8, major) * fade * 0.85;
  gl_FragColor = vec4(uColor * a, a);
}`;

export default function HudStage({
  pointer,
  fallback,
}: {
  pointer: MutableRefObject<{ x: number; y: number }>; // -1..1, suavizado por el HUD
  fallback: ReactNode;
}) {
  const host = useRef<HTMLDivElement | null>(null);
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
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.5));
    renderer.setClearColor(0x000000, 0);
    el.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(50, 1, 0.1, 200);
    const base = new THREE.Vector3(0, 1.6, 8);
    const look = new THREE.Vector3(0, 0.9, -10); // horizonte un poco por debajo del orbe

    const mat = new THREE.ShaderMaterial({
      uniforms: {
        uColor: { value: new THREE.Color("#5fd4ff") },
        uTime: { value: 0 },
        uCam: { value: base.clone() },
      },
      vertexShader: FLOOR_VERTEX,
      fragmentShader: FLOOR_FRAGMENT,
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
    });
    const floor = new THREE.Mesh(new THREE.PlaneGeometry(120, 120), mat);
    floor.rotation.x = -Math.PI / 2;
    scene.add(floor);

    const resize = () => {
      const w = Math.max(1, el.clientWidth);
      const h = Math.max(1, el.clientHeight);
      renderer.setSize(w, h, false);
      renderer.domElement.style.width = "100%";
      renderer.domElement.style.height = "100%";
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
    };
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(el);

    const clock = new THREE.Clock();
    let frame = 0;
    const tick = () => {
      const t = clock.getElapsedTime();
      const { x, y } = still ? { x: 0, y: 0 } : pointer.current;
      camera.position.set(base.x + x * 0.6, base.y - y * 0.25, base.z);
      camera.lookAt(look);
      mat.uniforms.uTime.value = still ? 0 : t;
      (mat.uniforms.uCam.value as THREE.Vector3).copy(camera.position);
      renderer.render(scene, camera);
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);

    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      floor.geometry.dispose();
      mat.dispose();
      renderer.dispose();
      renderer.domElement.remove();
    };
  }, [pointer]);

  if (failed) return <>{fallback}</>;
  return <div ref={host} className="hud-stage" aria-hidden="true" />;
}
