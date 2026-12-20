"""Ejecuta una celda en el kernel del sandbox y deja el resultado en un directorio de salida.

Uso: run_cell.py --ping
     run_cell.py <celda.py> <dir_salida> <timeout_s> <max_chars>

Escribe <dir_salida>/result.json con la salida de texto, el error, la descripción de los
gráficos y la lista de imágenes y archivos producidos (copiados en el mismo directorio).
"""

import base64
import contextlib
import json
import os
import re
import shutil
import signal
import sys
import time
from pathlib import Path

from jupyter_client import BlockingKernelClient

CONN = Path("/tmp/kernel.json")
FIGS = Path("/tmp/figuras.jsonl")
USER_OUT = Path("/work/salida")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
MAX_FILES = 20
MAX_FILE_BYTES = 10 * 1024 * 1024


def connect(timeout: float) -> BlockingKernelClient:
    deadline = time.monotonic() + timeout
    while not CONN.exists():
        if time.monotonic() > deadline:
            raise TimeoutError("El kernel no arrancó a tiempo.")
        time.sleep(0.1)
    kc = BlockingKernelClient(connection_file=str(CONN))
    kc.load_connection_file()
    kc.start_channels()
    kc.wait_for_ready(timeout=max(1.0, deadline - time.monotonic()))
    return kc


def snapshot() -> dict[str, tuple[float, int]]:
    if not USER_OUT.is_dir():
        return {}
    return {
        str(p.relative_to(USER_OUT)): (p.stat().st_mtime, p.stat().st_size)
        for p in USER_OUT.rglob("*")
        if p.is_file()
    }


def clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n[… salida recortada: {len(text)} caracteres]"


def run(cell: Path, out: Path, timeout: float, max_chars: int) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    before = snapshot()
    FIGS.unlink(missing_ok=True)
    kc = connect(60)
    msg_id = kc.execute(cell.read_text(encoding="utf-8"), store_history=True)
    stdout, stderr, results, images = [], [], [], []
    error = None
    timed_out = False
    deadline = time.monotonic() + timeout
    interrupted_at = None
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 and interrupted_at is None:
            timed_out = True
            os.kill(int(Path("/tmp/kernel.pid").read_text()), signal.SIGINT)
            interrupted_at = time.monotonic()
        if interrupted_at is not None and time.monotonic() - interrupted_at > 15:
            break  # el kernel no responde: el gestor destruirá el sandbox
        try:
            msg = kc.get_iopub_msg(timeout=max(0.2, min(remaining, 1.0)))
        except Exception:  # noqa: BLE001 - cola vacía
            continue
        if msg.get("parent_header", {}).get("msg_id") != msg_id:
            continue
        kind, content = msg["header"]["msg_type"], msg["content"]
        if kind == "stream":
            (stdout if content.get("name") == "stdout" else stderr).append(content["text"])
        elif kind in ("execute_result", "display_data"):
            data = content.get("data", {})
            if "image/png" in data and len(images) < MAX_FILES:
                name = f"grafico-{len(images) + 1}.png"
                (out / name).write_bytes(base64.b64decode(data["image/png"]))
                images.append(name)
            elif "text/plain" in data:
                results.append(data["text/plain"])
        elif kind == "error":
            tb = "\n".join(ANSI.sub("", line) for line in content.get("traceback", []))
            error = {"tipo": content.get("ename"), "mensaje": content.get("evalue"), "traza": tb}
        elif kind == "status" and content.get("execution_state") == "idle":
            break
    kc.stop_channels()

    files = []
    after = snapshot()
    changed = [name for name, sig in after.items() if before.get(name) != sig]
    (out / "archivos").mkdir(exist_ok=True)
    for name in sorted(changed)[:MAX_FILES]:
        src = USER_OUT / name
        if src.stat().st_size > MAX_FILE_BYTES:
            continue
        dest = out / "archivos" / name.replace("/", "__")
        shutil.copyfile(src, dest)
        files.append(dest.name)

    figures = []
    if FIGS.exists():
        for line in FIGS.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                figures.append(json.loads(line))
    return {
        "ok": error is None and not timed_out,
        "stdout": clip("".join(stdout), max_chars),
        "stderr": clip(ANSI.sub("", "".join(stderr)), max_chars // 4),
        "resultado": clip("\n".join(results), max_chars),
        "error": error,
        "tiempo_agotado": timed_out,
        "figuras": figures[:MAX_FILES],
        "imagenes": images,
        "archivos": files,
    }


def main() -> int:
    if sys.argv[1:] == ["--ping"]:
        connect(120).stop_channels()
        return 0
    cell, out, timeout, max_chars = sys.argv[1:5]
    result = run(Path(cell), Path(out), float(timeout), int(max_chars))
    (Path(out) / "result.json").write_text(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
