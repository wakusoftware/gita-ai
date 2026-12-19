"""Base de datos y embeddings locales (H4a): sin Postgres real ni red."""

from asistente.memory.embeddings import LocalEmbeddings, open_embeddings
from asistente.settings import Settings
from tests.fakes import fake_embeddings


def emb() -> LocalEmbeddings:
    return LocalEmbeddings(
        "http://emb.local",
        transport=fake_embeddings.transport(),
        async_transport=fake_embeddings.transport(),
    )


def test_postgres_dsn_adds_secret_password():
    s = Settings(
        _env_file=None,
        database_url="postgresql://asistente@db:5432/asistente",
        postgres_password="p@ss/word",
    )
    assert s.postgres_dsn == "postgresql://asistente:p%40ss%2Fword@db:5432/asistente"
    assert "p@ss" not in s.database_url


async def test_embeddings_batches_and_query_instruction():
    e = emb()
    e.batch = 2
    vecs = await e.aembed_documents(["a uno", "b dos", "c tres"])
    assert len(vecs) == 3 and len(vecs[0]) == 1024
    ok, detail = await e.health()
    assert ok and "1024" in detail
    await e.aclose()


async def test_open_embeddings_reports_unavailable(settings):
    client, status = await open_embeddings(settings)  # puerto 9: no hay servidor
    assert client is None and not status["ok"]


async def test_store_semantic_search_with_local_embeddings():
    from langgraph.store.memory import InMemoryStore

    e = emb()
    store = InMemoryStore(index={"dims": 1024, "embed": e, "fields": ["texto"]})
    ns = ("memoria", "usuario")
    await store.aput(ns, "1", {"texto": "Prefiere las reuniones temprano en la mañana"})
    await store.aput(ns, "2", {"texto": "El presupuesto de redes se revisa en marzo"})
    hits = await store.asearch(ns, query="¿cuándo prefiere las reuniones?", limit=1)
    assert hits[0].key == "1"
    await e.aclose()


async def test_runtime_reports_storage(settings):
    from langchain_core.messages import AIMessage

    from asistente.api.runtime import start_runtime
    from tests.unit.test_api import profile

    main, fast = profile([AIMessage("hola")]), profile([AIMessage("resumen")])
    rt = await start_runtime(
        settings, main=main, fast=fast, embeddings_transport=fake_embeddings.transport()
    )
    try:
        assert rt.database == "sqlite" and rt.memory_status["ok"] and rt.store is not None
    finally:
        await rt.aclose()
