# Dónde mirar en gita-ai

## Por capa

| Capa | Herramienta |
|---|---|
| Arranque y configuración | `uv run asistente doctor --llm` (host), `docker compose exec asistente asistente doctor` (contenedor) |
| Contenedores | `docker compose ps`, `docker compose logs --tail=200 <servicio>` (`asistente`, `db`, `sandbox`) |
| Herramientas expuestas y su nivel | `uv run asistente tools`, `docker compose exec asistente asistente tools` |
| Política o aprobación | `config/policies/*.yaml` (lo no listado se bloquea), `src/asistente/connectors/policy.py`, `connectors/write_guard.py` (tableros de Monday), lista `approvals` en `src/asistente/api/runtime.py` |
| Seudonimización | `uv run asistente privacy preview "<texto>"` muestra lo que vería el modelo. Configuración en `config/privacy.yaml` |
| Detector local (Qwen) | `uv run asistente qwen status` (puerto 8790). Si está caído, se usa spaCy de respaldo y la calidad baja |
| Embeddings | `asistente qwen status` (llama-server de embeddings, puerto 8792), `config/memory.yaml` |
| Voz y dictado | `uv run asistente whisper status` (puerto 8791). Síntesis: `TTS_PROVIDER`, `voice/spoken.py` |
| Tareas largas | `data/registro-tareas.log`, panel Tareas, `config/jobs.yaml` |
| Sandbox | `docker compose logs sandbox`, `config/sandbox.yaml`, imagen `gita-ai/sandbox:dev` |
| Secretos | `uv run asistente secrets status`. En el contenedor viven en `/run/secrets` |

## Trampas conocidas

- **Host o contenedor:** distintas rutas, distintos secretos (Llavero o `/run/secrets`) y los servicios nativos (Qwen, Whisper, embeddings) se alcanzan por `host.docker.internal`. Reproduce donde falla.
- **Pruebas sin Llavero:** `ASISTENTE_KEYCHAIN=0` en `tests/conftest.py`. Un error de secreto en las pruebas puede venir de ahí.
- **Carbonio SOAP 503:** es intermitente y conocido. Limita la frecuencia y reintenta, pero confirma que es un 503 antes de culparlo.
- **Versiones de índice:** si cambia la extracción o la fragmentación y no se subió `EXTRACTION_VERSION` (o `SYNC_VERSION` para Plaud), lo indexado queda viejo.
- **Proveedor del modelo:** OpenAI oficial usa la Responses API. Con `LLM_BASE_URL` se usa Chat Completions. Un fallo que aparece solo en un modo viene de `src/asistente/llm/factory.py`.
- **Monday:** "pendiente" significa Estado distinto de Completada. Se escribe solo en el tablero Asignaciones.
- **Plaud:** los participantes vienen incompletos. Usa la invitación del evento.
- **Fakes:** `tests/fakes/` imita a los servidores con datos fijos. Si un fallo aparece solo con el servidor real, compara el esquema de respuesta.
