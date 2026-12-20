"""Arranca el kernel de IPython del sandbox con un archivo de conexión fijo en /tmp.

El contenedor no tiene red (`network_mode: none`), solo la interfaz de bucle local; el kernel
escucha ahí y `run_cell.py` (lanzado con `docker exec`) se conecta a él.
"""

import json
import os
import secrets
import shutil
from pathlib import Path

CONN = Path("/tmp/kernel.json")
PORTS = {"shell_port": 50001, "iopub_port": 50002, "stdin_port": 50003, "control_port": 50004}

info = {
    **PORTS,
    "hb_port": 50005,
    "ip": "127.0.0.1",
    "key": secrets.token_hex(16),
    "transport": "tcp",
    "signature_scheme": "hmac-sha256",
    "kernel_name": "python3",
}
tmp = CONN.with_suffix(".tmp")
tmp.write_text(json.dumps(info))
tmp.chmod(0o600)
Path("/tmp/kernel.pid").write_text(str(os.getpid()))
# La raíz es de solo lectura: el perfil de IPython (arranque y configuración) va a /tmp.
shutil.copytree("/opt/sandbox/ipython", os.environ["IPYTHONDIR"], dirs_exist_ok=True)
Path("/work/salida").mkdir(parents=True, exist_ok=True)

from ipykernel.kernelapp import IPKernelApp  # noqa: E402

app = IPKernelApp.instance()
app.initialize(["-f", str(tmp)])
# Visible para run_cell.py solo cuando ya cargó las bibliotecas (startup de IPython).
CONN.write_text(tmp.read_text())
CONN.chmod(0o600)
app.start()
