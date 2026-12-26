"""Sandbox de código (H6, 7.8): reserva caliente, sesiones aisladas, herramienta y archivos."""

import asyncio
import base64
import io
import json
import tarfile

import httpx
import pytest
from fastapi.testclient import TestClient

from asistente.generated import FileStore
from asistente.sandbox.docker_api import DockerAPI
from asistente.sandbox.pool import DEFAULTS, SandboxError, SandboxPool
from asistente.sandbox.service import create_manager
from asistente.sandbox.tools import (
    SandboxClient,
    _figure_title,
    build_sandbox_tool,
    render_result,
)
from asistente.settings import Settings
from tests.fakes.fake_docker import PNG, FakeDocker


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


async def settle() -> None:
    """Deja correr las tareas en segundo plano (reposición de la reserva)."""
    for _ in range(20):
        await asyncio.sleep(0)


def config(**over) -> dict:
    return {**DEFAULTS, **over}


async def make_pool(docker=None, clock=None, **over) -> SandboxPool:
    pool = SandboxPool(docker or FakeDocker(), config(**over), clock=clock or Clock())
    await pool.start(maintain_every_s=3600)
    await pool.fill()
    return pool


async def test_start_removes_orphans_and_fills_warm_pool():
    docker = FakeDocker(orphans=2)
    pool = await make_pool(docker, warm=2)
    assert docker.removed == ["huerfano1", "huerfano2"]
    assert pool.status()["listos"] == 2
    await pool.aclose()
    assert docker.containers == {}


async def test_session_takes_warm_sandbox_refills_and_keeps_state():
    docker = FakeDocker()
    pool = await make_pool(docker)
    warm = pool._warm[0].cid
    r1 = await pool.run("hilo-a", "x = 41\nprint(x + 1)")
    assert r1["ok"] and r1["stdout"] == "42\n"
    assert pool._assigned["hilo-a"].cid == warm  # usó el que ya estaba listo
    await settle()  # reemplazo en segundo plano
    assert pool.status()["listos"] == 1 and pool.status()["en_uso"] == 1
    r2 = await pool.run("hilo-a", "print(x)")
    assert r2["stdout"] == "41\n"  # el estado se conserva en la misma sesión
    r3 = await pool.run("hilo-b", "print('x' in dir())")
    assert r3["stdout"] == "False\n"  # otra sesión no ve nada de la primera
    assert pool._assigned["hilo-a"].cid != pool._assigned["hilo-b"].cid
    await pool.aclose()


async def test_release_destroys_never_reuses():
    docker = FakeDocker()
    pool = await make_pool(docker)
    await pool.run("hilo-a", "print(1)")
    cid = pool._assigned["hilo-a"].cid
    assert await pool.release("hilo-a")
    assert cid in docker.removed
    await pool.run("hilo-a", "print(2)")
    assert pool._assigned["hilo-a"].cid != cid
    await pool.aclose()


async def test_maintenance_releases_idle_and_recycles_old_or_outdated():
    docker, clock = FakeDocker(), Clock()
    pool = await make_pool(docker, clock, assigned_idle_minutes=30, recycle_idle_hours=6)
    await pool.run("hilo-a", "print(1)")
    await settle()
    clock.t += 31 * 60
    await pool.maintain()
    assert "hilo-a" not in pool._assigned  # inactiva: liberada y destruida
    old_warm = pool._warm[0].cid
    clock.t += 6 * 3600 + 1
    await pool.maintain()
    assert old_warm in docker.removed and pool.status()["listos"] == 1
    assert pool.status()["ultimo_reciclaje_hace_min"] == 0
    current = pool._warm[0].cid
    docker.image = "sha256:dos"  # imagen reconstruida
    await pool.maintain()
    assert current in docker.removed and pool._warm[0].image_id == "sha256:dos"
    await pool.aclose()


async def test_missing_image_reports_error_and_refuses():
    pool = await make_pool(FakeDocker(image_id=None))
    assert "docker compose build" in pool.status()["error"]
    with pytest.raises(SandboxError):
        await pool.run("hilo-a", "print(1)")
    await pool.aclose()


