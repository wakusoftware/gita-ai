"""Docker simulado para el gestor del sandbox: cada "contenedor" es un espacio de nombres de
Python en memoria; `exec` del runner ejecuta la celda ahí y deja el result.json."""

import contextlib
import io
import itertools
import json

PNG = b"\x89PNG\r\n\x1a\nfalso"
PDF = b"%PDF-1.4 falso"


class FakeDocker:
    def __init__(self, image_id: str | None = "sha256:uno", orphans: int = 0):
        self.image = image_id
        self.containers: dict[str, dict] = {}
        self._ids = itertools.count(1)
        for _ in range(orphans):
            cid = f"huerfano{next(self._ids)}"
            self.containers[cid] = {"running": True, "ns": {}, "files": {}, "limits": {}}
        self.created = 0
        self.removed: list[str] = []
        self.fail_exec = False
        self.hang = False
        self.conversions: list[tuple[str, str]] = []

    async def image_id(self, image: str) -> str | None:
        return self.image

    async def create(self, image: str, limits: dict, labels: dict) -> str:
        cid = f"c{next(self._ids)}"
        self.containers[cid] = {"running": False, "ns": {}, "files": {}, "limits": limits}
        self.created += 1
        return cid

    async def start(self, cid: str) -> None:
        self.containers[cid]["running"] = True

    async def remove(self, cid: str) -> None:
        if self.containers.pop(cid, None) is not None:
            self.removed.append(cid)

    async def running(self, cid: str) -> bool:
        return cid in self.containers and self.containers[cid]["running"]

    async def sandboxes(self) -> list[str]:
        return list(self.containers)

    async def put_files(self, cid: str, dest: str, files: dict[str, bytes]) -> None:
        for name, data in files.items():
            self.containers[cid]["files"][f"{dest}/{name}"] = data

    async def get_dir(self, cid: str, path: str, max_bytes: int) -> dict[str, bytes]:
        prefix = path.rstrip("/") + "/"
        return {
            k.removeprefix(prefix): v
            for k, v in self.containers[cid]["files"].items()
            if k.startswith(prefix)
        }

    async def exec(self, cid: str, cmd: list[str], timeout: float) -> int | None:
        if cmd[-1] == "--ping":
            return 0
        if cmd[0] == "soffice":
            fmt = cmd[cmd.index("--convert-to") + 1]
            src = cmd[-1]
            stem = src.rsplit("/", 1)[1].rsplit(".", 1)[0]
            data = PDF if fmt == "pdf" else PNG
            self.containers[cid]["files"][f"/work/conversion/{stem}.{fmt}"] = data
            self.conversions.append((src, fmt))
            return 0
        if self.hang:
            return None
        if self.fail_exec:
            return 137
        box = self.containers[cid]
        cell, out = cmd[2], cmd[3]
        code = box["files"][cell].decode()
        stdout = io.StringIO()
        error = None
        ns = box["ns"]
        files_ = box["files"]
        ns.setdefault("_salida", lambda n, d: files_.__setitem__(f"/work/salida/{n}", d.encode()))
        ns.setdefault(
            "monto", lambda t: float(str(t).split()[-1].replace(".", "").replace(",", "."))
        )
        try:
            with contextlib.redirect_stdout(stdout):
                exec(compile(code, cell, "exec"), ns)  # noqa: S102 - simulación de la celda
        except Exception as exc:  # noqa: BLE001
            error = {"tipo": type(exc).__name__, "mensaje": str(exc), "traza": ""}
        images, figures, files = [], [], []
        if "plt." in code:
            images.append("grafico-1.png")
            box["files"][f"{out}/grafico-1.png"] = PNG
            figures.append({"titulo": "", "ejes": [{"titulo": "Avance", "eje_x": "Mes"}]})
        for k, v in list(box["files"].items()):
            if k.startswith("/work/salida/") and not k.endswith(".py"):
                name = k.removeprefix("/work/salida/")
                files.append(name)
                box["files"][f"{out}/archivos/{name}"] = v
                del box["files"][k]
        result = {
            "ok": error is None,
            "stdout": stdout.getvalue(),
            "stderr": "",
            "resultado": "",
            "error": error,
            "tiempo_agotado": False,
            "figuras": figures,
            "imagenes": images,
            "archivos": files,
        }
        box["files"][f"{out}/result.json"] = json.dumps(result).encode()
        return 0

    def write_output(self, cid: str, name: str, data: bytes) -> None:
        self.containers[cid]["files"][f"/work/salida/{name}"] = data
