"""Secretos: migración al Llavero (simulado), lectura desde /run/secrets y cifrado de Google."""

import json

import pytest

from asistente import keychain
from asistente.connectors import sealed
from asistente.settings import Settings


@pytest.fixture
def fake_keychain(monkeypatch):
    store: dict[str, str] = {}
    monkeypatch.setattr(keychain, "get", lambda var: store.get(var))
    monkeypatch.setattr(keychain, "put", lambda var, value: store.__setitem__(var, value))
    monkeypatch.setattr(keychain, "available", lambda: True)
    return store


def test_import_moves_secrets_and_comments_lines(tmp_path, fake_keychain):
    env = tmp_path / ".env"
    env.write_text(
        "LLM_MODEL=gpt-x\n"
        "OPENAI_API_KEY=sk-123   # clave\n"
        "CARBONIO_PASSWORD=s3cr3t\n"
        "MONDAY_API_TOKEN=\n"
    )
    imported, empty = keychain.import_from_env(env)
    assert {"OPENAI_API_KEY", "CARBONIO_PASSWORD", "GOOGLE_TOKEN_KEY"} <= set(imported)
    assert fake_keychain["OPENAI_API_KEY"] == "sk-123"
    text = env.read_text()
    assert "sk-123" not in text and "s3cr3t" not in text
    assert "LLM_MODEL=gpt-x" in text
    # Las líneas migradas quedan comentadas enteras (Compose no las lee como valor).
    assert "\nOPENAI_API_KEY=" not in text and "# OPENAI_API_KEY:" in text
    assert "MONDAY_API_TOKEN" in empty


def test_settings_read_docker_secrets_dir(tmp_path):
    (tmp_path / "carbonio_password").write_text("desde-secreto")
    (tmp_path / "llm_api_key").write_text("")
    s = Settings(_env_file=None, _secrets_dir=tmp_path)
    assert s.carbonio_password.get_secret_value() == "desde-secreto"
    assert s.llm_api_key is None  # vacío = sin valor


def test_compose_passes_secrets_only_in_child_env(monkeypatch, fake_keychain):
    fake_keychain["OPENAI_API_KEY"] = "sk-1"
    seen = {}

    def fake_call(cmd, env, cwd):
        seen.update(cmd=cmd, env=env)
        return 0

    monkeypatch.setattr(keychain.subprocess, "call", fake_call)
    assert keychain.compose(["up", "-d"]) == 0
    assert seen["cmd"] == ["docker", "compose", "up", "-d"]
    assert seen["env"]["OPENAI_API_KEY"] == "sk-1"
    assert seen["env"]["CARBONIO_PASSWORD"] == ""


def test_google_files_sealed_roundtrip(tmp_path):
    key = sealed.new_key()
    path = tmp_path / "token.json"
    sealed.write_json(path, {"refresh_token": "r", "email": "a@gmail.com"}, key)
    assert sealed.is_sealed(path) and b"refresh_token" not in path.read_bytes()
    assert oct(path.stat().st_mode)[-3:] == "600"
    assert sealed.read_json(path, key)["email"] == "a@gmail.com"
    with pytest.raises(sealed.SealedFileError):
        sealed.read_json(path, None)
    with pytest.raises(sealed.SealedFileError):
        sealed.read_json(path, sealed.new_key())


def test_seal_existing_plain_google_files(tmp_path):
    from asistente.connectors.google_oauth import GoogleAccountAuth

    key = sealed.new_key()
    auth = GoogleAccountAuth(tmp_path, "personal", ["calendar.events.readonly"], key)
    auth.client_file.parent.mkdir(parents=True)
    auth.client_file.write_text(json.dumps({"installed": {"client_id": "x"}}))
    auth.token_file.write_text(json.dumps({"refresh_token": "r", "email": "p@gmail.com"}))
    assert set(auth.seal_files()) == {"personal_client.json", "personal.json"}
    assert sealed.is_sealed(auth.token_file) and sealed.is_sealed(auth.client_file)
    assert auth.email() == "p@gmail.com"
    assert auth.seal_files() == []


def test_sealing_an_existing_file_makes_it_private(tmp_path):
    """El cliente de Google descargado queda 0644; al cifrarlo en el lugar pasa a 0600."""
    import os
    import stat

    from cryptography.fernet import Fernet

    from asistente.connectors import sealed

    path = tmp_path / "personal_client.json"
    path.write_text('{"installed": {}}')
    os.chmod(path, 0o644)
    sealed.write_json(path, sealed.read_json(path, None), Fernet.generate_key().decode())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


async def test_update_run_only_accepts_known_columns(tmp_path):
    import aiosqlite
    import pytest

    from asistente.db import SqliteDatabase
    from asistente.jobs.store import JobStore

    async with aiosqlite.connect(tmp_path / "j.db") as conn:
        store = JobStore(SqliteDatabase(conn), "America/Caracas")
        await store.setup()
        with pytest.raises(ValueError):
            await store.update_run("x", **{"estado = 'hecho', resultado": "y"})
        await store.update_run("x", estado="terminada")  # conocida: sin error
