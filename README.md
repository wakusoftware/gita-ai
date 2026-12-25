# gita-ai

Asistente ejecutivo de IA para uso de la Vicepresidencia de Tecnología (BCV-GITA). La especificación completa está en [`docs/especificacion.md`](docs/especificacion.md).

> Estado: H0–H8 cerrados; **H9** (endurecimiento) en curso: imagen reducida y endurecida, y evaluaciones de la sección 14, cerradas; instalación desde cero en revisión.

## Cómo está armado

- **Contenedores** (`compose.yaml`): el asistente (API e interfaz en `127.0.0.1:8787`), Postgres con pgvector, el gestor del sandbox y, opcional, SearXNG.
- **Modelos locales nativos en la Mac**, que `asistente up` arranca:
  - Qwen, que detecta los datos a ocultar (puerto 8790);
  - los embeddings (puerto 8792);
  - Whisper, para el dictado y la voz (puerto 8791).
- **Secretos:** en el Llavero de macOS. Llegan al contenedor como *Docker secrets*, nunca en `.env` ni en variables de entorno.

## Instalación desde cero (macOS)

**1. Requisitos** (una vez):

```sh
brew install uv llama.cpp whisper.cpp
# y Docker Desktop (con al menos 8 GB de memoria asignada)
```

No hace falta Node ni Python en la Mac para correrlo: van dentro de la imagen.

**2. Configuración:**

```sh
git clone <repo> gita-ai && cd gita-ai
cp .env.example .env
```

En `.env`:
- Revisa los modelos y la zona horaria.
- Escribe temporalmente las claves: `OPENAI_API_KEY`, `MONDAY_API_TOKEN`, `CARBONIO_USER_NAME`, `CARBONIO_PASSWORD` y, para la voz, `ELEVEN_API_KEY`.
- Pásalas al Llavero; el comando las borra de `.env`:

```sh
uv run asistente secrets import
uv run asistente secrets status    # qué hay, sin mostrar valores
```

En `config/`:
- `privacy.yaml`: tu identidad y las organizaciones que deben ocultarse.
- `monday_boards.yaml`: los tableros.
- `connectors.yaml`: las cuentas de Google.

**3. Arranque:**

```sh
uv run asistente up        # modelos locales + contenedores; la primera vez descarga
                           # unos 6 GB de modelos y construye las imágenes
uv run asistente compose exec asistente asistente doctor
```

Abre http://127.0.0.1:8787.

**4. Cuentas** (una vez cada una):
- Google Calendar: ver más abajo.
- Plaud: `uv run asistente login plaud`, en tu Terminal.
- Carbonio: si usas VPN, ver «Carbonio y VPN».

**App en el Dock** (opcional):

```sh
uv run asistente install-app --dock   # crea ~/Applications/Tars.app y la fija en el Dock
```

- Al abrirla arranca lo que falte (Docker Desktop, modelos locales y contenedores) y abre la interfaz en una ventana propia de Chrome. Si algo falla, muestra el registro (`data/launcher.log`).
- La primera vez macOS pide permiso para la carpeta Documentos: acéptalo.
- No reconstruye la imagen: después de cambiar código, usa `uv run asistente up`.
- Cerrar la ventana no detiene el sistema; para eso, `uv run asistente down`.
- Si mueves la carpeta del proyecto, vuelve a ejecutar `install-app`.
- El icono sale de `assets/tars.svg`.

**Día a día:**
- `uv run asistente up` y `uv run asistente down`.
- `uv run asistente compose logs -f asistente` para ver los registros.
- Cualquier `docker compose …` con los secretos: `uv run asistente compose …`. Revocación: `docs/revocacion.md`.

**Qué deja la imagen** (1,25 GB):
- Corre con un usuario sin privilegios, sin capacidades de Linux y sin escalada de privilegios.
- El puerto se publica solo en `127.0.0.1`, y la app rechaza `Host` y `Origin` que no sean locales.
- `data/`, `secrets/` y `config/` son volúmenes: sobreviven a reconstruir la imagen.

**Cambiar de modelo:** `LLM_PROVIDER` (`anthropic`, `openai` u `openai_compatible`). Para un modelo local, `LLM_BASE_URL` y `LLM_API_KEY`.

