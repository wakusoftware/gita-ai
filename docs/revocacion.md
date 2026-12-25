# Revocación de credenciales (objetivo: menos de 15 minutos)

Ante sospecha de que la Mac o una credencial está comprometida, en este orden:

| # | Credencial | Dónde revocar | Después |
|---|---|---|---|
| 1 | **Carbonio** (contraseña de dominio) | Cambiar la contraseña desde el webmail (https://webmail.bcv.org.ve → Configuración → Cuenta) o pedirlo a seguridad del BCV. Cierra todas las sesiones | `uv run asistente secrets import` con el valor nuevo en `.env` |
| 2 | **OpenAI** (`LLM_API_KEY` / `OPENAI_API_KEY`) | platform.openai.com → Project → API keys → *Revoke* | Crear una clave nueva en el mismo proyecto (con límite de gasto) |
| 3 | **Monday** (`MONDAY_API_TOKEN`) | Monday → avatar → Developers → My access tokens → *Regenerate* | Importar el token nuevo |
| 4 | **Google** (dos cuentas) | https://myaccount.google.com/permissions → quitar el acceso de la app de cada cuenta | `asistente compose run --rm -p 127.0.0.1:8788:8788 asistente asistente login calendar --account <id>` |
| 5 | **Clave de cifrado de Google** (`GOOGLE_TOKEN_KEY`) | Borrarla del Llavero (Acceso a Llaveros → `gita-ai`) | Borrar `secrets/google/*.json` (tokens) y volver a iniciar sesión en las dos cuentas |
| 6 | **Claves internas** (`WHISPER_API_KEY`, `PRIVACY_LLM_API_KEY`, `SANDBOX_API_KEY`) | Con el asistente detenido (`uv run asistente down`), borrarlas del Llavero | `uv run asistente up` genera otras |

Luego: `uv run asistente down`, revisar `GET /api/audit` en busca de actividad que no reconozcas y volver a arrancar con `uv run asistente up`.

Para cambiar un secreto sin incidentes: ponlo en `.env` y ejecuta `uv run asistente secrets import` (lo guarda en el Llavero y lo borra de `.env`).
