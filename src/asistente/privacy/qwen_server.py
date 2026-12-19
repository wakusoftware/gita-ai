"""Lanzador de los modelos locales (llama-server nativo en la Mac, con Metal). Solo en el host.

Dos servidores: `qwen` (detector de privacidad, 11.2) y `embeddings` (memoria y búsqueda, 7.6).

El contenedor no tiene GPU ni memoria suficiente: llama-server corre en la Mac, escucha solo
en 127.0.0.1 y exige una clave (del Llavero, vía la variable `LLAMA_API_KEY`, nunca en la
línea de comandos). El contenedor lo alcanza por host.docker.internal.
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

from asistente.privacy.engine import PrivacyConfig


@dataclass
class ServerConfig:
    name: str  # qwen | embeddings (nombre de log y pid)
    file: str
    download_url: str
    models_dir: Path
    port: int
    ctx: int
    parallel: int
    alias: str
    # Decodificación especulativa: un modelo pequeño propone y el principal verifica. La
    # salida es la misma que sin borrador, pero ~2 veces más rápida (benchmark 2026-12-19).
    draft_file: str = ""
    draft_url: str = ""
    draft_max: int = 8
    embedding: bool = False

    @classmethod
    def load(cls, config_dir: Path) -> "ServerConfig":
        q = PrivacyConfig.load(config_dir).qwen
        return cls(
            name="qwen",
            file=str(q.get("file") or "Qwen3.5-4B-Q8_0.gguf"),
            download_url=str(q.get("download_url") or ""),
            models_dir=Path(
                str(q.get("models_dir") or "~/Library/Caches/gita-ai/models")
            ).expanduser(),
            port=int(q.get("port") or 8790),
            ctx=int(q.get("ctx") or 16384),
            parallel=int(q.get("parallel") or 4),
            alias=str(q.get("model") or "qwen"),
            draft_file=str((q.get("draft") or {}).get("file") or ""),
            draft_url=str((q.get("draft") or {}).get("download_url") or ""),
            draft_max=int((q.get("draft") or {}).get("max_tokens") or 8),
        )

    @classmethod
    def load_embeddings(cls, config_dir: Path) -> "ServerConfig | None":
        path = config_dir / "memory.yaml"
        if not path.exists():
            return None
        e = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("embeddings") or {}
        if not e.get("file"):
            return None
        return cls(
            name="embeddings",
            file=str(e["file"]),
            download_url=str(e.get("download_url") or ""),
            models_dir=Path(
                str(e.get("models_dir") or "~/Library/Caches/gita-ai/models")
            ).expanduser(),
            port=int(e.get("port") or 8792),
            ctx=int(e.get("ctx") or 8192),
            parallel=int(e.get("parallel") or 2),
            alias=str(e.get("model") or "qwen3-embedding"),
            embedding=True,
        )

    @property
    def model_path(self) -> Path:
        return self.models_dir / self.file

    @property
    def draft_path(self) -> Path | None:
        return self.models_dir / self.draft_file if self.draft_file else None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


class QwenServerError(RuntimeError):
    pass


def healthy(cfg: ServerConfig) -> bool:
    try:
        return httpx.get(f"{cfg.url}/health", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def download(cfg: ServerConfig, echo=print) -> None:
    fetch(cfg.model_path, cfg.download_url, echo)
    if cfg.draft_path:
        fetch(cfg.draft_path, cfg.draft_url, echo)


def fetch(path: Path, url: str, echo=print, attempts: int = 30) -> None:
    """Descarga un GGUF una sola vez, reanudando si la conexión se corta o se queda quieta."""
    if path.exists():
        return
    if not url:
        raise QwenServerError(f"No está {path} y no hay download_url en privacy.yaml.")
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    echo(f"Descargando {path.name} (solo la primera vez)…")
    timeout = httpx.Timeout(30, read=30)  # 30 s sin datos = conexión atascada
    for attempt in range(1, attempts + 1):
        done = part.stat().st_size if part.exists() else 0
        headers = {"Range": f"bytes={done}-"} if done else {}
        try:
            with httpx.stream(
                "GET", url, headers=headers, follow_redirects=True, timeout=timeout
            ) as r:
                if r.status_code == 416:  # ya estaba completo
                    break
                r.raise_for_status()
                if done and r.status_code != 206:
                    done = 0  # el servidor no reanuda: se empieza de nuevo
                total = done + int(r.headers.get("content-length") or 0)
                last = 0.0
                with part.open("ab" if done else "wb") as f:
                    for chunk in r.iter_bytes(1 << 20):
                        f.write(chunk)
                        done += len(chunk)
                        if total and time.monotonic() - last > 10:
                            echo(f"  {done * 100 // total}% ({done >> 20} MB)")
                            last = time.monotonic()
            break
        except httpx.HTTPError as exc:
            echo(f"  corte de la descarga ({type(exc).__name__}); reintento {attempt}…")
            time.sleep(3)
    else:
        raise QwenServerError("No se pudo descargar el modelo; vuelve a ejecutar el comando.")
    part.rename(path)


def _pid_file(data_dir: Path, name: str) -> Path:
    return data_dir / f"{name}.pid"


def start(cfg: ServerConfig, api_key: str, data_dir: Path, echo=print, wait_s: int = 180) -> str:
    """Arranca llama-server si no está corriendo. Devuelve una descripción del estado."""
    if healthy(cfg):
        return f"{cfg.alias} ya estaba en marcha en {cfg.url}"
    binary = shutil.which("llama-server")
    if not binary:
        raise QwenServerError("Falta llama-server: instala con `brew install llama.cpp`.")
    download(cfg, echo)
    data_dir.mkdir(parents=True, exist_ok=True)
    log = data_dir / f"{cfg.name}.log"
    args = [
        binary,
        "-m", str(cfg.model_path),
        "--host", "127.0.0.1",
        "--port", str(cfg.port),
        "-ngl", "99",
        "-c", str(cfg.ctx),
        "-np", str(cfg.parallel),
        "--alias", cfg.alias,
        "--no-webui",
        "--log-file", str(log),
    ]  # fmt: skip
    if cfg.embedding:
        # Qwen3-Embedding usa el último token; lotes del tamaño del contexto (textos largos).
        args += ["--embedding", "--pooling", "last", "-b", str(cfg.ctx), "-ub", str(cfg.ctx)]
    else:
        args += ["--reasoning", "off"]
    if cfg.draft_path:
        args += [
            "-md", str(cfg.draft_path),
            "-ngld", "99",
            "--spec-type", "draft-simple",
            "--spec-draft-n-max", str(cfg.draft_max),
        ]  # fmt: skip
    env = {**os.environ, "LLAMA_API_KEY": api_key}
    proc = subprocess.Popen(
        args,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,  # sigue vivo al cerrar la terminal
    )
    _pid_file(data_dir, cfg.name).write_text(str(proc.pid))
    echo(f"Cargando {cfg.file} en llama-server (pid {proc.pid})…")
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise QwenServerError(f"llama-server terminó (código {proc.returncode}); revisa {log}")
        if healthy(cfg):
            return f"{cfg.alias} listo en {cfg.url}"
        time.sleep(1)
    raise QwenServerError(f"llama-server no respondió en {wait_s} s; revisa {log}")


def stop(data_dir: Path, name: str = "qwen") -> bool:
    pid_file = _pid_file(data_dir, name)
    if not pid_file.exists():
        return False
    try:
        pid = int(pid_file.read_text().strip())
        # Solo si sigue siendo llama-server (el pid pudo reutilizarse).
        out = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True)
        if "llama-server" in out.stdout:
            os.kill(pid, signal.SIGTERM)
            return True
        return False
    except (ValueError, ProcessLookupError):
        return False
    finally:
        pid_file.unlink(missing_ok=True)
