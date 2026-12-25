"""CLI del asistente: diagnóstico, inicio de sesión de conectores y arranque."""

import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import typer
from pydantic import ValidationError

from asistente import logs
from asistente.settings import LLMProvider, Settings

app = typer.Typer(help="Asistente ejecutivo de IA.", no_args_is_help=True)

MIN_PYTHON = (3, 12)
MIN_NODE = 20


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


def _check_python() -> Check:
    v = sys.version_info
    ok = (v.major, v.minor) >= MIN_PYTHON
    detail = f"{v.major}.{v.minor}.{v.micro}"
    if not ok:
        detail += " — se requiere 3.12 o superior (uv python install 3.12)"
    return Check("Python", ok, detail)


def _check_node() -> Check:
    node = shutil.which("node")  # los servidores MCP corren con node desde mcp/node_modules
    if not node:
        return Check("Node.js", False, "no encontrado — instala Node 20+ (brew install node)")
    out = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip()
    match = re.match(r"v(\d+)", out)
    ok = bool(match) and int(match.group(1)) >= MIN_NODE
    return Check("Node.js", ok, out if ok else f"{out} — se requiere v{MIN_NODE} o superior")


def _check_env_file() -> Check:
    if Path(".env").exists():
        return Check(".env", True, "presente")
    # En Docker la configuración llega como variables de entorno (env_file de compose).
    if os.environ.get("LLM_PROVIDER"):
        return Check("Configuración", True, "desde variables de entorno")
    return Check(".env", False, "no existe — copia .env.example a .env y complétalo")


def _check_llm_config(settings: Settings) -> list[Check]:
    checks = [
        Check("LLM_MODEL", bool(settings.llm_model), settings.llm_model or "falta"),
        Check("LLM_MODEL_FAST", bool(settings.llm_model_fast), settings.llm_model_fast or "falta"),
    ]
    needs_key = settings.llm_provider is not LLMProvider.OPENAI_COMPATIBLE
    has_key = bool(settings.llm_api_key) or (
        settings.llm_provider is LLMProvider.OPENAI and bool(settings.openai_api_key)
    )
    if needs_key:
        checks.append(Check("LLM_API_KEY", has_key, "definida" if has_key else "falta"))
    return checks


def _check_voice(settings: Settings) -> Check | None:
    if not settings.voice_enabled:
        return None
    # La síntesis va por el proveedor elegido (ElevenLabs u OpenAI); el dictado es local.
    if settings.tts_provider == "elevenlabs":
        ok, var = bool(settings.eleven_api_key), "ELEVEN_API_KEY"
    else:
        ok, var = bool(settings.openai_key), "OPENAI_API_KEY"
    detail = f"{var} definida" if ok else f"falta {var} (o pon VOICE_ENABLED=false)"
    return Check("Clave de voz", ok, detail)


def _check_data_dir(settings: Settings) -> Check:
    try:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        probe = settings.data_dir / ".probe"
        probe.write_text("ok")
        probe.unlink()
        return Check("Carpeta de datos", True, str(settings.data_dir.resolve()))
    except OSError as exc:
        return Check("Carpeta de datos", False, f"no se puede escribir: {exc}")


CARBONIO_MISSING = (
    "faltan CARBONIO_USER_NAME o CARBONIO_PASSWORD: escríbelos en .env y ejecuta "
    "`uv run asistente secrets import`"
)


def _check_carbonio(settings: Settings) -> list[Check]:
    if not settings.carbonio_webmail_url:
        return []
    import asyncio

    from asistente.carbonio.client import CarbonioError
    from asistente.carbonio.connector import start_carbonio
    from asistente.connectors.auth import MissingCredential

    async def probe() -> list[Check]:
        try:
            c = await start_carbonio(settings)
        except MissingCredential:
            # Instalación nueva: se dice qué falta, sin traza (H9).
            return [Check("Carbonio", False, CARBONIO_MISSING)]
        except CarbonioError as exc:
            return [Check("Carbonio", False, str(exc))]
        try:
            files_ok = await c.files.is_inside(c.files.root_id)
            return [
                Check("Carbonio sesión", True, c.client.email or "ok"),
                Check("Carbonio correo", c.mail_problem is None, c.mail_problem or "disponible"),
                Check(
                    "Carbonio Files (tars)", files_ok, "accesible" if files_ok else "no accesible"
                ),
            ]
        finally:
            await c.aclose()

    return asyncio.run(probe())


