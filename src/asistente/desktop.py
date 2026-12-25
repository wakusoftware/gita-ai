"""App de macOS para arrancar el asistente desde el Dock. Solo en la Mac, nunca en el contenedor.

`install` genera un applet de AppleScript (sin Xcode ni dependencias) que ejecuta
`asistente launch` en segundo plano, muestra el paso actual y, si algo falla, el registro.
La app no guarda secretos: `launch` los lee del Llavero, igual que `asistente up`.
"""

import plistlib
import shlex
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import httpx

BUNDLE_ID = "local.gita-ai.launcher"
ICON = Path("assets/tars.icns")
CHROME = Path("/Applications/Google Chrome.app")


class DesktopError(RuntimeError):
    pass


# --- arranque -----------------------------------------------------------------------


def _docker_ready() -> bool:
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=15).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def ensure_docker(echo: Callable[[str], None] = print, wait_s: int = 180) -> None:
    """Abre Docker Desktop si el motor no responde y espera a que esté listo."""
    if not shutil.which("docker"):
        raise DesktopError("Falta Docker Desktop.")
    if _docker_ready():
        return
    echo("Abriendo Docker Desktop…")
    if subprocess.run(["open", "-g", "-a", "Docker"], capture_output=True).returncode:
        raise DesktopError("No se pudo abrir Docker Desktop.")
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if _docker_ready():
            return
        time.sleep(2)
    raise DesktopError(f"Docker no respondió en {wait_s} s; ábrelo y vuelve a intentarlo.")


def wait_ready(url: str, echo: Callable[[str], None] = print, wait_s: int = 180) -> dict | None:
    """Espera a que el asistente termine de arrancar. Devuelve su /api/health, o None."""
    deadline = time.monotonic() + wait_s
    step = None
    while time.monotonic() < deadline:
        try:
            health = httpx.get(f"{url}/api/health", timeout=2).json()
            if health.get("listo") or health.get("error"):
                return health
            if health.get("paso") != step:
                step = health.get("paso")
                echo(f"{step}…")
        except (httpx.HTTPError, ValueError):
            pass
        time.sleep(1)
    return None


def settle(url: str, restart: Callable[[], int], echo: Callable[[str], None] = print) -> bool:
    """Espera el arranque y lo repite una vez si quedó sin memoria.

    Docker revive el contenedor al abrirse, a veces antes que los modelos locales, y el
    asistente solo comprueba los embeddings al iniciar. Llamar con los modelos ya en marcha.
    """
    health = wait_ready(url, echo)
    if health and health.get("listo") and health.get("memoria") is False:
        echo("Arrancó antes que los modelos locales: reiniciando el asistente…")
        if restart():
            return False
        health = wait_ready(url, echo)
    if health and health.get("error"):
        echo(f" ✗ {health['error']}")
    return bool(health and health.get("listo"))


def open_ui(url: str) -> None:
    """Ventana propia de Chrome (sin pestañas ni barra); sin Chrome, el navegador por omisión."""
    if CHROME.exists():
        cmd = ["open", "-na", str(CHROME), "--args", f"--app={url}"]
    else:
        cmd = ["open", url]
    subprocess.run(cmd, check=False)


# --- instalación --------------------------------------------------------------------


def launch_script(repo: Path) -> str:
    """Script que ejecuta el applet. Las apps del Dock no heredan el PATH de la terminal."""
    return f"""#!/bin/zsh
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
cd {shlex.quote(str(repo))} || exit 1
mkdir -p data
rm -f data/launcher.rc
uv run --frozen asistente launch > data/launcher.log 2>&1 < /dev/null
echo $? > data/launcher.rc.tmp && mv data/launcher.rc.tmp data/launcher.rc
"""


