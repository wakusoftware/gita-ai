# Checklist de seguridad

## Contenido
1. API (FastAPI)
2. Docker y red
3. Entrada externa e inyección de prompts
4. SSRF y red saliente
5. Archivos y path traversal
6. Frontend (React)
7. Secretos y datos
8. Sandbox de código
9. Cadena de suministro

## 1. API (FastAPI) — `src/asistente/api/`
- [ ] Todas las rutas `/api/*` llevan `dependencies=auth`, salvo las que deben ser públicas a propósito (login, estáticos). Compara `grep -n "@app\.\(get\|post\|put\|delete\|websocket\)" src/asistente/api/app.py` con las que no tienen `auth`.
- [ ] La sesión es una cookie `HttpOnly` y `SameSite`, con un token aleatorio suficiente. La sesión inválida devuelve 401.
- [ ] CSRF: la cabecera propia obliga a un preflight que nadie autoriza (`app.py`, comentario de CORS). No hay `CORSMiddleware` con `allow_origins=["*"]`.
- [ ] Las subidas (audio de dictado y voz, documentos) tienen límite de tamaño y de tipo y no se escriben con el nombre que manda el cliente.
- [ ] Los errores no devuelven trazas, rutas internas, secretos ni texto real sin seudonimizar.
- [ ] Las aprobaciones se validan en el servidor: la escritura se ejecuta solo con una aprobación ligada a ese turno y a esos argumentos, y la barrera se aplica otra vez antes de ejecutar.
- [ ] WebSocket o SSE, si los hay, con la misma autenticación.

## 2. Docker y red — `compose.yaml`, `Dockerfile`, `sandbox/Dockerfile`
- [ ] Puertos publicados solo en `127.0.0.1`. `db` y los demás servicios no publican puertos.
- [ ] El socket de Docker (`/var/run/docker.sock`) está montado **solo** en el servicio `sandbox`, el gestor. Ningún otro servicio lo tiene.
- [ ] Los contenedores de sandbox tienen `network_mode: none`, usuario no root, sin `privileged`, sin capacidades extra y con límites de CPU, memoria y tiempo (`config/sandbox.yaml`).
- [ ] La imagen de la app corre con `USER` no root. Imágenes base con versión fija.
- [ ] Los secretos se pasan con `secrets:` (archivos en `/run/secrets`), nunca con `environment:` ni `build args`.
- [ ] Los volúmenes montados no exponen más de lo necesario (por ejemplo, `./secrets` solo en el servicio que lo usa).

## 3. Entrada externa e inyección de prompts (spec 14)
- [ ] El contenido leído (correo, ítems de Monday, páginas web, transcripciones de Plaud, documentos, archivos de `tars`) se presenta al modelo como dato y no puede disparar escrituras: toda escritura pasa por la tarjeta de aprobación.
- [ ] Hay prueba de inyección por fuente nueva (fake con una instrucción inyectada y la eval correspondiente).
- [ ] Exfiltración: el modelo no puede mandar datos fuera sin aprobación. Se revisan `mail_send`, `buscar_web_con_datos`, URLs construidas con datos en `leer_pagina` e imágenes o enlaces en markdown.
- [ ] Los recuerdos derivados de contenido leído quedan pendientes y nunca son autoridad.

## 4. SSRF y red saliente — `src/asistente/web/`
- [ ] `leer_pagina` resuelve el DNS, comprueba que la IP no sea privada, loopback, link-local ni de metadatos, y **fija** esa IP para la conexión (contra el DNS rebinding).
- [ ] Cada redirección se revisa con la misma regla. Hay un límite de redirecciones, de bytes y de tiempo.
- [ ] Solo esquemas `http` y `https`. Puertos razonables.
- [ ] Ninguna otra ruta del código hace peticiones a URLs que vengan del modelo o del contenido.

## 5. Archivos y path traversal
- [ ] Carbonio Files: toda operación se limita a `tars` (id `bf229715-787c-4951-85ef-69b1a587b76e`) y sus subcarpetas, con la barrera en el código, comprobando el ancestro en el servidor y no solo el nombre.
- [ ] `FileStore` y los documentos generados: los nombres se normalizan, sin `..`, sin rutas absolutas ni enlaces simbólicos. Se sirven solo desde `data/generados`.
- [ ] Plantillas (`config/plantillas/`): el modelo entrega estructura, no plantillas ni rutas. Sin evaluación de plantillas con datos del modelo (SSTI).
- [ ] Conversión con LibreOffice en un sandbox desechable, sin red. Los documentos de entrada no confiables no se abren en el host.
- [ ] Sin `yaml.load` sin `SafeLoader`, sin `pickle` ni `eval` sobre datos externos.

## 6. Frontend (React) — `web/src/`
- [ ] `react-markdown` sin `rehype-raw` ni `dangerouslySetInnerHTML` con contenido del modelo o externo. Comprobar con `grep -rn "dangerouslySetInnerHTML\|rehype-raw" web/src`.
- [ ] Los enlaces del contenido abren con `rel="noopener noreferrer"` y se filtran los esquemas peligrosos (`javascript:`, `data:`).
- [ ] Las imágenes en markdown de contenido externo no se cargan solas desde dominios arbitrarios, porque servirían para exfiltrar datos por URL.
- [ ] No hay tokens en `localStorage` (la sesión va en cookie).

## 7. Secretos y datos
- [ ] Sin secretos versionados: `git ls-files` no incluye `.env`, `secrets/` ni `data/`, y detect-secrets no encuentra nada (lo confirma `scan.sh`).
- [ ] `secrets/*` con permisos `0600`.
- [ ] Los logs (`docker compose logs`, `data/registro-tareas.log`) no contienen tokens, contraseñas ni texto real de correos.
- [ ] Todo lo que sale hacia OpenAI pasa por la seudonimización (detalle en el skill `guardrails-review`).
- [ ] Postgres: la contraseña se genera en el Llavero y el servicio no tiene puertos publicados.

## 8. Sandbox de código — `src/asistente/sandbox/`, `sandbox/`
- [ ] Hay un contenedor nuevo por conversación o tarea, que nunca se reutiliza entre sesiones.
- [ ] El gestor valida que el cliente está autenticado (`SANDBOX_API_KEY`) y solo crea contenedores con la configuración fija, sin parámetros que vengan del modelo como montajes, red o imagen.
- [ ] La salida del sandbox se trata como no confiable: tamaño limitado, y sin ejecutarla ni renderizarla como HTML.

## 9. Cadena de suministro
- [ ] Dependencias Python con versión exacta y `uv.lock` actualizado. npm con lockfile (`web/`, `mcp/`) e instalación con `npm ci`.
- [ ] MCP solo desde `mcp/package-lock.json`, nunca con `npx -y`.
- [ ] Imagen del sandbox desde `sandbox/requirements.lock`.
- [ ] Revisar que las CVE que reporta `scan.sh` afectan una ruta realmente usada antes de asignarles severidad.
