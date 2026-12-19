"""Embeddings locales (7.6, 11.2): Qwen3-Embedding en llama.cpp, nativo en la Mac.

Ningún texto sale de la máquina para indexar. API compatible con OpenAI
(`/v1/embeddings`): pasar a un servidor de embeddings del banco es cambiar
`EMBEDDINGS_BASE_URL`.

Qwen3-Embedding rinde mejor si la consulta lleva una instrucción y los documentos no.
"""

import httpx
from langchain_core.embeddings import Embeddings

QUERY_INSTRUCTION = (
    "Instruct: Dada una consulta de un ejecutivo, recupera los recuerdos, correos, "
    "documentos o tareas relevantes\nQuery: "
)


class LocalEmbeddings(Embeddings):
    def __init__(
        self,
        url: str,
        api_key: str | None = None,
        model: str = "qwen3-embedding",
        dims: int = 1024,
        timeout_s: float = 60,
        batch: int = 32,
        transport: httpx.BaseTransport | None = None,
        async_transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.url = url.rstrip("/")
        self.model = model
        self.dims = dims
        self.batch = batch
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._sync = httpx.Client(headers=headers, timeout=timeout_s, transport=transport)
        self._async = httpx.AsyncClient(
            headers=headers, timeout=timeout_s, transport=async_transport
        )

    def _body(self, texts: list[str]) -> dict:
        return {"model": self.model, "input": texts, "encoding_format": "float"}

    @staticmethod
    def _vectors(data: dict) -> list[list[float]]:
        items = sorted(data["data"], key=lambda d: d["index"])
        return [d["embedding"] for d in items]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self.batch):
            r = self._sync.post(
                f"{self.url}/v1/embeddings", json=self._body(texts[i : i + self.batch])
            )
            r.raise_for_status()
            out += self._vectors(r.json())
        return out

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([QUERY_INSTRUCTION + text])[0]

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self.batch):
            r = await self._async.post(
                f"{self.url}/v1/embeddings", json=self._body(texts[i : i + self.batch])
            )
            r.raise_for_status()
            out += self._vectors(r.json())
        return out

    async def aembed_query(self, text: str) -> list[float]:
        return (await self.aembed_documents([QUERY_INSTRUCTION + text]))[0]

    async def health(self) -> tuple[bool, str]:
        try:
            vec = await self.aembed_documents(["prueba"])
        except httpx.HTTPError as exc:
            return False, f"{type(exc).__name__}: {exc}"[:200]
        if len(vec[0]) != self.dims:
            return False, f"dimensión {len(vec[0])}, se esperaba {self.dims}"
        return True, f"{self.model} · {self.dims} dimensiones"

    async def aclose(self) -> None:
        self._sync.close()
        await self._async.aclose()


async def open_embeddings(settings, transport=None) -> tuple["LocalEmbeddings | None", dict]:
    """Cliente de embeddings si el servidor local responde; si no, memoria desactivada."""
    key = settings.privacy_llm_api_key
    emb = LocalEmbeddings(
        settings.embeddings_base_url,
        key.get_secret_value() if key else None,
        settings.embeddings_model,
        settings.embeddings_dims,
        async_transport=transport,
    )
    ok, detail = await emb.health()
    if not ok:
        await emb.aclose()
        return None, {"ok": False, "detail": f"embeddings no disponibles: {detail}"}
    return emb, {"ok": True, "detail": detail}