## Google Calendar (una vez por cuenta)

Para cada cuenta (`personal` y `asistente`), con esa cuenta de Google abierta en el navegador:

1. Abre la [configuración rápida de uso personal](https://console.cloud.google.com/auth/overview/personal?apis=ws,wsmcp,tasksmcp&clientType=desktop&isAgent=true) (tipo **Desktop app**), crea el proyecto y el cliente, y deja marcado **"Use this client for an AI-powered agent"**.
2. Descarga el JSON del cliente y guárdalo como `secrets/google/personal_client.json` (o `asistente_client.json`).
3. Inicia sesión:

```sh
uv run asistente compose run --rm -p 127.0.0.1:8788:8788 asistente asistente login calendar --account personal
```

Abre el enlace que aparece, entra con la cuenta correspondiente y acepta. El token queda en `secrets/google/<cuenta>.json` y se renueva solo.

## Privacidad frente a OpenAI

Antes de enviar algo al modelo, los nombres de personas (incluido el tuyo), organizaciones, sistemas internos, correos, teléfonos, cédulas, RIF, cuentas y montos se reemplazan por fichas (`PERSONA_3`, `ORG_2`, `MONTO_5`…) y se restauran al volver. La tabla de equivalencias vive solo en memoria.

```sh
uv run asistente privacy preview "Teresa Rodríguez pidió Bs. 1.200.000 a Estratek"
```

**Quién detecta:** Qwen3.5-4B (Q8_0) local en llama.cpp, con Qwen3.5-0.8B como borrador para la decodificación especulativa. Corre nativo en la Mac con Metal en `127.0.0.1:8790`. Solo encuentra los datos; el reemplazo es determinista. Si no responde, se usa spaCy y el panel muestra "privacidad degradada".

```sh
brew install llama.cpp          # una vez
uv run asistente up             # arranca Qwen (descarga los modelos la primera vez, ~5,3 GB) y el contenedor
uv run asistente qwen status    # salud y una detección de prueba
uv run asistente qwen stop      # detenerlo (también lo hace `asistente down`)
```

El log queda en `data/qwen.log`. Para comparar modelos (efectividad y latencia): `uv run python scripts/bench_qwen.py <archivo.gguf> …`, con el Qwen de producción detenido. La clave del servidor (`PRIVACY_LLM_API_KEY`) la genera `asistente up` en el Llavero.

Ajusta `config/privacy.yaml` (tu identidad, organizaciones, nombres internos, excepciones; `detector: qwen` o `spacy`). Para comparar la calidad sin la capa: `PRIVACY_ENABLED=false` en `.env` y `uv run asistente up`.

## Base de datos y memoria

En el contenedor, las conversaciones, la auditoría y la memoria viven en **Postgres 17 + pgvector** (servicio `db`, sin puertos publicados). La contraseña la genera `asistente up` en el Llavero. Al primer arranque se migró `data/asistente.db`; el respaldo está en `data/asistente-respaldo-sqlite.db`.

Los **embeddings son locales**: Qwen3-Embedding-0.6B en un segundo llama-server (`127.0.0.1:8792`), que `asistente up` arranca junto con Qwen. `uv run asistente qwen status` prueba los dos.

**Búsqueda en documentos:**
- El asistente busca por significado en:
  - los documentos de `data/conocimiento/` (pdf, docx, xlsx, md, txt, csv);
  - el correo de los últimos 90 días;
  - la carpeta tars;
  - los textos y actualizaciones de Monday.
- Para agregar un documento, déjalo en `data/conocimiento/`: se indexa en menos de 5 minutos, o al instante con **Reindexar** en el panel de estado.
- Todo se indexa en local: los embeddings corren en la Mac, y OpenAI solo ve los fragmentos que responden una pregunta, seudonimizados.

**Memoria del usuario:**
- Al final de cada turno, el asistente propone recuerdos: preferencias, personas, decisiones.
- Lo tuyo se guarda solo. Lo que menciona a terceros o sale de correos y tareas espera tu aprobación.
- Todo se ve, se corrige y se borra en el panel **Memoria** de la barra lateral.
- "Recuerda que…" guarda algo explícitamente; "olvida…" lo borra (con aprobación).

**Reuniones (Plaud):**
- Conecta Plaud una vez, en tu Terminal: `uv run asistente login plaud` (abre el navegador; al volver escribe `yes`). La sesión queda cifrada en `secrets/plaud.json`; nada queda en `~/.plaud`.
- Cada 15 minutos se indexan las grabaciones de los últimos 90 días: resumen de Plaud, compromisos y pendientes, enlazados al evento de tu agenda.
- Pregunta: "resume la reunión de ayer con el proveedor", "prepárame la reunión de las 3", "¿qué compromisos de las reuniones de esta semana no tienen tarea en Monday?".
- Los participantes que detecta Plaud pueden estar incompletos; el asistente usa los invitados del evento como referencia.

**Documentos estratégicos:** pon planes, proyectos y otros documentos (pdf, docx, xlsx, md, txt) en `data/conocimiento/`. Esa carpeta no va a git y se indexa para la búsqueda semántica (H4c).

## Sandbox de código (análisis y gráficos)

El asistente puede ejecutar Python para calcular, ajustar modelos y graficar ("haz una regresión de…", "grafícame el avance por responsable", "pásame esto a Excel").

- Lo levanta `uv run asistente up`: el servicio `sandbox` (gestor) y la imagen `gita-ai/sandbox:dev` con pandas, scikit-learn, statsmodels, xgboost, lightgbm, matplotlib, seaborn y openpyxl, entre otras (lista en `sandbox/requirements.in`).
- Siempre hay un sandbox listo (reserva caliente). Cada conversación recibe el suyo, que conserva variables entre pasos. Se destruye a los 30 minutos sin uso y nunca pasa a otra conversación. El que espera en reserva se recrea cada 6 horas (`config/sandbox.yaml`).
- Sin internet, sin carpetas del equipo, sin secretos, con límites de memoria, CPU y tiempo.
- Los gráficos y archivos aparecen en el chat para ver y descargar (`data/generados/`, se borran a los 30 días). El modelo nunca ve las imágenes: solo una descripción.
- Para agregar una biblioteca: añádela a `sandbox/requirements.in`, regenera el lock y reconstruye:
  ```sh
  docker run --rm -v "$PWD/sandbox/requirements.in:/r.in:ro" python:3.12-slim-trixie \
    sh -c "pip install -q -r /r.in >/dev/null && pip freeze" > sandbox/requirements.lock
  uv run asistente up
  ```

## Tareas en segundo plano

- **Cómo se crean:** ante un pedido largo ("revisa todos los proyectos y prepárame un informe") el asistente propone hacerlo en segundo plano. Tú lo confirmas en la tarjeta de aprobación. También puedes pedirlo directamente: "hazlo en segundo plano", "cada lunes a las 8 revisa Asignaciones".
- **Cómo corren:** cada tarea trabaja en su propia conversación ("Tarea: …"), hasta 24 h. Sigue aunque cierres la página o se reinicie el contenedor, y se retoma donde iba.
- **Escrituras:** si necesita escribir algo, se detiene y espera tu aprobación.
- **Panel Tareas:** muestra las tareas en marcha, las recurrentes y las terminadas. Desde ahí puedes cancelar una ejecución, **reintentar** una fallida o cancelada (por ejemplo, si estabas sin internet) o desactivar una recurrente. Un corte de internet o de la VPN se reintenta solo durante ~36 min antes de darla por fallida.
- **Avisos:** te avisa en la página y con una notificación de macOS al terminar, al fallar o al pedir aprobación.
- **Límites:** en `config/jobs.yaml` (plazo, pasos, presupuesto de tokens, concurrentes). Al alcanzar uno, la tarea entrega lo que tiene y dice qué quedó pendiente.

## Supervisor multi-agente (en evaluación)

Con `AGENT_MODE=supervisor` en `.env` (y `uv run asistente up`), un supervisor reparte la consulta entre especialistas de solo lectura que trabajan en paralelo:

- **Agenda y reuniones:** agenda combinada y Plaud.
- **Proyectos:** Monday.
- **Comunicaciones:** correo de Carbonio y tars.
- **Analista:** búsqueda documental y sandbox.

Las escrituras, las aprobaciones, la memoria, las tareas y los documentos siguen en el supervisor, igual que con el agente único. En "Fuentes consultadas" se ve qué consultó cada especialista. Por omisión queda `single`: el supervisor solo se adopta si las evaluaciones no empeoran en precisión ni en latencia (spec 7.5).

## Búsqueda web

- **Qué hace:** para preguntas públicas (normas, actualidad, tecnologías, proveedores) el asistente busca en la web (`buscar_web`), lee las páginas (`leer_pagina`) y cita cada dato con su enlace.
- **Proveedor:** la búsqueda de OpenAI, con el modelo rápido (`config/web.yaml`). SearXNG queda como opción (`proveedor: searxng` y `docker compose --profile searxng up`). Desde esta red los buscadores lo bloquean.
- **Privacidad:** correos, teléfonos, cédulas, cuentas y montos se quitan de la consulta. Si la consulta lleva una persona u organización de la conversación, no sale sin tu aprobación (tarjeta "Buscar en la web con datos de la conversación").
- **Lectura de páginas:** solo `https`, solo texto, hasta 5 MB. Nunca la red interna, ni siquiera tras una redirección.

## Investigación profunda

- **Cómo se lanza:** activa «Investigación profunda» junto al cuadro de texto y escribe la pregunta, o pide «investiga a fondo…». El asistente propone un plan de subpreguntas, que apruebas o editas en la tarjeta.
- **Cómo corre:** en segundo plano, en la misma conversación donde la pediste (la ves avanzar en vivo). Busca y lee páginas por subpregunta y cruza con tus fuentes internas si lo pediste.
- **Qué entrega:** un informe con resumen ejecutivo, hallazgos, comparación, riesgos, recomendaciones y fuentes citadas, y el Word o PDF si lo elegiste.
- **Límites:** en `config/research.yaml` (búsquedas, páginas, minutos, tokens); el plazo es de 2 h como máximo. Al alcanzarlos entrega un «Resultado preliminar» con lo que tiene. Se sigue y se cancela desde el panel Tareas.

## Voz

- **Qué hace:** el botón «Voz» (o Ctrl+Espacio) junto al cuadro del chat. Hablas, vuelves a pulsar y lo dicho se envía como mensaje. La respuesta completa aparece en pantalla y escuchas un resumen breve y genérico, sin nombres ni cifras. Pulsa «Cortar» para detenerlo.
- **Privacidad:** tu voz se transcribe en la Mac (Whisper). A la síntesis de voz (ElevenLabs, voz venezolana Ligia Elena) solo va el resumen genérico. La configuración está en `.env` (`TTS_PROVIDER`, `TTS_MODEL`, `TTS_VOICE`) y la clave `ELEVEN_API_KEY` en el Llavero.
- Necesita el dictado local encendido (`asistente whisper start`).
- **Al terminar de hablar** oyes «Déjame revisar…» mientras consulta. En voz el asistente razona menos para responder antes; el chat escrito no cambia.
- **Voz:** `TTS_VOICE` es el id de una voz de ElevenLabs. Las de la biblioteca necesitan el plan Starter o superior. Para volver a OpenAI: `TTS_PROVIDER=openai`, `TTS_MODEL=gpt-realtime-2.1-mini`, `TTS_VOICE=marin`; con OpenAI, el acento se ajusta en `config/voice.yaml`.

## Modo HUD

- **Modo HUD** en el menú: pantalla completa con la voz al centro. Pulsa el orbe (o Espacio) para hablar; late con tu voz y con la respuesta. `Esc` vuelve al chat.
- Paneles: agenda de hoy, compromisos abiertos de tus reuniones (Plaud) y el detalle de la última respuesta, con cada fuente que se consulta en vivo. Se arman sin el modelo.
- Si una respuesta deja una aprobación pendiente, el HUD avisa y te lleva al chat para aprobarla.
- **Proyectos en riesgo y Portafolio:** los proyectos en riesgo alto y los gráficos de Proyectos GITA y GSI (riesgo, fases, avance real frente al esperado). «Ampliar», o di «muéstrame los proyectos», para verlos completos con los grupos y la tendencia.

## Briefing diario

- **Cuándo:** de lunes a viernes a `BRIEFING_TIME` (`.env`). Si el asistente estaba apagado, se genera al arrancar. También con «Generar ahora» en la vista **Briefing** o `docker compose exec asistente asistente briefing`.
- **Qué trae:**
  - **Lo más importante**, redactado por el modelo sobre datos seudonimizados.
  - **Tu día:** la agenda con solapamientos y huecos, y las asignaciones vencidas, que vencen hoy o están bloqueadas.
  - **Para preparar:** la última minuta relacionada con cada reunión de hoy, con sus compromisos abiertos.
  - **Proyectos:** los que están en riesgo o necesitan atención, con su motivo, y los cambios desde el briefing anterior.
  - **Reuniones recientes** y el portafolio con gráficos.
- **Reglas:** «En riesgo» y los días del briefing se ajustan en `config/briefing.yaml`. Cada briefing se guarda; el selector muestra los anteriores.

## Dictado local (micrófono en el chat)

- **Qué hace:** el botón del micrófono, junto al cuadro de texto, graba lo que dices y lo transcribe **en tu Mac** con Whisper (whisper.cpp, Metal). El texto aparece en el cuadro para revisarlo antes de enviar. El audio no sale de la Mac ni se guarda.
- **Cómo se usa:** pulsa el micrófono, habla y vuelve a pulsar para transcribir. `Esc` cancela. Hasta 2 minutos por dictado.
- **Arranque:** `uv run asistente up` lo levanta junto con los demás modelos locales; o por separado con `uv run asistente whisper start|stop|status` (la primera vez descarga el modelo, ~0,9 GB).
- **Ajustes:** `config/voice.yaml` (modelo, idioma y términos frecuentes que ayudan con nombres propios). El modelo se eligió con `scripts/bench_whisper.py`.

## Documentos (Word, PDF, Markdown y texto)

- **Cómo pedirlos:** "hazme un informe en Word de…", "pásame esa minuta a PDF", "dámelo en Markdown". El archivo aparece en el chat con vista previa (Word y PDF) y botón de descarga.
- **Abrir y pedir cambios:** el documento se abre en el panel lateral; escribes los cambios y sale una nueva versión (`-v2`, `-v3`…), conservando las anteriores.
- **Gráficos:** puede incluir los que hizo el sandbox en esa conversación.
- **Estilo:** `config/plantillas/estilo.yaml` define colores, fuentes y pie. Para usar la plantilla institucional, deja ahí `documento.docx` (base de los Word).
- **PDF y vistas previas:** se generan con LibreOffice dentro del sandbox, sin red.
- **Guardar en tars:** "guárdalo en tars" lo sube a Files, con aprobación.
- **Presentaciones (PowerPoint):** todavía no.

## Carbonio y VPN

El correo de Carbonio (`/service/soap`) lo bloquea la protección del BCV si la conexión sale por una IP de VPN (responde 503; login y Files sí funcionan). Con ExpressVPN, excluye solo la IP del webmail del túnel:

1. ExpressVPN → Settings → VPN Connection → **Split Tunneling** → **Add IP** → `200.35.128.5` (la IP de `webmail.bcv.org.ve`; compruébala con `dscacheutil -q host -a name webmail.bcv.org.ve`).
2. Verifica con `route -n get 200.35.128.5` que la interfaz sea `en0`, y con `uv run asistente doctor` que "Carbonio correo" esté en verde.

El resto del tráfico sigue por la VPN. Si el panel de estado dice "correo NO disponible", revisa que la IP no haya cambiado.

## Desarrollo

Necesita además Node 20 o superior.

```sh
uv sync
npm --prefix mcp ci --ignore-scripts                 # servidores MCP, versiones fijadas
npm --prefix web ci && npm --prefix web run build
uv run ruff check .
uv run pytest            # pruebas sin cuentas reales (servidores simulados)
uv run pytest -m eval    # evaluaciones con el modelo real; conectores simulados (spec 14)
uv run asistente run     # fuera del contenedor, con SQLite (http://127.0.0.1:8787)
```

Los datos locales (`data/`) y las sesiones (`secrets/`) no se versionan.