def _check_qwen(settings: Settings) -> list[Check]:
    import asyncio
    import time

    from asistente.privacy.engine import build_privacy

    engine = build_privacy(settings)
    if not engine.enabled:
        return [Check("Privacidad", True, "desactivada")]
    if engine.detector.name != "qwen":
        return [Check("Privacidad", True, f"detector {engine.detector.name}")]

    async def probe() -> list[Check]:
        d = engine.detector
        try:
            if not await d.health():
                return [Check("Qwen local", False, f"{d.last_error} — `asistente qwen start`")]
            start = time.monotonic()
            found = await d.detect("Reunión con Teresa Rodríguez de Estratek el lunes.")
            ms = int((time.monotonic() - start) * 1000)
            ok = not d.degraded and any("Teresa" in v for v, _ in found)
            detail = f"{d.config.model} · {ms} ms · {found}" if ok else str(d.last_error or found)
            return [Check("Qwen local", ok, detail)]
        finally:
            await d.aclose()

    return asyncio.run(probe())


def _check_embeddings(settings: Settings) -> list[Check]:
    import asyncio

    from asistente.memory.embeddings import LocalEmbeddings

    key = settings.privacy_llm_api_key
    emb = LocalEmbeddings(
        settings.embeddings_base_url,
        key.get_secret_value() if key else None,
        settings.embeddings_model,
        settings.embeddings_dims,
        timeout_s=10,
    )

    async def probe() -> list[Check]:
        try:
            ok, detail = await emb.health()
            return [Check("Embeddings locales", ok, detail)]
        finally:
            await emb.aclose()

    return asyncio.run(probe())


def _ping_models(settings: Settings) -> list[Check]:
    from asistente.llm.factory import ModelConfigError, build_chat_model

    checks = []
    for tier in ("main", "fast"):
        label = f"Modelo {tier} ({settings.llm_provider.value})"
        try:
            profile = build_chat_model(settings, tier)
            reply = profile.model.invoke("Responde solo con la palabra: listo")
            text = str(reply.content).strip()[:60]
            checks.append(Check(label, True, f"{profile.name} → {text!r}"))
        except ModelConfigError as exc:
            checks.append(Check(label, False, str(exc)))
        except Exception as exc:  # noqa: BLE001 - se reporta cualquier fallo del proveedor
            checks.append(Check(label, False, f"error del proveedor: {exc}"))
    return checks


def _print(checks: list[Check]) -> bool:
    for c in checks:
        mark = typer.style("✓", fg="green") if c.ok else typer.style("✗", fg="red")
        typer.echo(f" {mark} {c.name}: {c.detail}")
    return all(c.ok for c in checks)


@app.command()
def doctor(
    llm: bool = typer.Option(False, "--llm", help="Envía un mensaje de prueba al modelo."),
) -> None:
    """Verifica el entorno e imprime qué falta."""
    checks = [_check_python(), _check_node(), _check_env_file()]
    try:
        settings = Settings()
    except ValidationError as exc:
        _print(checks)
        for err in exc.errors():
            typer.echo(typer.style(f" ✗ Configuración: {err['msg']}", fg="red"))
        raise typer.Exit(1) from None

    checks += _check_llm_config(settings)
    voice = _check_voice(settings)
    if voice:
        checks.append(voice)
    checks.append(_check_data_dir(settings))
    checks += _check_carbonio(settings)
    checks += _check_qwen(settings)
    checks += _check_embeddings(settings)
    if llm:
        checks += _ping_models(settings)

    if _print(checks):
        typer.echo("Todo listo.")
    else:
        typer.echo("Hay puntos pendientes (✗).")
        raise typer.Exit(1)


def _pending(milestone: str) -> None:
    typer.echo(f"Disponible a partir del hito {milestone}.")
    raise typer.Exit(2)


LEVEL_COLORS = {"read": "green", "write": "yellow", "blocked": "red"}


async def _list_tools(settings: Settings) -> None:
    from asistente.connectors.loader import ConnectorManager
    from asistente.connectors.policy import Level
    from asistente.connectors.registry import load_registry

    manager = ConnectorManager(settings, settings.llm_zone, frozenset(Level))
    try:
        await manager.start(load_registry(settings.config_dir))
    finally:
        await manager.aclose()

    for status in manager.status.values():
        typer.echo(
            typer.style(f"\n{status.name}", bold=True) + f" — {status.state}: {status.detail}"
        )
        for tool in sorted(status.tools, key=lambda t: (t.level, t.name)):
            level = typer.style(f"{tool.level.value:8}", fg=LEVEL_COLORS[tool.level.value])
            note = "" if tool.classified else typer.style("  (sin clasificar)", fg="magenta")
            typer.echo(f"  {level} {tool.name}{note}")
        if status.unclassified:
            typer.echo(
                f"  ⚠ {len(status.unclassified)} sin clasificar: se tratan como bloqueadas. "
                "Clasifícalas en su política."
            )