async def test_crashed_or_hung_sandbox_is_discarded():
    docker = FakeDocker()
    pool = await make_pool(docker)
    await pool.run("hilo-a", "x = 1")
    docker.fail_exec = True
    r = await pool.run("hilo-a", "while True: pass")
    assert not r["ok"] and r["error"]["tipo"] == "SandboxReiniciado"
    assert "hilo-a" not in pool._assigned
    await pool.aclose()


async def test_limits_and_input_names():
    pool = await make_pool(max_assigned=1)
    with pytest.raises(SandboxError, match="no permitido"):
        await pool.run("hilo-a", "print(1)", {"../escape.csv": b"x"})
    with pytest.raises(SandboxError, match="no permitido"):
        await pool.run("hilo-a", "print(1)", {".bashrc": b"x"})
    await pool.run("hilo-a", "print(1)")
    with pytest.raises(SandboxError, match="demasiados"):
        await pool.run("hilo-b", "print(1)")
    await pool.aclose()


async def test_outputs_images_and_files_come_back():
    pool = await make_pool()
    code = "class plt:\n    plot = print\nplt.plot([1, 2])\n_salida('tabla.csv', 'a,b')"
    r = await pool.run("hilo-a", code)
    assert [i["nombre"] for i in r["imagenes"]] == ["grafico-1.png"]
    assert base64.b64decode(r["imagenes"][0]["datos"]) == PNG
    assert [a["nombre"] for a in r["archivos"]] == ["tabla.csv"]
    assert r["figuras"][0]["ejes"][0]["titulo"] == "Avance"
    await pool.aclose()


def test_docker_get_dir_ignores_paths_outside_the_folder():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in (("celda-1/result.json", b"{}"), ("celda-1/../../etc/passwd", b"x")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=buf.getvalue())

    async def go():
        api = DockerAPI(transport=httpx.MockTransport(handler))
        out = await api.get_dir("c1", "/work/.salida/celda-1", 100_000)
        await api.aclose()
        return out

    assert asyncio.run(go()) == {"result.json": b"{}"}


def test_docker_create_has_no_network_and_drops_privileges():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, json={"Id": "abc"})

    async def go():
        api = DockerAPI(transport=httpx.MockTransport(handler))
        await api.create("img", DEFAULTS["limits"], {})
        await api.aclose()

    asyncio.run(go())
    host = seen["body"]["HostConfig"]
    assert host["NetworkMode"] == "none" and seen["body"]["NetworkDisabled"] is True
    assert host["ReadonlyRootfs"] and host["CapDrop"] == ["ALL"]
    assert "no-new-privileges" in host["SecurityOpt"]
    assert host["Memory"] == 4096 * 1024 * 1024 and host["PidsLimit"] == 256
    assert "Binds" not in host  # nada del equipo montado en el sandbox
    env = seen["body"].get("Env") or []  # ni claves ni tokens en el entorno (spec 14)
    assert not [e for e in env if any(w in e.upper() for w in ("KEY", "TOKEN", "PASS", "SECRET"))]


# --- gestor HTTP -----------------------------------------------------------------------


def test_manager_requires_key_and_runs(tmp_path):
    settings = Settings(_env_file=None, sandbox_api_key="clave", config_dir=tmp_path)
    app = create_manager(settings, docker=FakeDocker(), maintain_every_s=3600)
    with TestClient(app) as c:
        assert c.get("/status").status_code == 401
        assert c.get("/status", headers={"Authorization": "Bearer otra"}).status_code == 401
        auth = {"Authorization": "Bearer clave"}
        body = {
            "codigo": "import csv\nprint(open_ := 3)",
            "archivos": [{"nombre": "d.csv", "datos": base64.b64encode(b"a\n1").decode()}],
        }
        r = c.post("/sessions/hilo-1/run", json=body, headers=auth)
        assert r.status_code == 200 and r.json()["stdout"] == "3\n"
        assert c.post("/sessions/..%2F/run", json=body, headers=auth).status_code in (400, 404)
        assert c.delete("/sessions/hilo-1", headers=auth).json() == {"liberado": True}


