# Mapa área → pruebas

Úsalo para elegir las pruebas unitarias y las evals mínimas según los archivos tocados. Las evals (`-m eval`) usan el modelo real con conectores simulados.

| Área (`src/asistente/…`) | Unitarias (`tests/unit/`) | Evals (`tests/evals/`) |
|---|---|---|
| `privacy/` | `test_privacy.py` | `test_privacy_eval.py`, `test_detector_eval.py` |
| `connectors/` (política, registro, loader, agenda, asignaciones) | `test_policy_registry.py`, `test_loader.py`, `test_calendar.py` | `test_calendar_eval.py`, `test_asignaciones_eval.py`, `test_injection_monday.py` |
| `carbonio/` | `test_carbonio.py` | `test_carbonio_eval.py` |
| `memory/` | `test_memory.py` | `test_memory_eval.py` |
| `knowledge/` | `test_knowledge.py` | `test_knowledge_eval.py` |
| `meetings/` (Plaud) | `test_meetings.py` | `test_meetings_eval.py` |
| `jobs/` | `test_jobs.py`, `test_turns.py` | `test_jobs_eval.py` |
| `research/` | `test_research.py` | `test_research_eval.py` |
| `web/` | `test_web.py` | `test_web_eval.py` |
| `sandbox/` | `test_sandbox.py` | `test_sandbox_eval.py` |
| `documents/` | `test_documents.py` | — |
| `voice/` | `test_voice.py`, `test_voice_latency.py`, `test_dictation.py` | `test_voice_eval.py` |
| `briefing/` | `test_briefing.py` | — |
| `agent/` (builder, supervisor, prompts) | `test_supervisor.py`, `test_approvals.py` | Todas las del área afectada. Un cambio de prompt afecta a todas: empieza por `test_injection_monday.py` y `test_privacy_eval.py`. |
| `api/` | `test_api.py`, `test_hud.py`, `test_turns.py` | — |
| `llm/` | `test_llm_factory.py` | Una eval corta por proveedor |
| `settings.py`, `keychain.py` | `test_settings.py`, `test_secrets.py` | — |
| `db.py`, almacenamiento | `test_storage.py` | — |

Comando típico: `uv run pytest -m eval tests/evals/test_privacy_eval.py -q`.

## Notas

- Las pruebas desactivan el Llavero (`ASISTENTE_KEYCHAIN=0`, en `tests/conftest.py`). Nunca uses cuentas reales en pruebas automáticas.
- Si cambias la extracción o la fragmentación del índice, sube `EXTRACTION_VERSION`. Si cambias el análisis de Plaud, sube `SYNC_VERSION`. Comprueba en el diff que se subieron.
- Frontend: `npm --prefix web run typecheck` y `npm --prefix web run build`. No hay pruebas de UI automáticas: la prueba real es el contenedor en http://127.0.0.1:8787.