@app.command()
def tools() -> None:
    """Lista herramientas reales por conector y su nivel en la política."""
    import asyncio

    asyncio.run(_list_tools(Settings()))


@app.command()
def run() -> None:
    """Arranca el backend y la interfaz."""
    import uvicorn

    settings = Settings()
    logs.setup(settings.log_level)
    typer.echo(f"{settings.assistant_name} en http://127.0.0.1:{settings.app_port}")
    uvicorn.run(
        "asistente.api.app:app_factory",
        factory=True,
        host=settings.app_host,
        port=settings.app_port,
        log_level=settings.log_level.lower(),
    )


@app.command("sandbox-manager")
def sandbox_manager(port: int = typer.Option(8080, help="Puerto interno del compose")) -> None:
    """Gestor del sandbox de código (servicio `sandbox` del compose; spec 7.8)."""
    import uvicorn

    from asistente.sandbox.service import create_manager

    settings = Settings()
    logging.basicConfig(level=settings.log_level)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # cada llamada a Docker, no
    uvicorn.run(create_manager(settings), host="0.0.0.0", port=port, log_level="warning")


@app.command()
def login(
    connector: str = typer.Argument(..., help="calendar | plaud"),
    account: str = typer.Option(None, "--account", "-a", help="Cuenta de Google (calendar)"),
) -> None:
    """Inicia sesión OAuth de un conector (una vez por cuenta de Google)."""
    if connector == "plaud":
        _login_plaud()
        return
    if connector != "calendar":
        typer.echo("Conectores con inicio de sesión: calendar | plaud")
        raise typer.Exit(1)
    from asistente.connectors.google_oauth import GoogleAuthError
    from asistente.connectors.loader import google_auth_for
    from asistente.connectors.registry import load_registry

    settings = Settings()
    spec = next((s for s in load_registry(settings.config_dir) if s.name == "calendar"), None)
    if spec is None or not spec.accounts:
        typer.echo("No hay cuentas de calendario en config/connectors.yaml.")
        raise typer.Exit(1)
    ids = [a.id for a in spec.accounts]
    if account not in ids:
        typer.echo(f"Indica la cuenta con --account: {' | '.join(ids)}")
        raise typer.Exit(1)

    target = next(a for a in spec.accounts if a.id == account)
    others = {
        e
        for a in spec.accounts
        if a.id != account and (e := google_auth_for(spec, a, settings).email())
    }
    auth = google_auth_for(spec, target, settings)
    typer.echo(f"Inicio de sesión de Google para la cuenta '{target.label}'.")
    try:
        # En el contenedor se escucha en 0.0.0.0; el navegador vuelve a 127.0.0.1:<puerto>.
        email = auth.login(settings.oauth_callback_port, bind_addr=settings.app_host, taken=others)
    except GoogleAuthError as exc:
        typer.echo(typer.style(f"✗ {exc}", fg="red"))
        raise typer.Exit(1) from None
    typer.echo(typer.style(f"✓ Sesión guardada para {email} ({auth.token_file}).", fg="green"))


def _login_plaud() -> None:
    """Corre `plaud-mcp login` con un HOME temporal y sella la sesión en secrets/plaud.json."""
    import tempfile

    from asistente.connectors.loader import sealed_home_for
    from asistente.connectors.registry import load_registry

    settings = Settings()
    spec = next((s for s in load_registry(settings.config_dir) if s.name == "plaud"), None)
    store = sealed_home_for(spec, settings) if spec else None
    if spec is None or store is None or not spec.command:
        typer.echo("Plaud no está configurado en config/connectors.yaml.")
        raise typer.Exit(1)
    if not settings.google_token_key:
        typer.echo("Falta GOOGLE_TOKEN_KEY en el Llavero: la sesión no se guardaría cifrada.")
        raise typer.Exit(1)
    if not sys.stdin.isatty():
        typer.echo("Ejecuta este comando en una Terminal interactiva (Plaud pide confirmar).")
        raise typer.Exit(1)
    with tempfile.TemporaryDirectory(prefix="plaud-login-") as tmp:
        os.chmod(tmp, 0o700)
        env = {**os.environ, **spec.env, "HOME": tmp}
        typer.echo("Se abrirá el navegador para entrar a Plaud. Al volver, escribe 'yes'.")
        code = subprocess.call([spec.command, "login"], env=env)
        if code != 0:
            typer.echo(typer.style("✗ El inicio de sesión de Plaud no terminó.", fg="red"))
            raise typer.Exit(1)
        saved = store.seal_from(Path(tmp))
    if not saved:
        typer.echo(typer.style("✗ Plaud no guardó ninguna sesión.", fg="red"))
        raise typer.Exit(1)
    typer.echo(typer.style(f"✓ Sesión de Plaud sellada en {store.bundle}.", fg="green"))
    typer.echo("Reinicia el asistente: uv run asistente up")


