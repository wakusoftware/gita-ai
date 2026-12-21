"""Servidor de dictado local (spec 8.3): whisper.cpp (`whisper-server`) nativo en la Mac, con
Metal. Solo en el host, como Qwen y los embeddings (privacy/qwen_server.py).

whisper-server no tiene clave de acceso: escucha solo en 127.0.0.1 y la ruta de inferencia
lleva un secreto del Llavero (`WHISPER_API_KEY`), así que otro proceso local no puede usarlo
sin conocerlo. La página de prueba que trae el servidor queda desactivada (carpeta vacía).
"""

import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
import yaml

from asistente.privacy.qwen_server import QwenServerError, fetch

NAME = "whisper"


@dataclass
class WhisperConfig:
    file: str = "ggml-large-v3-turbo-q8_0.bin"
    download_url: str = ""
    models_dir: Path = Path("~/Library/Caches/gita-ai/models").expanduser()
    port: int = 8791
    idioma: str = "es"
    hilos: int = 4
    max_segundos: int = 120
    terminos: str = ""
    acento_voz: str = ""  # acento de la respuesta hablada (8.2); vacío = el de speech.ACCENT

    @classmethod
    def load(cls, config_dir: Path) -> "WhisperConfig":
        path = config_dir / "voice.yaml"
        data = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}
        d = dict(data.get("dictado") or {})
        if (data.get("respuesta_hablada") or {}).get("acento"):
            d["acento_voz"] = data["respuesta_hablada"]["acento"]
        fields = cls.__dataclass_fields__
        values = {k: v for k, v in d.items() if k in fields and v is not None}
        if "models_dir" in values:
            values["models_dir"] = Path(str(values["models_dir"])).expanduser()
        return cls(**values)

    @property
    def model_path(self) -> Path:
        return self.models_dir / self.file

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


def inference_path(api_key: str) -> str:
    return f"/inference-{api_key}"


def healthy(cfg: WhisperConfig, api_key: str) -> bool:
    """Modelo cargado (/health) y escuchando en la ruta secreta (un POST vacío no es 404)."""
    try:
        if httpx.get(f"{cfg.url}/health", timeout=2).status_code != 200:
            return False
        r = httpx.post(f"{cfg.url}{inference_path(api_key)}", timeout=5)
        return r.status_code != 404
    except httpx.HTTPError:
        return False


def start(cfg: WhisperConfig, api_key: str, data_dir: Path, echo=print, wait_s: int = 120) -> str:
    if healthy(cfg, api_key):
        return f"whisper ya estaba en marcha en {cfg.url}"
    binary = shutil.which("whisper-server")
    if not binary:
        raise QwenServerError("Falta whisper-server: instala con `brew install whisper.cpp`.")
    fetch(cfg.model_path, cfg.download_url, echo)
    data_dir.mkdir(parents=True, exist_ok=True)
    public = data_dir / "whisper-public"  # vacía: sin la página de prueba del servidor
    public.mkdir(exist_ok=True)
    log = data_dir / f"{NAME}.log"
    args = [
        binary,
        "-m", str(cfg.model_path),
        "--host", "127.0.0.1",
        "--port", str(cfg.port),
        "-l", cfg.idioma,
        "-t", str(cfg.hilos),
        "--public", str(public),
        "--inference-path", inference_path(api_key),
    ]  # fmt: skip
    with log.open("ab") as out:
        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=out,
            start_new_session=True,
            env=dict(os.environ),
        )
    (data_dir / f"{NAME}.pid").write_text(str(proc.pid))
    echo(f"Cargando {cfg.file} en whisper-server (pid {proc.pid})…")
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise QwenServerError(f"whisper-server terminó ({proc.returncode}); revisa {log}")
        if healthy(cfg, api_key):
            return f"whisper listo en {cfg.url}"
        time.sleep(1)
    raise QwenServerError(f"whisper-server no respondió en {wait_s} s; revisa {log}")


def stop(data_dir: Path) -> bool:
    pid_file = data_dir / f"{NAME}.pid"
    if not pid_file.exists():
        return False
    try:
        pid = int(pid_file.read_text().strip())
        out = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True)
        if "whisper-server" in out.stdout:
            os.kill(pid, signal.SIGTERM)
            return True
        return False
    except (ValueError, ProcessLookupError):
        return False
    finally:
        pid_file.unlink(missing_ok=True)
