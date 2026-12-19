"""llama-server simulado (API compatible con OpenAI) para el detector Qwen, sin red."""

import json

import httpx

KNOWN = {
    "Ana Pérez": "PERSONA",
    "Luis Gómez": "PERSONA",
    "Carla Ruiz": "PERSONA",
    "Teresa Rodríguez": "PERSONA",
    "Pedro Gómez": "PERSONA",
    "Estratek": "ORG",
    "Proyecto Atalaya": "INTERNO",
    "dos millones de bolívares": "MONTO",
}
HALLUCINATED = "Fulano Inventado"


class FakeQwen:
    """`mode`: ok | down | bad_json | error. Cuenta las llamadas para probar la caché."""

    def __init__(self, mode: str = "ok"):
        self.mode = mode
        self.calls = 0
        self.texts: list[str] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.mode == "down":
            raise httpx.ConnectError("conexión rechazada", request=request)
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        self.calls += 1
        if self.mode == "error":
            return httpx.Response(503, json={"error": "loading model"})
        body = json.loads(request.content)
        text = body["messages"][-1]["content"]
        self.texts.append(text)
        if self.mode == "bad_json":
            content = "no es json"
        else:
            keys = {"PERSONA": "personas", "ORG": "organizaciones", "INTERNO": "internos"}
            out = {k: [] for k in [*keys.values(), "montos"]}
            for value, kind in KNOWN.items():
                if value in text:
                    out[keys.get(kind, "montos")].append(value)
            out["personas"].append(HALLUCINATED)  # no está en el texto
            content = json.dumps(out, ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
