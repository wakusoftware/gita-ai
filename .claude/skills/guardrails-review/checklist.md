# Checklist de guardrails

## Privacidad frente al modelo (spec 11.2, D18)
- [ ] Todo texto que sale hacia OpenAI pasa por la seudonimización (`src/asistente/privacy/`). Ninguna llamada nueva al modelo la evita. Los usos internos (extractor, resúmenes) usan `private_model` o seudonimizan por su cuenta.
- [ ] Las salidas de herramientas que vuelven al modelo están seudonimizadas. La rehidratación pasa solo hacia el dueño (UI), nunca hacia el modelo ni hacia la síntesis de voz.
- [ ] Términos nuevos sensibles (personas, cuentas, montos) cubiertos en `config/privacy.yaml` si hace falta. Comprobar con `uv run asistente privacy preview "<texto>"`.
- [ ] Búsqueda web: las consultas quitan datos de contacto, cuentas y montos. Personas u organizaciones de la conversación van solo por `buscar_web_con_datos`, que pide aprobación.
- [ ] Voz: a la síntesis (ElevenLabs u OpenAI) solo va el texto de `voice/spoken.py`, seudonimizado, sin rehidratar, sin nombres ni cifras. El audio del micrófono nunca sale de la Mac.
- [ ] Imágenes del sandbox: el modelo recibe solo la descripción, no la imagen.

## Herramientas y aprobaciones
- [ ] Cada herramienta MCP nueva está clasificada en `config/policies/<conector>.yaml` (`read`, `write` o `blocked`). Lo no listado se bloquea (`connectors/policy.py`). Comprobar con `uv run asistente tools`.
- [ ] Toda herramienta que escribe, envía, crea, borra o gasta pasa por aprobación: la lista `write` de la política o `approvals` en `src/asistente/api/runtime.py` para las nativas.
- [ ] Monday: solo se escribe en el tablero Asignaciones, solo con `create_item`, `change_item_column_values`, `create_update` y `delete_item`. `connectors/write_guard.py` se aplica al aprobar y otra vez antes de ejecutar. Los demás tableros (`config/monday_boards.yaml`) son de solo lectura.
- [ ] Carbonio: correo de lectura y envío con aprobación. No existen herramientas para reenviar, crear filtros, borrar ni compartir. Chat fuera de alcance. Files limitado a la carpeta `tars` y subcarpetas, con la barrera en el código y no solo en el prompt.
- [ ] Plaud y Calendar: solo lectura.
- [ ] Supervisor: los especialistas `consultar_*` son de solo lectura. Escrituras, tareas, memoria y documentos quedan en el supervisor.
- [ ] Recuerdos que mencionan a terceros o salen de contenido leído quedan **pendientes** hasta que el dueño los apruebe.
- [ ] `crear_tarea` e `investigar` pasan por aprobación.

## Configuración y secretos (spec 11.1, D17, 16.3)
- [ ] No hay nombres de modelo, URLs de proveedores, claves ni rutas del equipo escritas en el código: todo va por `config/*.yaml` o `settings.py`.
- [ ] Los secretos viven en el Llavero (servicio `gita-ai`) y llegan al contenedor como Docker secrets en `/run/secrets`. Nunca en `.env`, ni en `environment:` de `compose.yaml`, ni en logs.
- [ ] Los tokens OAuth están en `secrets/` con permisos `0600`, sellados. Plaud en `secrets/plaud.json`, nunca en `~/.plaud`.
- [ ] Una variable nueva de configuración que no es secreta aparece en `.env.example` y en `asistente doctor` si es obligatoria.

## Pruebas y dependencias
- [ ] Las pruebas automáticas usan solo servidores simulados (`tests/fakes/`), sin cuentas reales.
- [ ] Una herramienta que lee contenido externo tiene una prueba de inyección: el contenido leído no dispara escrituras sin aprobación.
- [ ] Los servidores MCP se instalan desde `mcp/package-lock.json`, nunca con `npx -y`. Las dependencias Python van con versión exacta en `pyproject.toml` y `uv.lock`.
- [ ] Nada de la Fase 2 ni de la sección 1.3 de la spec (no ampliar el alcance).

## Proveedor del modelo (spec 4.2.6)
- [ ] Cambiar a un modelo local sigue siendo cambiar `LLM_BASE_URL` y `LLM_API_KEY`. Nada exclusivo de OpenAI fuera de las capas aisladas que tienen alternativa (voz, embeddings, búsqueda web).