secrets_app = typer.Typer(help="Secretos en el Llavero de macOS (11.1).", no_args_is_help=True)
app.add_typer(secrets_app, name="secrets")


def _require_keychain() -> None:
    from asistente import keychain

    if not keychain.available():
        typer.echo("El Llavero solo está disponible en la Mac (macOS) y con ASISTENTE_KEYCHAIN≠0.")
        raise typer.Exit(1)


@secrets_app.command("import")
def secrets_import(
    env_file: Path = typer.Option(Path(".env"), help="Archivo .env a migrar"),
) -> None:
    """Pasa los secretos de .env al Llavero, los verifica y los borra de .env."""
    from asistente import keychain

    _require_keychain()
    imported, empty = keychain.import_from_env(env_file)
    for var in imported:
        typer.echo(typer.style(f" ✓ {var} → Llavero (borrado de {env_file})", fg="green"))
    for var in empty:
        typer.echo(f" · {var}: no estaba en .env ni en el Llavero")
    typer.echo("Listo. Usa `uv run asistente up` para arrancar con los secretos del Llavero.")


@secrets_app.command("status")
def secrets_status() -> None:
    """Indica qué secretos están en el Llavero (sin mostrarlos)."""
    from asistente import keychain

    _require_keychain()
    for var in keychain.SECRET_VARS:
        ok = bool(keychain.get(var))
        mark = typer.style("✓", fg="green") if ok else typer.style("·", fg="yellow")
        typer.echo(f" {mark} {var}: {'en el Llavero' if ok else 'no está'}")


@secrets_app.command("seal-google")
def secrets_seal_google() -> None:
    """Cifra en disco los clientes y tokens de Google que sigan en claro."""
    from asistente.connectors.loader import google_auth_for
    from asistente.connectors.registry import load_registry

    settings = Settings()
    if not settings.google_token_key:
        typer.echo("Falta GOOGLE_TOKEN_KEY (ejecuta primero `asistente secrets import`).")
        raise typer.Exit(1)
    spec = next((s for s in load_registry(settings.config_dir) if s.name == "calendar"), None)
    for account in spec.accounts if spec else []:
        done = google_auth_for(spec, account, settings).seal_files()
        typer.echo(f" ✓ {account.id}: {', '.join(done) if done else 'ya estaba cifrado'}")


privacy_app = typer.Typer(help="Privacidad frente al modelo (11.2).", no_args_is_help=True)
app.add_typer(privacy_app, name="privacy")


@privacy_app.command("preview")
def privacy_preview(text: str = typer.Argument(..., help="Texto a revisar")) -> None:
    """Muestra qué recibiría el modelo y la tabla de fichas, sin enviar nada."""
    import asyncio
    import time

    from asistente.privacy.engine import TOKEN_RE, build_privacy

    settings = Settings()
    engine = build_privacy(settings)
    if not engine.enabled:
        typer.echo("La privacidad está desactivada (PRIVACY_ENABLED o config/privacy.yaml).")
    vault = engine.vault("preview")

    async def run() -> tuple[str, int]:
        start = time.monotonic()
        try:
            await engine.aregister([text], vault)
            return engine.pseudonymize(text, vault, ner=False), int(
                (time.monotonic() - start) * 1000
            )
        finally:
            if hasattr(engine.detector, "aclose"):
                await engine.detector.aclose()

    out, ms = asyncio.run(run())
    status = engine.detector.status()
    detector = status["detector"] + (" → respaldo spaCy" if status.get("degraded") else "")
    typer.echo(typer.style(f"\nDetector: {detector} ({status['model']}) · {ms} ms", bold=True))
    if status.get("error"):
        typer.echo(f"  {status['error']}")
    typer.echo(typer.style("\nLo que recibiría el modelo:", bold=True))
    typer.echo(out)
    used = sorted({m.group(0) for m in TOKEN_RE.finditer(out)} & set(vault.real))
    if used:
        typer.echo(typer.style("\nFichas:", bold=True))
        for token in used:
            typer.echo(f"  {token:<20} {vault.real[token]}")


