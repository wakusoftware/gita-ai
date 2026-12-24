"""Conector de Carbonio contra el servidor simulado (sin cuentas reales)."""

import json

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from pydantic import SecretStr

from asistente.api.app import create_app
from asistente.api.runtime import start_runtime
from asistente.carbonio import client as client_mod
from asistente.carbonio.client import CarbonioClient, CarbonioError, CarbonioUnavailable
from asistente.carbonio.connector import start_carbonio
from asistente.carbonio.files import OutOfScope, ScopedFiles
from asistente.carbonio.mail import UNTRUSTED_OPEN, Mail, reply_recipients
from tests.conftest import ROOT, write_registry
from tests.fakes.fake_carbonio import DOC1, DOC2, SECRET, SUB, TARS, FakeCarbonio
from tests.unit.test_api import profile, sse_events


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch):
    monkeypatch.setattr(client_mod, "BACKOFF_S", 0.0)


def make_client(fake: FakeCarbonio, password: str = "clave") -> CarbonioClient:
    return CarbonioClient(
        "https://carbonio.test", "dboza@bcv.org.ve", password, 0, transport=fake.transport()
    )


@pytest.fixture
async def files():
    fake = FakeCarbonio()
    c = make_client(fake)
    yield ScopedFiles(c, TARS), fake
    await c.aclose()


# --- cliente ------------------------------------------------------------------


async def test_bad_password_is_reported():
    c = make_client(FakeCarbonio(), password="mala")
    with pytest.raises(CarbonioError, match="usuario o la contraseña"):
        await c.login()
    await c.aclose()


async def test_retries_on_503_then_succeeds():
    fake = FakeCarbonio(fail_soap_times=2)
    c = make_client(fake)
    assert await Mail(c).search("in:inbox")
    await c.aclose()


async def test_gives_up_after_repeated_503():
    fake = FakeCarbonio(fail_soap_times=10)
    c = make_client(fake)
    with pytest.raises(CarbonioUnavailable):
        await Mail(c).search("in:inbox")
    await c.aclose()


async def test_relogin_when_session_expires():
    fake = FakeCarbonio(expire_session_once=True)
    c = make_client(fake)
    await Mail(c).search("in:inbox")
    assert fake.logins == 2
    await c.aclose()


async def test_relogin_when_soap_says_auth_expired():
    """El correo responde «auth credentials have expired» dentro de un Fault: se reentra."""
    fake = FakeCarbonio(soap_auth_expired_once=True)
    c = make_client(fake)
    await Mail(c).search("in:inbox")
    assert fake.logins == 2
    await c.aclose()


# --- correo ---------------------------------------------------------------------


async def test_read_wraps_untrusted_and_does_not_mark_read():
    fake = FakeCarbonio()
    c = make_client(fake)
    msg = await Mail(c).read("102")
    assert msg["cuerpo"].startswith(UNTRUSTED_OPEN)
    assert "<p>" not in msg["cuerpo"]  # HTML convertido a texto
    assert msg["de"] == ["proveedor@externo.com"]
    assert not fake.marked_read
    await c.aclose()


def test_reply_all_excludes_me():
    original = FakeCarbonio.MESSAGES["101"]
    to, cc = reply_recipients(original, reply_all=True, me="dboza@bcv.org.ve")
    assert to == ["teresa@bcv.org.ve"] and cc == ["carlos@bcv.org.ve"]
    assert reply_recipients(original, reply_all=False, me=None) == (["teresa@bcv.org.ve"], [])


async def test_send_builds_message():
    fake = FakeCarbonio()
    c = make_client(fake)
    await Mail(c).send(["teresa@bcv.org.ve"], "Hola", "Texto", cc=["carlos@bcv.org.ve"])
    sent = fake.sent[0]
    assert sent["e"] == [
        {"t": "t", "a": "teresa@bcv.org.ve"},
        {"t": "c", "a": "carlos@bcv.org.ve"},
    ]
    assert sent["su"] == {"_content": "Hola"}
    await c.aclose()


# --- Files: solo tars -------------------------------------------------------------


async def test_files_scope(files):
    f, _ = files
    assert await f.is_inside(TARS) and await f.is_inside(DOC1) and await f.is_inside(DOC2)
    assert not await f.is_inside(SECRET)
    assert not await f.is_inside(ROOT)
    assert not await f.is_inside("NO_EXISTE")


async def test_list_defaults_to_tars_and_reads_inside(files):
    f, _ = files
    names = {n["nombre"] for n in await f.list_folder()}
    assert names == {"informe.txt", "carpeta"}
    assert "Informe trimestral" in (await f.read(DOC1))["texto"]


@pytest.mark.parametrize(
    "call",
    [
        lambda f: f.read(SECRET),
        lambda f: f.list_folder(ROOT),
        lambda f: f.upload_text("x.txt", "x", ROOT),
        lambda f: f.update_text(SECRET, "x"),
        lambda f: f.rename(SECRET, "y"),
        lambda f: f.move(DOC1, ROOT),
        lambda f: f.move(SECRET, TARS),
        lambda f: f.create_folder("z", ROOT),
        lambda f: f.rename(TARS, "otra"),
    ],
)
async def test_nothing_outside_tars(files, call):
    f, fake = files
    with pytest.raises(OutOfScope):
        await call(f)
    assert not fake.uploads


async def test_search_filters_results_outside_tars(files):
    f, _ = files
    found = await f.search(["nomina", "informe"])
    assert [n["nombre"] for n in found] == ["informe.txt"]


