"""App del Dock: script generado, instalación e integridad del paquete, y arranque."""

import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from asistente import desktop

REPO = Path(__file__).resolve().parents[2]
mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="usa herramientas de macOS")


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / 'con "comillas" y espacios'
    (repo / "assets").mkdir(parents=True)
    (repo / "compose.yaml").touch()
    shutil.copy(REPO / desktop.ICON, repo / desktop.ICON)
    return repo


@mac_only
def test_install_builds_signed_app_and_is_repeatable(tmp_path):
    repo = _repo(tmp_path)
    dest = tmp_path / "Applications"
    desktop.install("Tars", repo, dest)
    app = desktop.install("Tars", repo, dest)  # reinstalar reemplaza la propia

    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == desktop.BUNDLE_ID
    assert info["CFBundleIconFile"] == "tars"
    assert (app / "Contents/Resources/tars.icns").exists()
    script = app / "Contents/Resources/launch.sh"
    assert subprocess.run(["zsh", "-n", str(script)]).returncode == 0
    assert subprocess.run(["codesign", "--verify", "--strict", str(app)]).returncode == 0


@mac_only
def test_install_never_replaces_a_foreign_app(tmp_path):
    foreign = tmp_path / "Applications/Tars.app"
    foreign.mkdir(parents=True)
    with pytest.raises(desktop.DesktopError, match="no la creó"):
        desktop.install("Tars", _repo(tmp_path), foreign.parent)
    assert foreign.exists()


def test_install_requires_the_project_folder(tmp_path):
    with pytest.raises(desktop.DesktopError, match="carpeta del proyecto"):
        desktop.install("Tars", tmp_path, tmp_path)


def test_dock_entry_points_to_the_app():
    xml = f"<plist>{desktop.dock_entry(Path('/Users/x/Applications/Tars.app'))}</plist>"
    data = plistlib.loads(xml.encode(), fmt=plistlib.FMT_XML)["tile-data"]["file-data"]
    assert data == {
        "_CFURLString": "file:///Users/x/Applications/Tars.app/",
        "_CFURLStringType": 15,
    }


def test_ensure_docker_opens_it_and_waits(monkeypatch):
    ready = iter([False, False, True])
    calls = []
    monkeypatch.setattr(desktop.shutil, "which", lambda _: "/usr/local/bin/docker")
    monkeypatch.setattr(desktop, "_docker_ready", lambda: next(ready))
    monkeypatch.setattr(desktop.time, "sleep", lambda _: None)

    def run(cmd, **_):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(desktop.subprocess, "run", run)
    desktop.ensure_docker(lambda _: None)
    assert calls == [["open", "-g", "-a", "Docker"]]


def test_ensure_docker_gives_up(monkeypatch):
    monkeypatch.setattr(desktop.shutil, "which", lambda _: "/usr/local/bin/docker")
    monkeypatch.setattr(desktop, "_docker_ready", lambda: False)
    monkeypatch.setattr(
        desktop.subprocess, "run", lambda cmd, **_: subprocess.CompletedProcess(cmd, 0)
    )
    with pytest.raises(desktop.DesktopError, match="no respondió"):
        desktop.ensure_docker(lambda _: None, wait_s=0)


@pytest.mark.parametrize(
    ("states", "restarts", "ok"),
    [
        ([{"listo": True, "memoria": True}], 0, True),
        # Arrancó antes que los embeddings: un reinicio lo arregla.
        ([{"listo": True, "memoria": False}, {"listo": True, "memoria": True}], 1, True),
        # Si los embeddings no funcionan, no entra en un bucle de reinicios.
        ([{"listo": True, "memoria": False}, {"listo": True, "memoria": False}], 1, True),
        ([{"listo": False, "error": "base de datos"}], 0, False),
        ([None], 0, False),
    ],
)
def test_settle_restarts_once_without_memory(monkeypatch, states, restarts, ok):
    pending = iter(states)
    calls = []
    monkeypatch.setattr(desktop, "wait_ready", lambda *_: next(pending))
    result = desktop.settle("http://x", lambda: calls.append(1) or 0, lambda _: None)
    assert (result, len(calls)) == (ok, restarts)
