"""Lectura de páginas web (7.11): solo https, solo texto, sin acceso a la red interna.

Defensas contra SSRF:
- solo `https` y puerto 443;
- el nombre se resuelve aquí y se rechaza si alguna dirección es privada, local, de enlace,
  reservada o multidifusión (incluye 127/8, 10/8, 172.16/12, 192.168/16, 169.254/16, ::1,
  fc00::/7, fe80::/10), y los nombres internos (`db`, `sandbox`, `host.docker.internal`…);
- la conexión va a la dirección **ya comprobada** (sin segunda resolución: evita el
  *DNS rebinding*), con el nombre original en `Host` y en SNI, así el certificado se valida
  contra el nombre real;
- las redirecciones se siguen a mano (hasta 5) y cada destino se comprueba de nuevo;
- tamaño máximo, tipos HTML, texto y PDF; sin cookies, sin JavaScript, agente genérico.
"""

import asyncio
import io
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

USER_AGENT = "Mozilla/5.0 (compatible; lector-web/1.0)"
MAX_REDIRECTS = 5
BLOCKED_HOSTS = {
    "localhost",
    "db",
    "sandbox",
    "searxng",
    "asistente",
    "host.docker.internal",
    "gateway.docker.internal",
    "metadata.google.internal",
}
BLOCKED_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".corp")
TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
PDF_TYPE = "application/pdf"

Resolver = Callable[[str], Awaitable[list[str]]]


class PageError(Exception):
    """La página no se puede leer (el mensaje va al modelo, sin detalles internos)."""


@dataclass
class Page:
    url: str
    titulo: str
    texto: str
    tipo: str
    recortado: bool


async def system_resolver(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(
        host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
    )
    return sorted({info[4][0] for info in infos})


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def check_url(url: str) -> tuple[str, str]:
    """Valida la forma de la URL. Devuelve (url normalizada, nombre del servidor)."""
    parts = urlsplit(url.strip())
    if parts.scheme != "https":
        raise PageError("Solo se leen páginas https.")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host or parts.username or parts.password:
        raise PageError("Dirección no válida.")
    if parts.port not in (None, 443):
        raise PageError("Solo se leen páginas en el puerto estándar (443).")
    if host in BLOCKED_HOSTS or host.endswith(BLOCKED_SUFFIXES) or "." not in host:
        raise PageError("Dirección interna: no se lee.")
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None and not _public(str(literal)):
        raise PageError("Dirección interna: no se lee.")
    clean = urlunsplit(("https", parts.netloc.split("@")[-1], parts.path or "/", parts.query, ""))
    return clean, host


async def _safe_address(host: str, resolver: Resolver) -> str:
    try:
        addresses = await resolver(host)
    except OSError as exc:
        raise PageError("No se pudo resolver la dirección.") from exc
    if not addresses:
        raise PageError("No se pudo resolver la dirección.")
    if not all(_public(a) for a in addresses):
        raise PageError("La dirección apunta a una red interna: no se lee.")
    return addresses[0]


class PageReader:
    def __init__(
        self,
        max_bytes: int = 5_000_000,
        max_chars: int = 20_000,
        timeout_s: float = 15,
        resolver: Resolver = system_resolver,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.max_bytes = max_bytes
        self.max_chars = max_chars
        self.resolver = resolver
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=timeout_s,
            follow_redirects=False,
            trust_env=False,  # sin proxies del entorno
            headers={"User-Agent": USER_AGENT, "Accept-Language": "es,en;q=0.8"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def read(self, url: str) -> Page:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            current, host = check_url(current)
            address = await _safe_address(host, self.resolver)
            response = await self._get(current, host, address)
            if response.is_redirect:
                location = response.headers.get("location")
                await response.aclose()
                if not location:
                    raise PageError("Redirección sin destino.")
                current = urljoin(current, location)
                continue
            return await self._page(current, response)
        raise PageError("Demasiadas redirecciones.")

    async def _get(self, url: str, host: str, address: str) -> httpx.Response:
        parts = urlsplit(url)
        ip_host = f"[{address}]" if ":" in address else address
        pinned = urlunsplit(("https", ip_host, parts.path, parts.query, ""))
        request = self._client.build_request(
            "GET",
            pinned,
            headers={"Host": host},
            extensions={"sni_hostname": host},
        )
        try:
            return await self._client.send(request, stream=True)
        except httpx.HTTPError as exc:
            raise PageError(f"No se pudo leer la página ({type(exc).__name__}).") from exc

    async def _page(self, url: str, response: httpx.Response) -> Page:
        try:
            if response.status_code >= 400:
                raise PageError(f"La página respondió {response.status_code}.")
            kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if kind not in (*TEXT_TYPES, PDF_TYPE):
                raise PageError(f"Tipo de contenido no admitido: {kind or 'desconocido'}.")
            declared = response.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > self.max_bytes:
                raise PageError("La página es demasiado grande.")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > self.max_bytes:
                    raise PageError("La página es demasiado grande.")
        finally:
            await response.aclose()
        if kind == PDF_TYPE:
            title, text = pdf_text(bytes(body))
        elif kind == "text/plain":
            title, text = "", bytes(body).decode(response.encoding or "utf-8", "replace")
        else:
            title, text = html_text(bytes(body))
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        cut = len(text) > self.max_chars
        return Page(url, title.strip(), text[: self.max_chars], kind, cut)


DROP_TAGS = (
    "script", "style", "noscript", "template", "svg", "iframe", "form", "nav", "header",
    "footer", "aside", "button", "input", "select",
)  # fmt: skip
BLOCK_TAGS = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "br", "section",
              "article", "blockquote", "pre", "table", "ul", "ol", "dd", "dt"}  # fmt: skip


def html_text(body: bytes) -> tuple[str, str]:
    from lxml import html as lxml_html

    try:
        doc = lxml_html.fromstring(body)
    except Exception:  # noqa: BLE001 - HTML roto: sin texto
        return "", ""
    title = (doc.findtext(".//title") or "").strip()
    for el in doc.xpath("|".join(f"//{t}" for t in DROP_TAGS)):
        el.drop_tree()
    root = next(iter(doc.xpath("//main|//article")), None)
    if root is None:
        root = next(iter(doc.xpath("//body")), doc)
    for el in root.iter():
        if isinstance(el.tag, str) and el.tag in BLOCK_TAGS:
            el.tail = "\n" + (el.tail or "")
        if isinstance(el.tag, str) and el.tag in {"h1", "h2", "h3", "h4"}:
            el.text = "\n## " + (el.text or "")
    text = root.text_content()
    lines = [re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in text.splitlines()]
    return title, "\n".join(line for line in lines if line)


def pdf_text(body: bytes) -> tuple[str, str]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(body))
        title = str((reader.metadata or {}).get("/Title") or "")
        pages = [p.extract_text() or "" for p in reader.pages[:60]]
    except Exception as exc:  # noqa: BLE001
        raise PageError("No se pudo leer el PDF.") from exc
    return title, "\n\n".join(pages)