@app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def compose(ctx: typer.Context) -> None:
    """`docker compose …` con los secretos del Llavero como Docker secrets."""
    from asistente import keychain

    _require_keychain()
    raise typer.Exit(keychain.compose(list(ctx.args)))


def _qwen_needed(settings: Settings) -> bool:
    from asistente.privacy.engine import PrivacyConfig

    config = PrivacyConfig.load(settings.config_dir)
    return settings.privacy_enabled and config.enabled and config.detector == "qwen"


def _local_servers(settings: Settings, only: str | None = None) -> list:
    """Servidores llama.cpp locales que corresponde levantar: detector y embeddings."""
    from asistente.privacy import qwen_server

    servers = []
    if _qwen_needed(settings):
        servers.append(qwen_server.ServerConfig.load(settings.config_dir))
    emb = qwen_server.ServerConfig.load_embeddings(settings.config_dir)
    if emb:
        servers.append(emb)
    return [s for s in servers if only in (None, s.name)]


def _qwen_start(settings: Settings, only: str | None = None) -> None:
    from asistente import keychain
    from asistente.privacy import qwen_server

    keychain.ensure_generated()
    for cfg in _local_servers(settings, only):
        try:
            msg = qwen_server.start(cfg, keychain.get("PRIVACY_LLM_API_KEY"), settings.data_dir)
            typer.echo(f" ✓ {msg}")
        except qwen_server.QwenServerError as exc:
            typer.echo(f" ✗ {cfg.alias}: {exc}")
            if cfg.name == "qwen":
                typer.echo("   El asistente arranca con spaCy de respaldo (privacidad degradada).")
            else:
                typer.echo("   El asistente arranca sin memoria ni búsqueda semántica.")


def _qwen_stop(settings: Settings, only: str | None = None) -> None:
    from asistente.privacy import qwen_server

    for name in ("qwen", "embeddings"):
        if only in (None, name) and qwen_server.stop(settings.data_dir, name):
            typer.echo(f" ✓ {name} detenido")


def _start_all(settings: Settings, build: bool) -> int:
    """Modelos locales, Docker y contenedores, hasta que la interfaz esté lista."""
    from asistente import desktop, keychain

    keychain.ensure_generated()
    # Antes que Docker: al abrirse, revive el contenedor, que busca los modelos al iniciar.
    _qwen_start(settings)
    _whisper_start(settings)
    try:
        desktop.ensure_docker(typer.echo)
    except desktop.DesktopError as exc:
        typer.echo(f" ✗ {exc}")
        return 1
    typer.echo("Arrancando los contenedores…")
    code = keychain.compose(["up", "-d", *(["--build"] if build else [])])
    if code:
        return code
    url = f"http://127.0.0.1:{settings.app_port}"
    if not desktop.settle(url, lambda: keychain.compose(["restart", "asistente"]), typer.echo):
        typer.echo(f" ✗ El asistente no terminó de arrancar en {url}.")
        return 1
    return 0


@app.command()
def up() -> None:
    """Arranca los modelos locales (privacidad, embeddings) y el contenedor."""
    _require_keychain()
    raise typer.Exit(_start_all(Settings(), build=True))


@app.command()
def launch() -> None:
    """Arranca lo que falte, sin reconstruir la imagen, y abre la interfaz (app del Dock)."""
    from asistente import desktop

    _require_keychain()
    settings = Settings()
    code = _start_all(settings, build=False)
    if code:
        raise typer.Exit(code)
    desktop.open_ui(f"http://127.0.0.1:{settings.app_port}")
    typer.echo(" ✓ Listo")


@app.command("install-app")
def install_app(
    dock: bool = typer.Option(False, "--dock", help="Además, la fija en el Dock (lo reinicia)"),
) -> None:
    """Crea la app de macOS que arranca el asistente, en ~/Applications."""
    from asistente import desktop

    _require_keychain()
    try:
        path = desktop.install(Settings().assistant_name, Path.cwd())
        typer.echo(f" ✓ {path}")
        if dock:
            added = desktop.add_to_dock(path)
            typer.echo(" ✓ Fijada en el Dock" if added else " ✓ Ya estaba en el Dock")
    except desktop.DesktopError as exc:
        typer.echo(f" ✗ {exc}")
        raise typer.Exit(1) from exc


