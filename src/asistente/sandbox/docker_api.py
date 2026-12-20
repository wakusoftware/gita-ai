"""Cliente mínimo de la API de Docker Engine por el socket local (solo en el gestor).

Solo lo que necesita el sandbox: crear, arrancar y borrar contenedores, `exec` desacoplado y
copiar archivos por la API de archivos (tar). El gestor es el único servicio con el socket
(spec 7.8); el contenedor del asistente nunca lo ve.
"""

import asyncio
import io
import tarfile
import time
from pathlib import PurePosixPath

import httpx

SOCKET = "/var/run/docker.sock"
LABEL = "gita.sandbox"
OWNER_LABEL = "gita.sandbox.owner"  # cada gestor solo limpia lo suyo
SANDBOX_UID = 1000


class DockerError(RuntimeError):
    pass


class DockerAPI:
    def __init__(
        self,
        socket: str = SOCKET,
        transport: httpx.AsyncBaseTransport | None = None,
        owner: str = "compose",
    ):
        self.owner = owner
        self._http = httpx.AsyncClient(
            transport=transport or httpx.AsyncHTTPTransport(uds=socket),
            base_url="http://docker",
            timeout=httpx.Timeout(60.0),
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _req(self, method: str, path: str, ok=(200, 201, 204), **kw) -> httpx.Response:
        resp = await self._http.request(method, path, **kw)
        if resp.status_code not in ok:
            try:
                detail = resp.json().get("message", resp.text)
            except ValueError:
                detail = resp.text
            raise DockerError(f"{method} {path}: {resp.status_code} {detail[:300]}")
        return resp

    # --- imágenes y contenedores -----------------------------------------------------

    async def image_id(self, image: str) -> str | None:
        resp = await self._req("GET", f"/images/{image}/json", ok=(200, 404))
        return resp.json().get("Id") if resp.status_code == 200 else None

    async def create(self, image: str, limits: dict, labels: dict[str, str]) -> str:
        body = {
            "Image": image,
            "User": f"{SANDBOX_UID}:{SANDBOX_UID}",
            "WorkingDir": "/work",
            "Labels": {LABEL: "1", OWNER_LABEL: self.owner, **labels},
            "NetworkDisabled": True,
            "HostConfig": {
                # Sin red: solo la interfaz de bucle local dentro del contenedor.
                "NetworkMode": "none",
                "ReadonlyRootfs": True,
                "Tmpfs": {"/tmp": f"rw,nosuid,nodev,size={limits['tmp_mb']}m"},
                # /work es un volumen anónimo (la API de archivos no escribe en tmpfs); se
                # borra con el contenedor.
                "Mounts": [{"Type": "volume", "Target": "/work"}],
                "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges"],
                "Init": True,
                "Memory": int(limits["memory_mb"]) * 1024 * 1024,
                "MemorySwap": int(limits["memory_mb"]) * 1024 * 1024,
                "NanoCpus": int(float(limits["cpus"]) * 1e9),
                "PidsLimit": int(limits["pids"]),
                "RestartPolicy": {"Name": "no"},
            },
        }
        resp = await self._req("POST", "/containers/create", json=body)
        return resp.json()["Id"]

    async def start(self, cid: str) -> None:
        await self._req("POST", f"/containers/{cid}/start", ok=(204, 304))

    async def remove(self, cid: str) -> None:
        await self._req("DELETE", f"/containers/{cid}?force=true&v=true", ok=(204, 404, 409))

    async def running(self, cid: str) -> bool:
        resp = await self._req("GET", f"/containers/{cid}/json", ok=(200, 404))
        return resp.status_code == 200 and bool(resp.json().get("State", {}).get("Running"))

    async def sandboxes(self) -> list[str]:
        resp = await self._req(
            "GET",
            "/containers/json",
            params={
                "all": "true",
                "filters": f'{{"label":["{LABEL}","{OWNER_LABEL}={self.owner}"]}}',
            },
        )
        return [c["Id"] for c in resp.json()]

    # --- ejecución ---------------------------------------------------------------------

    async def exec(self, cid: str, cmd: list[str], timeout: float) -> int | None:
        """Ejecuta `cmd` desacoplado y espera. Devuelve el código de salida, o None si vence."""
        resp = await self._req(
            "POST",
            f"/containers/{cid}/exec",
            json={"Cmd": cmd, "AttachStdout": False, "AttachStderr": False, "WorkingDir": "/work"},
        )
        exec_id = resp.json()["Id"]
        await self._req("POST", f"/exec/{exec_id}/start", json={"Detach": True, "Tty": False})
        deadline = time.monotonic() + timeout
        delay = 0.05
        while time.monotonic() < deadline:
            info = (await self._req("GET", f"/exec/{exec_id}/json")).json()
            if not info.get("Running"):
                return info.get("ExitCode")
            await asyncio.sleep(delay)
            delay = min(delay * 1.5, 0.5)
        return None

    # --- archivos ----------------------------------------------------------------------

    async def put_files(self, cid: str, dest: str, files: dict[str, bytes]) -> None:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            # Directorios intermedios explícitos, para que sean del usuario del sandbox.
            dirs = sorted(
                {str(p) for n in files for p in PurePosixPath(n).parents if str(p) != "."}
            )
            for d in dirs:
                info = tarfile.TarInfo(d)
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                info.uid = info.gid = SANDBOX_UID
                tar.addfile(info)
            for name, data in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = 0o644
                info.uid = info.gid = SANDBOX_UID
                info.mtime = int(time.time())
                tar.addfile(info, io.BytesIO(data))
        await self._req(
            "PUT",
            f"/containers/{cid}/archive",
            params={"path": dest},
            content=buf.getvalue(),
            headers={"Content-Type": "application/x-tar"},
        )

    async def get_dir(self, cid: str, path: str, max_bytes: int) -> dict[str, bytes]:
        """Archivos regulares bajo `path`, con su ruta relativa (sin subir de nivel)."""
        resp = await self._req(
            "GET", f"/containers/{cid}/archive", params={"path": path}, ok=(200, 404)
        )
        if resp.status_code == 404:
            return {}
        if len(resp.content) > max_bytes:
            raise DockerError("La salida del sandbox supera el límite de tamaño.")
        out: dict[str, bytes] = {}
        root = PurePosixPath(path).name
        with tarfile.open(fileobj=io.BytesIO(resp.content), mode="r") as tar:
            for member in tar.getmembers():
                if not member.isfile():
                    continue
                parts = PurePosixPath(member.name).parts
                if not parts or parts[0] != root or ".." in parts:
                    continue
                rel = "/".join(parts[1:])
                data = tar.extractfile(member)
                if rel and data is not None:
                    out[rel] = data.read()
        return out
