# Plantilla de commit de hito

```
<Hito> (entrega <n>): <resumen en una línea, en español>

[Decisión del dueño (AAAA-MM-DD): <si la hubo, una o dos líneas con el porqué>.]

- <Funcionalidad> (spec X.Y[, CU-NN]): <qué hace y cómo, en una o dos líneas>.
- <Funcionalidad>: <…>; <config/archivo.yaml> si añade configuración.
- Privacidad/seguridad: <qué pasa por la seudonimización, qué pide aprobación>.
- <Pruebas o evals nuevas, si son relevantes>.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
```

Ejemplo real (`c2846fe`):

```
H7 (entrega 3): modo HUD, menor latencia de voz y síntesis con ElevenLabs

- Modo HUD (spec 10.2): pantalla completa de diseño original con el orbe de voz,
  agenda de hoy, compromisos de las reuniones (Plaud, 60 días) y detalle de la última
  respuesta con las fuentes consultadas en vivo; /api/hud sin modelo.
- Síntesis por ElevenLabs (eleven_v4_turbo, voz venezolana Ligia Elena): primer audio
  en ~0,2 s; ELEVEN_API_KEY en el Llavero como Docker secret.
```

La línea en blanco después del asunto es obligatoria: sin ella, git une el asunto con el cuerpo.

Usa un heredoc para conservar los saltos de línea:

```sh
git commit -F - <<'EOF'
…
EOF
```
