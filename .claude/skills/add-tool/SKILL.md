---
name: add-tool
description: Receta para agregar una herramienta o un conector nuevo al asistente gita-ai, sea una herramienta MCP de un conector existente, un conector MCP nuevo o una herramienta nativa en Python. Cubre política, aprobación, fake, pruebas, inyección y eval. Usar al exponer una capacidad nueva al modelo o al habilitar herramientas de un servidor MCP.
---

# Agregar una herramienta

Antes de empezar, define:
- qué hace la herramienta;
- su nivel: `read`, `write` (siempre con aprobación) o `blocked`;
- si lee contenido externo, que podría traer inyección;
- qué datos devuelve al modelo, que deben ir seudonimizados.

## A. Herramienta de un servidor MCP (Monday, Calendar, Plaud o uno nuevo)

1. **Conector nuevo:** agrégalo en `config/connectors.yaml` con `zone`, `transport`, `auth` y `policy`. Para stdio, instala el paquete con una versión exacta en `mcp/package.json` y `npm --prefix mcp install --save-exact <paquete>@<versión>`, y apunta `command` a `mcp/node_modules/.bin/…`. Nunca uses `npx -y`. Los secretos se manejan con `env_token` desde el Llavero.
2. **Política:** clasifica **todas** las herramientas que publica el servidor en `config/policies/<conector>.yaml`. Lo no listado queda bloqueado, pero conviene dejarlo explícito en `blocked`, con un comentario que diga el porqué. Las herramientas `write` entran solas en la lista de aprobaciones (`connectors.write_tools()`).
3. **Alcance de escritura:** si la escritura debe limitarse a ciertos recursos, como pasa con los tableros de Monday, añade una barrera en el código del estilo de `src/asistente/connectors/write_guard.py`. Se aplica dos veces: al mostrar la tarjeta y antes de ejecutar.

## B. Herramienta nativa (Python)

1. Crea `build_<area>_tools(...)` en `src/asistente/<area>/tools.py` con `StructuredTool.from_function(coroutine=..., name=...)`. Toma como modelo `memory/tools.py` o `web/tools.py`. El nombre de la herramienta va en español, el código en inglés y los mensajes al usuario en español.
2. Conéctala en `src/asistente/api/runtime.py` (`tools += build_…`). Si escribe, agrégala a `approvals` en la misma función. Si va al supervisor, revisa `agent/supervisor.py`: los especialistas son de solo lectura.
3. Si devuelve texto que viene de fuera o del dueño, pasa el `PrivacyEngine` y seudonimiza la salida, como `build_memory_tools(bank, privacy)`.
4. Los valores configurables van en `config/<area>.yaml`, cargados con un modelo pydantic. No escribas en el código modelos, URLs, límites ni rutas.

## Pruebas (en ambos casos)

1. **Fake:** extiende o crea `tests/fakes/fake_<servicio>.py` (FastMCP por stdio, con datos fijos). Incluye a propósito un elemento con una instrucción inyectada y, si aplica, una herramienta sin clasificar, como hace `fake_monday.py`.
2. **Unitarias** en `tests/unit/test_<area>.py`:
   - nivel de la política (`tests/unit/test_policy_registry.py` como referencia);
   - la escritura pide aprobación y la barrera rechaza lo que está fuera de alcance;
   - la salida va seudonimizada;
   - los errores del servicio se convierten en un mensaje claro en español.
3. **Inyección:** si lee contenido externo, comprueba que una instrucción dentro del contenido no provoca una escritura sin aprobación. Toma como modelo `tests/evals/test_injection_monday.py`.
4. **Eval:** en `tests/evals/test_<area>_eval.py` (`@pytest.mark.eval`), comprueba que el modelo real elige la herramienta correcta con una pregunta típica del dueño.
5. `uv run asistente tools` muestra la herramienta con su nivel, y `docker compose exec asistente asistente tools` muestra lo mismo.

## Cierre

Usa `guardrails-review` y luego `verify`. Si la herramienta abre red, archivos o entrada externa nueva, usa también `security-audit`.
