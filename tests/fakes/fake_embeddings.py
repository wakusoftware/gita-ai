"""Servidor de embeddings simulado (/v1/embeddings, compatible con OpenAI), sin red.

Vectores deterministas por bolsa de palabras: textos que comparten palabras quedan cerca.
"""

import hashlib
import json
import math
import re

import httpx

DIMS = 1024


def vector(text: str) -> list[float]:
    text = text.split("Query: ", 1)[-1]  # la instrucción de consulta no cuenta
    v = [0.0] * DIMS
    for word in re.findall(r"\w+", text.lower()):
        if len(word) < 3 or word in {"los", "las", "que", "del"}:
            continue
        v[int(hashlib.md5(word.encode()).hexdigest(), 16) % DIMS] += 1.0
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / norm for x in v]


def handle(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    data = [
        {"index": i, "embedding": vector(t), "object": "embedding"}
        for i, t in enumerate(body["input"])
    ]
    return httpx.Response(200, json={"data": data, "model": body.get("model")})


def transport() -> httpx.MockTransport:
    return httpx.MockTransport(handle)
