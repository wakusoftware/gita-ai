---
name: verify
description: Verifica con evidencia fresca que un cambio en gita-ai funciona antes de declararlo listo. Usar después de cambiar código y antes de decir que algo está listo, arreglado, terminado o que "pasa"; antes de proponer un commit o cerrar una entrega. Corre ruff, pytest, typecheck/build del frontend, revisa el diff buscando pruebas debilitadas y, según lo tocado, evals con el modelo real y el contenedor Docker.
---

# Verify

**Regla:** ninguna afirmación de "listo", "arreglado" o "pasa" sin evidencia fresca de esta sesión. Tests verdes no bastan: una prueba debilitada también queda en verde.

## Procedimiento

1. **Gates automáticos.** Ejecuta `.claude/skills/verify/scripts/check.sh` (añade `--web` para forzar el frontend). Lee la salida completa y el código de salida. No lo resumas sin haberlo leído.
2. **Lee el diff:** `git status`, `git diff`, `git diff --staged`, y los archivos nuevos (`git ls-files --others --exclude-standard`).
3. **Busca pruebas debilitadas** en `tests/`:
   - asserts eliminados o cambiados a algo trivial (`assert True`, `is not None` donde antes había un valor);
   - `pytest.mark.skip`, `skipif` o `xfail` nuevos; `@pytest.mark.eval` puesto para sacar una prueba del flujo normal;
   - tolerancias, umbrales o tiempos límite más laxos; datos esperados cambiados para que coincidan con la salida;
   - fakes de `tests/fakes/` modificados para esconder un fallo real.
   Si encuentras uno, repórtalo como ❌ aunque todo esté verde.
4. **Gates condicionales** según los archivos tocados (mapa en [reference.md](reference.md)):
   - Llamadas al modelo, prompts, herramientas o conectores → `uv run pytest -m eval tests/evals/<área>` (usa el modelo real: avisa del costo y corre solo el área afectada).
   - `src/asistente/privacy/` o texto que sale al modelo → también `uv run asistente privacy preview "<texto con nombres, correos y montos>"` y las evals de privacidad/detector.
   - `Dockerfile`, `compose.yaml`, `sandbox/`, dependencias, `api/runtime.py` o cualquier cambio que se vaya a probar en la UI → `docker compose up -d --build`, `docker compose logs --tail=80 asistente` y `docker compose exec asistente asistente doctor`. `/api/status` exige sesión: comprueba en los logs que la app arrancó sin errores.
   - Cambios de auth, red, Docker o entrada externa → sugiere el skill `security-audit`.
   - Herramientas, políticas, secretos o llamadas al modelo → sugiere el skill `guardrails-review`.
5. **Reporte** con este formato exacto:

```
## Verificación
| Gate | Resultado | Evidencia |
|---|---|---|
| ruff | ✅ | All checks passed |
| pytest | ✅ | 412 passed, 0 failed (12.3 s) |
| web typecheck/build | ⏭️ no aplica | sin cambios en web/ |
| pruebas debilitadas | ✅ | ninguna en el diff |
| eval <área> | ❌ | 1 failed: test_x — <línea clave> |
| contenedor | ✅ | arrancó; doctor sin errores |

**No verificado:** <lo que no se pudo comprobar y por qué>
```

## Afirmación → evidencia

| Afirmación | Requiere | No basta |
|---|---|---|
| "Los tests pasan" | `pytest` de esta sesión con 0 failed | Una corrida anterior, o un solo archivo |
| "El bug está arreglado" | Una prueba que fallaba antes y ahora pasa | "El código se ve bien" |
| "La UI funciona" | `build` + contenedor reconstruido + logs limpios | Que `tsc` pase |
| "El modelo lo hace bien" | La eval del área con el modelo real | Pruebas con servidores simulados |
| "No filtra datos" | `privacy preview` y las evals de fuga | Leer el código de seudonimización |
| "Funciona en Docker" | `docker compose up -d --build` y logs | Que funcione en el host |

## Señales de alarma

Si estás por escribir "debería", "probablemente", "parece que funciona" o "listo" sin una tabla de verificación, detente y ejecuta los gates.

| Racionalización | Realidad |
|---|---|
| "Es un cambio de una línea" | Una línea también rompe imports y pruebas. Corre los gates. |
| "Ya lo corrí hace rato" | El código cambió después. La evidencia tiene que ser fresca. |
| "Las evals cuestan dinero" | Corre solo el área afectada, pero no las saltes en silencio: ponlo en "No verificado". |
| "Docker tarda" | El dueño prueba en el contenedor. Lo que no se probó ahí no está probado. |