def _as_text(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def applet_source(name: str, repo: Path) -> str:
    data = repo / "data"
    return f"""
property appName : {_as_text(name)}
property logFile : {_as_text(str(data / "launcher.log"))}
property rcFile : {_as_text(str(data / "launcher.rc"))}

on run
    set progress total steps to -1
    set progress description to "Arrancando " & appName & "…"
    set progress additional description to "Preparando"
    set launcher to POSIX path of (path to resource "launch.sh")
    set launcherPid to do shell script "/bin/zsh " & quoted form of launcher & ¬
        " > /dev/null 2>&1 & echo $!"
    repeat while isRunning(launcherPid)
        delay 0.5
        try
            set lastLine to do shell script "tail -n 1 " & quoted form of logFile & " | cut -c 1-90"
            if lastLine is not "" then set progress additional description to lastLine
        end try
    end repeat
    set rc to "1"
    try
        set rc to do shell script "cat " & quoted form of rcFile
    end try
    if rc is not "0" then showError()
end run

on isRunning(launcherPid)
    try
        do shell script "kill -0 " & launcherPid
        return true
    on error
        return false
    end try
end isRunning

on showError()
    set detail to "Sin registro: revisa el permiso de la carpeta Documentos en Ajustes del Sistema."
    try
        set detail to do shell script "tail -n 6 " & quoted form of logFile
    end try
    activate
    set answer to display dialog detail with title (appName & " no pudo arrancar") ¬
        buttons {{"Ver registro", "Cerrar"}} default button "Cerrar" with icon caution
    if button returned of answer is "Ver registro" then
        do shell script "open -a TextEdit " & quoted form of logFile
    end if
end showError
"""


def _run(cmd: list[str]) -> None:
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode:
        raise DesktopError(f"{cmd[0]}: {(out.stderr or out.stdout).strip()}")


def _is_ours(app: Path) -> bool:
    try:
        with (app / "Contents/Info.plist").open("rb") as f:
            return plistlib.load(f).get("CFBundleIdentifier") == BUNDLE_ID
    except (OSError, plistlib.InvalidFileException):
        return False


def install(name: str, repo: Path, dest: Path | None = None) -> Path:
    """Genera `<name>.app` (por omisión en ~/Applications), con el icono y firma local."""
    repo = repo.resolve()
    if not (repo / "compose.yaml").exists() or not (repo / ICON).exists():
        raise DesktopError("Ejecuta el comando desde la carpeta del proyecto.")
    dest = dest or Path.home() / "Applications"
    target = dest / f"{name}.app"
    if target.exists() and not _is_ours(target):
        raise DesktopError(f"{target} ya existe y no la creó el asistente; no se modifica.")
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "applet.applescript"
        source.write_text(applet_source(name, repo), encoding="utf-8")
        app = Path(tmp) / f"{name}.app"
        _run(["osacompile", "-o", str(app), str(source)])
        resources = app / "Contents/Resources"
        (resources / "launch.sh").write_text(launch_script(repo), encoding="utf-8")
        shutil.copy(repo / ICON, resources / "tars.icns")
        # El applet trae su icono genérico también en Assets.car, que tendría prioridad.
        for extra in ("applet.icns", "Assets.car"):
            (resources / extra).unlink(missing_ok=True)
        plist = app / "Contents/Info.plist"
        info = plistlib.loads(plist.read_bytes())
        info.pop("CFBundleIconName", None)
        info |= {
            "CFBundleIdentifier": BUNDLE_ID,
            "CFBundleName": name,
            "CFBundleDisplayName": name,
            "CFBundleIconFile": "tars",
            "NSDocumentsFolderUsageDescription": "El proyecto del asistente está en Documentos.",
        }
        plist.write_bytes(plistlib.dumps(info))
        _run(["codesign", "--force", "--sign", "-", str(app)])
        dest.mkdir(parents=True, exist_ok=True)
        if target.exists():
            shutil.rmtree(target)
        shutil.move(app, target)
    return target


def dock_entry(app: Path) -> str:
    """Elemento de `persistent-apps` del Dock, en formato plist."""
    entry = {
        "tile-type": "file-tile",
        "tile-data": {"file-data": {"_CFURLString": f"{app.as_uri()}/", "_CFURLStringType": 15}},
    }
    xml = plistlib.dumps(entry).decode()
    return xml[xml.index("<dict>") : xml.rindex("</plist>")].strip()


def add_to_dock(app: Path) -> bool:
    """Fija la app en el Dock y lo reinicia. Devuelve False si ya estaba."""
    out = subprocess.run(["defaults", "export", "com.apple.dock", "-"], capture_output=True)
    if out.returncode:
        raise DesktopError("No se pudo leer la configuración del Dock.")
    uri = app.as_uri()
    for tile in plistlib.loads(out.stdout).get("persistent-apps", []):
        data = tile.get("tile-data", {}).get("file-data", {})
        if str(data.get("_CFURLString", "")).rstrip("/") == uri:
            return False
    _run(["defaults", "write", "com.apple.dock", "persistent-apps", "-array-add", dock_entry(app)])
    _run(["killall", "Dock"])
    return True
