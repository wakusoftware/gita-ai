---
name: guardrails-review
description: Revisa que un cambio en gita-ai respete las reglas no negociables del proyecto, como seudonimización antes de OpenAI, política de herramientas con denegar por defecto, aprobación en escrituras, secretos en el Llavero y nada escrito a mano en el código. Usar al agregar o cambiar herramientas, conectores, políticas, prompts, llamadas al modelo, manejo de secretos, voz, búsqueda web o configuración de Docker, y antes de cerrar un hito.
---

# Revisión de guardrails

Revisa el diff (`git diff`, `git diff --staged` y los archivos nuevos) contra [checklist.md](checklist.md). Si el diff es grande, revisa primero lo que toca `connectors/`, `privacy/`, `agent/`, `api/runtime.py`, `llm/`, `voice/`, `web/`, `config/` y `compose.yaml`.

## Procedimiento

1. Para cada punto del checklist que aplique al diff, busca evidencia concreta: archivo y línea, o la salida de un comando como `grep` o `uv run asistente tools`.
2. Marca cada punto como ✅ (cumple, con evidencia), ❌ (no cumple, con archivo:línea y el riesgo) o ⏭️ (no aplica).
3. **No arregles en silencio.** Reporta primero. Si el dueño te pidió arreglar, haz cada corrección por separado y vuelve a pasar `verify`.
4. Si una regla parece estorbar a lo que se quiere construir, no la rodees: propón el cambio al dueño. Son decisiones suyas, registradas en CLAUDE.md, en la spec 11 y en la D17/D18.

## Formato del reporte

```
## Guardrails
| Regla | Resultado | Evidencia |
|---|---|---|
| Seudonimización | ✅ | nueva llamada usa `private_model` (src/…/x.py:42) |
| Política | ❌ | `nueva_tool` no está en config/policies/monday.yaml → queda bloqueada |
```
