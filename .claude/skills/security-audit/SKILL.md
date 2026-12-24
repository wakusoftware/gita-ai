---
name: security-audit
description: Auditoría de ciberseguridad de gita-ai, del proyecto completo o de un cambio. Cubre dependencias con CVE, secretos expuestos en el repo, código Python inseguro (bandit), API FastAPI (auth, CSRF, subidas), endurecimiento de Docker, inyección de prompts, SSRF, path traversal y XSS en el frontend. Usar cuando se pida revisar la seguridad, antes de cerrar un hito, o al tocar autenticación, red, Docker, subida o lectura de archivos, o entrada externa (correo, Monday, Plaud, web, documentos).
argument-hint: "[cambio|completo]"
---

# Auditoría de seguridad

Modo: `$ARGUMENTS`. Con `cambio` (por omisión si hay diff) se revisa solo lo que toca el diff, más el escaneo automático completo. Con `completo` se revisa todo el checklist sobre el repo entero.

## Procedimiento

1. **Escaneo automático:** ejecuta `.claude/skills/security-audit/scripts/scan.sh` y lee la salida completa. Corre pip-audit, npm audit (web y mcp), bandit, detect-secrets y comprobaciones del repo y de `secrets/`, todo con `uvx` y `npm`, sin instalar nada global. Si una herramienta falla por red, va como **no verificado**, nunca como aprobado.
2. **Revisión manual** con [checklist.md](checklist.md). En modo `cambio`, solo las secciones que toca el diff. Cada hallazgo lleva evidencia: archivo:línea, o el comando y su salida.
3. **Triage:** confirma cada hallazgo leyendo el código. Si es un falso positivo (por ejemplo, un `subprocess` de bandit con argumentos fijos), márcalo así y explica el porqué. No lo escondas.
4. **Pruebas de inyección:** si el cambio toca entrada externa o prompts, sugiere correr `uv run pytest -m eval tests/evals/test_injection_monday.py -q`. Usa el modelo real: avisa del costo antes.
5. **Reporte.** No arregles nada sin aprobación del dueño.

## Formato del reporte

```
## Auditoría de seguridad (<modo>, <fecha>)
### Escaneo automático
| Herramienta | Resultado | Resumen |
|---|---|---|
| pip-audit | ✅ / ❌ / ⚠️ no verificado | 0 vulnerabilidades |

### Hallazgos
| # | Severidad | Área | Hallazgo | Evidencia | Remediación |
|---|---|---|---|---|---|
| 1 | Alta | API | Ruta sin auth | src/asistente/api/app.py:123 | añadir `dependencies=auth` |

### Falsos positivos descartados
### No verificado
```

Severidades:
- **Crítica:** explotable desde fuera, o fuga de secretos o datos reales al modelo.
- **Alta:** escritura sin aprobación, o RCE/SSRF/traversal alcanzable.
- **Media:** defensa en profundidad ausente, o una CVE en una ruta usada.
- **Baja:** endurecimiento recomendado.
- **Informativa:** observación sin riesgo directo.

Contexto de amenaza: la app es local (127.0.0.1) y de un solo usuario, pero procesa contenido no confiable (correo, Monday, páginas web, transcripciones, documentos). Ese contenido puede intentar manipular al modelo para exfiltrar datos o escribir sin aprobación. Ese es el vector principal.
