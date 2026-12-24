---
name: systematic-debugging
description: Depuración sistemática para gita-ai, basada en la causa raíz y adaptada de obra/superpowers. Usar ante cualquier bug, prueba que falla, error en los logs del contenedor, respuesta incorrecta del asistente o comportamiento inesperado, antes de proponer o escribir un arreglo.
---

# Depuración sistemática

**Regla:** no se arregla nada sin haber encontrado la causa raíz. Arreglar el síntoma cuenta como fallo.

Sigue las fases en orden. No pases a la siguiente sin terminar la anterior.

## Fase 1 — Causa raíz

1. Lee el error completo: la traza entera y la primera excepción, no solo la última línea.
2. Reprodúcelo de forma fiable. Una prueba es lo mejor (`uv run pytest tests/unit/test_x.py::test_y -x -q`). Si no puedes, usa un comando o un paso concreto en la UI. Si no se reproduce, no adivines: junta más datos.
3. Revisa qué cambió: `git diff`, `git log --oneline -10`, `git stash` para comparar si hace falta.
4. Identifica la capa que falla. Este sistema tiene muchas fronteras, así que instrumenta cada una antes de suponer: UI → API → turno del agente → seudonimización → modelo → política o aprobación → conector (MCP o nativo) → servicio externo. Consulta [where-to-look.md](where-to-look.md).
5. Sigue el dato hacia atrás, desde donde aparece mal hasta donde se origina.

## Fase 2 — Comparar con lo que funciona

Busca en el repo un caso parecido que sí funcione: otro conector, otra herramienta, la misma ruta en el host o en el contenedor, el fake o el servidor real. Anota **todas** las diferencias, no solo la que esperas encontrar.

## Fase 3 — Una hipótesis a la vez

Escríbela antes de tocar nada: "Creo que la causa es X porque Y". Pruébala con el cambio o el experimento más pequeño posible, cambiando una sola variable cada vez. Si no se confirma, descártala y formula otra. No acumules cambios.

## Fase 4 — Arreglo

1. Escribe primero una prueba que falle por la causa raíz y comprueba que falla por el motivo esperado.
2. Haz un solo arreglo, en la causa y no en el síntoma.
3. Comprueba que la prueba pasa, y luego usa el skill `verify`.
4. **Si llevas 3 arreglos fallidos, para.** Probablemente el problema es de diseño o de supuestos. Explícale al dueño qué probaste y qué descartaste antes de intentar otra cosa.

## Racionalizaciones

| Excusa | Realidad |
|---|---|
| "Es obvio, lo arreglo rápido" | Lo obvio suele ser el síntoma. Reprodúcelo primero. |
| "Le pongo un try/except y ya" | Eso esconde el error. Aquí además puede esconder una fuga de privacidad o un permiso. |
| "Subo el timeout" o "agrego un reintento" | Solo si probaste que la causa es la latencia, por ejemplo el 503 conocido de Carbonio. |
| "Funciona en mi máquina" | El dueño usa el contenedor. Compara el host con Docker. |
| "El modelo es aleatorio" | Revisa primero qué recibió: el prompt, las herramientas expuestas y el texto seudonimizado. |