async def test_writes_inside_tars(files):
    f, fake = files
    folder = await f.create_folder("Informes")
    new = await f.upload_text("resumen.md", "# Resumen", folder["id"])
    assert fake.uploads == [{"parent": folder["id"], "name": "resumen.md"}]
    assert (await f.update_text(new["id"], "# v2"))["version"] == 2
    renamed = await f.rename(DOC1, "informe-final.txt")
    assert renamed["nombre"] == "informe-final.txt"  # la extensión no se duplica
    await f.move(DOC2, TARS)
    assert fake.nodes[DOC2]["parent"] == TARS
    assert await f.check_args("files_move", {"node_id": DOC2, "destination_id": SUB}) is None
    assert await f.check_args("files_upload", {"parent_id": ROOT})


# --- integración: política, barrera y aprobación ---------------------------------


def carbonio_settings(settings):
    write_registry(
        settings.config_dir,
        {
            "carbonio": {
                "enabled": True,
                "zone": "external",
                "transport": "native",
                "auth": {"type": "carbonio_password"},
                "policy": "policies/carbonio.yaml",
            }
        },
    )
    (settings.config_dir / "policies" / "carbonio.yaml").write_text(
        (ROOT_DIR / "config" / "policies" / "carbonio.yaml").read_text()
    )
    return settings.model_copy(
        update={
            "carbonio_webmail_url": "https://carbonio.test",
            "carbonio_user_name": "dboza@bcv.org.ve",
            "carbonio_password": SecretStr("clave"),
            "carbonio_files_root_id": TARS,
            "carbonio_min_interval_s": 0,
        }
    )


from tests.conftest import ROOT as ROOT_DIR  # noqa: E402

ROOT = "LOCAL_ROOT"  # noqa: F811 - id de la raíz de Files en el simulado


def fake_factories(fake: FakeCarbonio):
    async def factory(s):
        return await start_carbonio(s, transport=fake.transport())

    return {"carbonio": factory}


def client_with(settings, fake, responses):
    main, fast = profile(responses), profile([AIMessage("resumen")])

    async def runtime(s):
        return await start_runtime(s, main=main, fast=fast, native_factories=fake_factories(fake))

    app = create_app(settings, runtime_factory=runtime)
    c = TestClient(app)
    c.__enter__()
    c.headers["X-Session-Token"] = app.state.session_token
    return c


def call(name, args):
    return [
        AIMessage("", tool_calls=[{"id": "x1", "name": name, "args": args}]),
        AIMessage("Hecho."),
    ]


def test_mail_send_needs_approval_and_warns_external(settings):
    fake = FakeCarbonio()
    s = carbonio_settings(settings)
    args = {"to": ["teresa@bcv.org.ve", "socio@gmail.com"], "subject": "Hola", "body": "Texto"}
    c = client_with(s, fake, call("mail_send", args))
    try:
        status = c.get("/api/status").json()
        carbonio = next(x for x in status["connectors"] if x["name"] == "carbonio")
        assert carbonio["state"] == "ok" and "dboza@bcv.org.ve" in carbonio["detail"]

        events = sse_events(c.post("/api/chat", json={"message": "Envía el correo"}).text)
        approval = next(d for k, d in events if k == "approval")
        action = approval["actions"][0]
        assert action["name"] == "mail_send"
        assert action["warnings"] and "socio@gmail.com" in action["warnings"][0]
        assert not fake.sent

        thread = events[0][1]["id"]
        c.post(f"/api/approvals/{thread}", json={"decisions": [{"type": "approve"}]})
        assert len(fake.sent) == 1
    finally:
        c.__exit__(None, None, None)


def test_files_write_outside_tars_cannot_be_approved(settings):
    fake = FakeCarbonio()
    s = carbonio_settings(settings)
    c = client_with(
        s, fake, call("files_upload", {"name": "x.txt", "content": "x", "parent_id": ROOT})
    )
    try:
        events = sse_events(c.post("/api/chat", json={"message": "Sube un archivo"}).text)
        action = next(d for k, d in events if k == "approval")["actions"][0]
        assert action["blocked_reason"] and "tars" in action["blocked_reason"]
        thread = events[0][1]["id"]
        r = c.post(f"/api/approvals/{thread}", json={"decisions": [{"type": "approve"}]})
        assert r.status_code == 409
        assert not fake.uploads
    finally:
        c.__exit__(None, None, None)


def test_files_read_outside_tars_returns_error_to_model(settings):
    fake = FakeCarbonio()
    s = carbonio_settings(settings)
    c = client_with(s, fake, call("files_read", {"node_id": SECRET}))
    try:
        events = sse_events(c.post("/api/chat", json={"message": "Lee nomina"}).text)
        end = next(d for k, d in events if k == "tool_end")
        assert end["name"] == "files_read"
        thread = events[0][1]["id"]
        msgs = c.get(f"/api/threads/{thread}").json()["messages"]
        assert all("SALARIOS" not in json.dumps(m) for m in msgs)
    finally:
        c.__exit__(None, None, None)


async def test_blocked_mail_keeps_files_and_explains_vpn(settings):
    fake = FakeCarbonio(fail_soap_times=100)
    s = carbonio_settings(settings)
    conn = await start_carbonio(s, transport=fake.transport())
    try:
        assert conn.mail_problem and "503" in conn.mail_problem and "VPN" in conn.mail_problem
        assert "NO disponible" in conn.status_note
        assert await conn.files.list_folder()  # Files sigue funcionando
        search = next(t for t in conn.tools if t.name == "mail_search")
        out = json.loads(await search.ainvoke({"query": "in:inbox"}))
        assert "excluye la IP" in out["error"]
    finally:
        await conn.aclose()
