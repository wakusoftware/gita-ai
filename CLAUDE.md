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

- Todo con OpenAI (modelo, transcripción y voz). La síntesis de voz va por la Realtime API (`/v1/audio/speech` se apaga el 2027-01-06).
- Corre en Docker (`compose.yaml`), puerto publicado solo en `127.0.0.1`. Probar siempre también dentro del contenedor.
- Sin llavero del sistema en el contenedor: los tokens OAuth van en `secrets/` (archivos `0600`).
- Google Calendar: dos cuentas de Gmail (`personal` y `asistente`), una conexión y un inicio de sesión por cuenta.
- Interfaz propia con dos modos: chat (tipo Open WebUI) y HUD sci-fi de diseño original (este último con la voz, H5). No hacer fork de Open WebUI.
- Servidores MCP instalados desde `mcp/package-lock.json`, nunca con `npx -y`.
- Monday: el tablero **Asignaciones** (`config/monday_boards.yaml`) es el de tareas; "pendiente" = Estado distinto de Completada. Escritura solo ahí, solo `create_item`, `change_item_column_values`, `create_update` y `delete_item`, siempre con aprobación.
- Aprobaciones (HITL) y auditoría se adelantaron antes de Plaud (H3). Plaud es lo siguiente.

## Comandos

```sh
uv run asistente doctor --llm     # diagnóstico
uv run asistente tools            # herramientas reales por conector y su nivel
docker compose up -d --build      # app en http://127.0.0.1:8787
docker compose exec asistente asistente tools
```

Los comandos que piden `sudo` no funcionan desde la sesión del agente: dáselos al dueño para que los ejecute en su Terminal.
