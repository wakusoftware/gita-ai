---
name: close-milestone
description: Cierra un hito o una entrega de gita-ai con el ciclo obligatorio del dueño. Verifica, levanta el contenedor, entrega la lista de qué aprobar y qué probar, y espera el feedback; el commit se hace solo tras la aprobación. Uso /close-milestone <hito> [entrega n], por ejemplo /close-milestone H8 entrega 1.
disable-model-invocation: true
argument-hint: "<hito> [entrega n]"
---

# Cerrar hito: $ARGUMENTS

Ciclo obligatorio de CLAUDE.md, sección "Forma de trabajo con el dueño". No te saltes pasos.

## 1. Verificar

Usa el skill `verify` completo, incluidas las evals del área si se tocó el modelo, los prompts, las herramientas o los conectores. Si algún gate queda en ❌, para: arréglalo (con `systematic-debugging`) y vuelve a empezar.

Usa además `security-audit` en modo cambio (el diff del hito) y `guardrails-review` si el hito tocó herramientas, conectores, el modelo o secretos.

## 2. Levantar el contenedor

```sh
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 asistente
docker compose exec asistente asistente doctor
docker compose exec asistente asistente tools
```

Confirma que arrancó sin errores y que las herramientas nuevas aparecen con el nivel correcto. Si el dueño arranca con `uv run asistente up` porque hacen falta secretos, díselo y no intentes leer el Llavero.

## 3. Decirle al dueño qué aprobar y qué probar

Entrega una lista corta y concreta en este orden:

- **Resumen:** qué quedó hecho, en 3 a 6 viñetas con referencias a la spec, y las decisiones que tomaste.
- **Antes de probar:** solo los pasos que le tocan al dueño. Por ejemplo: pasos en Google Cloud, `uv run asistente secrets import …` para claves nuevas (nunca en `.env`), `asistente login plaud`, `asistente qwen start` o `asistente whisper start`. Los comandos con `sudo` se los das para que los ejecute en su Terminal.
- **Qué probar en http://127.0.0.1:8787:** de 3 a 6 pruebas, cada una con la pregunta o acción exacta y **el resultado esperado**. Incluye al menos una prueba de aprobación (una escritura que muestre la tarjeta) y una de privacidad si aplica.
- **Qué no se verificó:** lo que quedó en "No verificado" en el reporte de `verify`.

## 4. Esperar feedback

**Para aquí.** No hagas commit ni des el hito por cerrado. Si el dueño reporta problemas, corrígelos y vuelve al paso 1.

## 5. Commit (solo cuando el dueño apruebe explícitamente)

- Rama `development`, un commit por hito o entrega, con el formato de [commit-template.md](commit-template.md).
- Antes del commit: si hubo decisiones nuevas del dueño, actualiza "Decisiones vigentes" en `CLAUDE.md` y la sección correspondiente de `docs/especificacion.md`, con fecha.
- Agrega solo los archivos del hito (`git add <rutas>`), nunca `.env`, `secrets/` ni `data/`.