# --- herramienta y archivos ------------------------------------------------------------


def fake_manager(result: dict):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, json.loads(request.content or b"{}")))
        return httpx.Response(200, json=result)

    return httpx.MockTransport(handler), calls


async def test_tool_saves_images_and_files_and_never_sends_image_to_model(tmp_path):
    result = {
        "ok": True,
        "celda": 1,
        "duracion_ms": 900,
        "stdout": "pendiente 3.0\n",
        "figuras": [{"titulo": "Ventas", "ejes": [{"eje_x": "Mes"}]}],
        "imagenes": [{"nombre": "grafico-1.png", "datos": base64.b64encode(PNG).decode()}],
        "archivos": [{"nombre": "tabla.xlsx", "datos": base64.b64encode(b"xlsx").decode()}],
    }
    transport, calls = fake_manager(result)
    client = SandboxClient("http://sandbox:8080", "k", transport)
    store = FileStore(tmp_path / "generados")
    tool = build_sandbox_tool(client, store)
    msg = await tool.ainvoke(
        {
            "type": "tool_call",
            "id": "t1",
            "name": "ejecutar_python",
            "args": {"codigo": "print(1)", "datos": [{"nombre": "v.csv", "contenido": "a\n1"}]},
        }
    )
    path, body = calls[0]
    assert path == "/sessions/sin-hilo/run"
    assert base64.b64decode(body["archivos"][0]["datos"]) == b"a\n1"
    files = msg.artifact["archivos"]
    assert [(f["nombre"], f["tipo"], f["inline"]) for f in files] == [
        ("grafico-1-1.png", "grafico", True),
        ("tabla.xlsx", "archivo", False),
    ]
    assert [f.get("titulo") for f in files] == ["Ventas", None]  # título de la ventana del HUD
    assert store.get(files[0]["id"])[1].read_bytes() == PNG
    text = msg.content
    assert "pendiente 3.0" in text and "Ventas" in text and "tabla.xlsx" in text
    assert base64.b64encode(PNG).decode() not in text  # la imagen no va al modelo
    await client.aclose()


async def test_tool_reports_unavailable_sandbox(tmp_path):
    def handler(request):
        raise httpx.ConnectError("caído")

    client = SandboxClient("http://sandbox:8080", "k", httpx.MockTransport(handler))
    tool = build_sandbox_tool(client, FileStore(tmp_path))
    msg = await tool.ainvoke(
        {"type": "tool_call", "id": "t1", "name": "ejecutar_python", "args": {"codigo": "1"}}
    )
    assert msg.content.startswith("Error: El sandbox no responde")
    await client.aclose()


def test_figure_title_falls_back_to_the_axes():
    result = {"figuras": [{"titulo": "", "ejes": [{"titulo": ""}, {"titulo": "Avance\nreal"}]}]}
    assert _figure_title(result, 0) == "Avance real"
    assert _figure_title(result, 1) == ""  # más imágenes que descripciones
    assert _figure_title({"figuras": [{"error": "x"}]}, 0) == ""


def test_render_result_error_and_timeout():
    text = render_result(
        {
            "celda": 2,
            "duracion_ms": 10,
            "error": {"tipo": "KeyError", "mensaje": "'mes'", "traza": "Traceback…"},
            "tiempo_agotado": True,
        },
        [],
    )
    assert "Error KeyError: 'mes'" in text and "Tiempo agotado" in text


def test_file_store_ids_names_and_purge(tmp_path):
    store = FileStore(tmp_path, ttl_days=30)
    meta = store.save("../../etc/x.png", PNG, "sandbox", "h1")
    assert meta.nombre == "x.png" and meta.mime == "image/png" and meta.inline
    assert store.get(meta.id)[1].read_bytes() == PNG
    assert store.get("../x") is None and store.get("0" * 32) is None
    doc = store.save("informe.docx", b"d", "documento", None)
    assert not doc.inline
    import os

    old = tmp_path / meta.id
    os.utime(old, (0, 0))
    assert store.purge() == 1 and store.get(meta.id) is None and store.get(doc.id)