@app.command()
def down() -> None:
    """Detiene el contenedor y los modelos locales."""
    from asistente import keychain

    code = keychain.compose(["down"])
    _qwen_stop(Settings())
    _whisper_stop(Settings())
    raise typer.Exit(code)


def _whisper_start(settings: Settings) -> None:
    from asistente import keychain
    from asistente.privacy.qwen_server import QwenServerError
    from asistente.voice import whisper_server

    keychain.ensure_generated()
    cfg = whisper_server.WhisperConfig.load(settings.config_dir)
    try:
        msg = whisper_server.start(cfg, keychain.get("WHISPER_API_KEY"), settings.data_dir)
        typer.echo(f" ✓ {msg}")
    except QwenServerError as exc:
        typer.echo(f" ✗ dictado local: {exc}")
        typer.echo("   El asistente arranca sin dictado (el botón del micrófono queda apagado).")


def _whisper_stop(settings: Settings) -> None:
    from asistente.voice import whisper_server

    if whisper_server.stop(settings.data_dir):
        typer.echo(" ✓ whisper detenido")


whisper_app = typer.Typer(help="Dictado local con whisper.cpp (spec 8.3).")
app.add_typer(whisper_app, name="whisper", no_args_is_help=True)


@whisper_app.command("start")
def whisper_start() -> None:
    """Arranca whisper-server en la Mac (descarga el modelo la primera vez)."""
    _require_keychain()
    _whisper_start(Settings())


@whisper_app.command("stop")
def whisper_stop() -> None:
    _whisper_stop(Settings())


@whisper_app.command("status")
def whisper_status() -> None:
    from asistente import keychain
    from asistente.voice import whisper_server

    cfg = whisper_server.WhisperConfig.load(Settings().config_dir)
    ok = whisper_server.healthy(cfg, keychain.get("WHISPER_API_KEY") or "")
    typer.echo(f"{'✓' if ok else '✗'} whisper ({cfg.file}) en {cfg.url}")


qwen_app = typer.Typer(help="Modelos locales en llama.cpp: detector Qwen y embeddings.")
app.add_typer(qwen_app, name="qwen", no_args_is_help=True)

ONLY = typer.Option(None, "--solo", help="qwen | embeddings (por defecto, ambos)")


@qwen_app.command("start")
def qwen_start(only: str | None = ONLY) -> None:
    """Arranca los servidores locales (descarga los modelos la primera vez)."""
    _require_keychain()
    _qwen_start(Settings(), only)


@qwen_app.command("stop")
def qwen_stop(only: str | None = ONLY) -> None:
    """Detiene los servidores locales lanzados por el asistente."""
    _qwen_stop(Settings(), only)


@qwen_app.command("status")
def qwen_status() -> None:
    """Indica si Qwen y los embeddings responden, con una prueba de cada uno."""
    settings = Settings()
    raise typer.Exit(0 if _print(_check_qwen(settings) + _check_embeddings(settings)) else 1)


@app.command()
def briefing() -> None:
    """Genera el briefing ahora (dentro del contenedor: `docker compose exec asistente
    asistente briefing`) y muestra el resumen."""
    import asyncio

    from asistente.api.runtime import start_runtime

    async def run() -> dict | None:
        rt = await start_runtime(Settings())
        try:
            return await rt.briefing.generate() if rt.briefing else None
        finally:
            await rt.aclose()

    content = asyncio.run(run())
    if content is None:
        typer.echo("El briefing no está disponible.")
        raise typer.Exit(1)
    dia, proyectos = content["dia"], content["proyectos"] or {}
    typer.echo(f"Briefing del {content['fecha']}")
    if content.get("destacado"):
        typer.echo(f"\n{content['destacado']}\n")
    typer.echo(f"Reuniones hoy: {len(dia['agenda'].get('eventos', []))}")
    typer.echo(f"Asignaciones vencidas: {dia['asignaciones'].get('vencidas_total', '—')}")
    typer.echo(f"Para preparar: {len(content['preparar'])}")
    typer.echo(f"Proyectos en riesgo o con atención: {proyectos.get('en_riesgo_total', '—')}")
    typer.echo(f"Cambios desde el último briefing: {len(proyectos.get('cambios') or [])}")


@app.command()
def wipe() -> None:
    """Borra los datos locales, con confirmación."""
    _pending("H7")


if __name__ == "__main__":
    app()
