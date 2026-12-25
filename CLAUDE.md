# gita-ai — guía para el agente desarrollador

La especificación completa (y las reglas para el agente, sección 16) está en `docs/especificacion.md`. Léela antes de escribir código.

## Forma de trabajo con el dueño (obligatoria)

Cada hito (y cada entrega intermedia que se pueda ver) sigue este ciclo:

1. **Construir y probar en automático:** `uv run ruff check .`, `uv run pytest` (servidores simulados) y, cuando aplique, `uv run pytest -m eval` (modelo real, conectores simulados).
2. **Levantar el contenedor:** `docker compose up -d --build` y comprobar que arranca (`docker compose logs`, `/api/status`).
3. **Decirle al dueño qué aprobar y qué probar:** lista corta y concreta de lo que debe hacer (pasos en Google Cloud, tokens que poner en `.env`, preguntas para hacer en la interfaz en http://127.0.0.1:8787) y qué resultado esperar.
4. **Esperar su feedback** antes de dar el hito por cerrado. Corregir lo que reporte y volver al paso 1.
5. **Commit solo cuando el dueño lo apruebe**, en la rama `development`, un commit por hito.

## Decisiones vigentes

- **Cambiar al modelo local = cambiar `LLM_BASE_URL` y `LLM_API_KEY`** (spec 4.2.6). Con OpenAI oficial se usa Responses API (gpt-6.x no acepta herramientas con razonamiento por Chat Completions); con `LLM_BASE_URL`, Chat Completions. Nada exclusivo de OpenAI fuera de capas aisladas con alternativa (voz, embeddings).
- Modelo con OpenAI. La transcripción es local (Whisper, 8.3). La síntesis de voz va por **ElevenLabs** (decisión del dueño, 2026-12-21): `TTS_PROVIDER=elevenlabs`, modelo `eleven_v4_turbo`, voz venezolana Ligia Elena (`TTS_VOICE`), plan Starter, clave `ELEVEN_API_KEY` en el Llavero. Se eligió por su primer audio, de unos 0,2 s frente a 1,2 s, y por tener voces con acento venezolano. La Realtime API de OpenAI queda como alternativa con `TTS_PROVIDER=openai`.
- Imagen (H9): por etapas, sin `uv` ni `npm` al correr (1,25 GB); contenedores con `cap_drop: [ALL]` y `no-new-privileges`. Sin `read_only`: no es compatible con los secretos por variable de entorno.
- Corre en Docker (`compose.yaml`), puerto publicado solo en `127.0.0.1`, y la app acepta solo `Host` y `Origin` locales (`api/local_only.py`, contra DNS rebinding y CSRF). Probar siempre también dentro del contenedor.
- Sin llavero del sistema en el contenedor: los tokens OAuth van en `secrets/` (archivos `0600`).
- Agenda: **un solo calendario** que combina tres fuentes: dos cuentas de Gmail (`personal` y `asistente`) y el calendario de Carbonio. Todo pasa por `agenda_combinada`; no hay herramientas de listado por fuente expuestas al modelo.
- Interfaz propia con dos modos: chat (tipo Open WebUI) y HUD sci-fi de diseño original (este último con la voz, H5). No hacer fork de Open WebUI.
- Servidores MCP instalados desde `mcp/package-lock.json`, nunca con `npx -y`.
- Monday: el tablero **Asignaciones** (`config/monday_boards.yaml`) es el de tareas; "pendiente" = Estado distinto de Completada. Escritura solo ahí, solo `create_item`, `change_item_column_values`, `create_update` y `delete_item`, siempre con aprobación.
- Monday: tableros de solo lectura en `config/monday_boards.yaml` (Proyectos GITA y GSI, Estrategia de mitigación, Sala SOC, Plan de Implementación PCO-GSI). El token de Monday es de Daniel Boza.
- Carbonio (correo, chat, archivos) entra a la Fase 1 con `zone: external` por decisión del dueño (2026-12-19). Login por `/zx/auth/v3/login` con las credenciales de `.env`. Correo: lectura y envío con aprobación; reenvío, filtros, borrado y compartir, bloqueados. **Chat fuera de alcance.** **Files: solo la carpeta `tars`** (id `bf229715-787c-4951-85ef-69b1a587b76e`) y subcarpetas, lectura y modificación con aprobación; el resto de Files invisible. El correo (SOAP) puede responder 503: limitar frecuencia y reintentar.
- Secretos (spec 11.1, D17): en el **Llavero de macOS** (servicio `gita-ai`, vía `keyring`). Arrancar con `uv run asistente up` / `asistente compose …` (Docker secrets en `/run/secrets`); nunca secretos en `.env` ni como variables de entorno del contenedor. Las pruebas desactivan el Llavero (`ASISTENTE_KEYCHAIN=0`).
- Privacidad frente al modelo (spec 11.2, D18): todo lo que sale hacia OpenAI pasa por la seudonimización reversible (`src/asistente/privacy/`, `config/privacy.yaml`). No agregar llamadas al modelo que la eviten; los usos internos usan `private_model`. Probar con `asistente privacy preview` y la evaluación de fuga. El detector es **Qwen3.5-4B Q8_0 + borrador 0.8B en llama.cpp, nativo en la Mac** (elegido por `scripts/bench_qwen.py`; un cambio de modelo debe medir efectividad y latencia) (`asistente qwen start|stop|status`, puerto 8790, clave en el Llavero); solo detecta y la bóveda reemplaza. Si falla, spaCy de respaldo.
- Base de datos (D13): Postgres 17 + pgvector como servicio `db` de compose, sin puertos publicados; contraseña `POSTGRES_PASSWORD` generada en el Llavero. SQLite solo en pruebas y CLI local. La migración desde `data/asistente.db` es única (tabla `meta`); el respaldo quedó en `data/asistente-respaldo-sqlite.db`.
- Memoria (D14 revisado): *store* de LangGraph sobre pgvector, **no Mem0**. Embeddings locales: Qwen3-Embedding-0.6B en llama-server nativo (puerto 8792, `config/memory.yaml`). Documentos estratégicos del dueño: `data/conocimiento/`. Búsqueda documental (H4c): `config/knowledge.yaml`, `buscar_documentos`; Monday se indexa solo para encontrar (sin estado ni fechas) y por GraphQL de solo lectura; si cambias la extracción o la fragmentación, sube `EXTRACTION_VERSION`. Recuerdos (H4b): lo que menciona a terceros o sale de contenido leído queda **pendiente** hasta que el dueño lo apruebe en el panel Memoria; nunca son autoridad.
- Plaud (H5, spec 6.4): servidor oficial por stdio, solo lectura (cuenta 4.0). Sesión con `asistente login plaud` (Terminal interactiva), sellada en `secrets/plaud.json`; nunca en `~/.plaud`. La minuta sale del resumen de Plaud **sin modelo** (decisión del dueño); si cambias el análisis, sube `SYNC_VERSION`. Los participantes de Plaud son incompletos: manda la invitación del evento.
- Sandbox (H6, spec 7.8): gestor propio (`asistente sandbox-manager`, servicio `sandbox`, único con el socket de Docker) que crea un contenedor `network_mode: none` por conversación o tarea desde `sandbox/` (imagen `gita-ai/sandbox:dev`, versiones en `sandbox/requirements.lock`); reserva caliente y reciclaje en `config/sandbox.yaml`. Nunca se reutiliza entre sesiones. OpenSandbox y el Code Interpreter de OpenAI, descartados. El modelo no ve las imágenes generadas (llevan valores reales): solo su descripción.
- Documentos (H6, spec 7.10): solo **docx, pdf, md y txt**; presentaciones pospuestas (decisión del dueño, 2026-12-20). El modelo entrega estructura (`generar_documento`); el backend renderiza con `config/plantillas/`, y el PDF y la vista previa salen de LibreOffice en un sandbox desechable (`/convert`). Mismo nombre en la conversación = nueva versión; `leer_documento` devuelve la estructura para pedir cambios desde el visor. Guardar en tars: `files_save_generated`, con aprobación.
- Tareas largas (H6, spec 7.7): `src/asistente/jobs/`. El asistente las propone y `crear_tarea` pasa por aprobación. Cada ejecución es un turno en segundo plano (registro de turnos) en su propia conversación, con límites de `config/jobs.yaml`, y se retoma tras un reinicio desde el checkpoint. Las recurrentes usan cron en la hora local (el briefing de H8 tiene su propio programador, más simple: no es un turno del agente). Avisos en la interfaz y como notificación de macOS.
- Supervisor multi-agente (H6, spec 7.5): `src/asistente/agent/supervisor.py`, detrás de `AGENT_MODE=supervisor` (por omisión `single`). Especialistas **solo lectura** como herramientas `consultar_*`; escrituras, tareas, memoria y documentos quedan en el supervisor. Se adopta solo si las evaluaciones no empeoran (precisión y latencia).
- Búsqueda web (H6b, spec 7.11, D20 revisado): **búsqueda hospedada de OpenAI** (`web_search`, modelo rápido) porque desde esta red los buscadores bloquean a SearXNG; SearXNG queda como opción (`config/web.yaml`, perfil `searxng`). Consultas: contacto, cuentas y montos se quitan; personas u organizaciones de la conversación solo por `buscar_web_con_datos`, con aprobación. `leer_pagina` con defensas SSRF (IP fijada tras comprobarla, redirecciones revisadas).
- Briefing (H8, spec 9.1): `src/asistente/briefing/`, `config/briefing.yaml`. Se arma sin el modelo; solo el párrafo «Lo más importante» va al modelo, seudonimizado. Lunes a viernes a `BRIEFING_TIME`, y al arrancar si no hubo. Un briefing por día en la tabla `briefings`, con la foto de proyectos para comparar y para la tendencia. Portafolio GITA/GSI en `GET /api/portafolio` (gráficos SVG propios en `web/src/Portfolio.tsx`, sin librería de gráficos).
- Compromisos sin seguimiento (H8 entrega 2, spec 9.2): `meetings/followup.py`, sin modelo; embeddings locales contra Asignaciones (umbrales en `config/briefing.yaml`, medidos con datos reales: si cambias el modelo de embeddings, vuelve a medirlos). Herramienta `compromisos_sin_tarea`, sección «Sin seguimiento» del briefing, «No aplica» (`compromisos_revisados`) y «Crear tareas» → conversación nueva → aprobación de cada `create_item`. Nunca crear tareas solas. Entrega 3: el briefing es la pantalla de entrada del HUD (una vez al día) y «Escúchalo» (`briefing/spoken.py`) habla solo conteos en palabras, sin nombres ni el destacado.
- Voz (H7, spec 8.1–8.3): el audio nunca sale de la Mac (whisper.cpp, `asistente whisper start`, puerto 8791). La respuesta hablada sale de `voice/spoken.py`: seudonimizada, sin rehidratar, sin nombres ni cifras; solo ese texto va a la síntesis (ElevenLabs u OpenAI). No mandar a la síntesis texto rehidratado.
- Estrategia (H10, spec 13): `src/asistente/strategy/`, `config/strategy.yaml`. Sin modelo; cada sugerencia con evidencia. Umbrales medidos con datos reales: si cambias el modelo de embeddings, vuelve a medir los de alineación. **Agendar (CU-11) solo en la cuenta asistente** (decisión del dueño, 2026-12-25): `create_event` con aprobación y barrera `connectors/calendar_guard.py`; editar, responder y borrar eventos, bloqueados; la cuenta personal y Carbonio, solo lectura.
- App del Dock: `src/asistente/desktop.py`; `asistente install-app [--dock]` genera `~/Applications/Tars.app` (applet de AppleScript) que ejecuta `asistente launch` (Docker, modelos locales, contenedores **sin reconstruir** y ventana de Chrome). Icono en `assets/`.
- Orden de hitos (spec 0.8): H3 Carbonio → H3b secretos → H3c privacidad → H4a Postgres → H4b memoria → H4c búsqueda documental → H5 Plaud → H6 supervisor multi-agente + tareas de hasta 24 h + sandbox (gestor propio, contenedores sin red, imagen de ciencia de datos/ML preinstalada) + documentos Word/PDF/Markdown/texto → H6b búsqueda web (OpenAI web_search; SearXNG opcional; consultas con datos de la conversación piden aprobación) + investigación profunda → H7 voz (Whisper local → backend → síntesis por la Realtime API con texto genérico; GPT-Live descartado por decisión del dueño, 2026-12-21) + dictado local con Whisper (whisper.cpp nativo en la Mac, el audio no sale) + HUD → H8 briefing → H9 endurecimiento.

## Skills del proyecto (`.claude/skills/`)

- `verify`: gates con evidencia (ruff, pytest, web, pruebas debilitadas, evals y contenedor según lo tocado), antes de decir "listo".
- `systematic-debugging`: buscar la causa raíz antes de arreglar; dónde mirar en este repo.
- `close-milestone`: solo lo invoca el dueño con `/close-milestone H8 entrega 1`; ciclo de hito completo, que para antes del commit.
- `guardrails-review`: reglas no negociables (seudonimización, política, aprobaciones, secretos, configuración).
- `add-tool`: receta para agregar una herramienta o un conector (política, fake, pruebas, inyección, eval).
- `security-audit`: escaneo automático (pip-audit, npm audit, bandit, detect-secrets) y checklist de seguridad.

## Comandos

```sh
uv run asistente doctor --llm     # diagnóstico
uv run asistente tools            # herramientas reales por conector y su nivel
docker compose up -d --build      # app en http://127.0.0.1:8787
docker compose exec asistente asistente tools
```

Los comandos que piden `sudo` no funcionan desde la sesión del agente: dáselos al dueño para que los ejecute en su Terminal.
