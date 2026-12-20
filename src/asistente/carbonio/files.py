"""Carbonio Files restringido a una carpeta raíz (`tars`) y sus subcarpetas (6.6).

Toda operación verifica primero que los nodos involucrados estén dentro de la raíz: el resto
de Files no existe para el asistente.
"""

from typing import Any

from asistente.carbonio.client import CarbonioClient, CarbonioError
from asistente.carbonio.text import extract_text

NODE_FIELDS = "id name __typename updated_at ... on File { extension mime_type size version }"
PAGE = 50  # máximo que acepta Carbonio Files
MAX_DEPTH = 30


class OutOfScope(CarbonioError):
    """El nodo no está dentro de la carpeta permitida."""


def display_name(node: dict) -> str:
    ext = node.get("extension")
    return f"{node['name']}.{ext}" if ext and not node["name"].endswith(f".{ext}") else node["name"]


def _summary(node: dict) -> dict:
    out = {"id": node["id"], "nombre": display_name(node), "tipo": node.get("__typename")}
    for key in ("mime_type", "size", "version", "updated_at"):
        if node.get(key) is not None:
            out[key] = node[key]
    return out


class ScopedFiles:
    def __init__(self, client: CarbonioClient, root_id: str):
        self._c = client
        self.root_id = root_id
        self._inside: dict[str, bool] = {root_id: True}

    async def _node(self, node_id: str) -> dict:
        data = await self._c.graphql(
            f"query($id: ID!) {{ getNode(node_id: $id) {{ {NODE_FIELDS} parent {{ id }} }} }}",
            {"id": node_id},
        )
        node = data.get("getNode")
        if not node:
            raise OutOfScope("Ese archivo o carpeta no existe dentro de la carpeta permitida.")
        return node

    async def is_inside(self, node_id: str) -> bool:
        """True si el nodo es la raíz o tiene a la raíz como ancestro."""
        if node_id in self._inside:
            return self._inside[node_id]
        chain, current, inside = [], node_id, False
        for _ in range(MAX_DEPTH):
            if current in self._inside:
                inside = self._inside[current]
                break
            chain.append(current)
            try:
                node = await self._node(current)
            except OutOfScope:
                break
            parent = (node.get("parent") or {}).get("id")
            if not parent:
                break
            current = parent
        for n in chain:
            self._inside[n] = inside
        return inside

    async def ensure_inside(self, *node_ids: str) -> None:
        for node_id in node_ids:
            if not node_id or not await self.is_inside(node_id):
                raise OutOfScope(
                    "Solo puedo trabajar dentro de la carpeta tars de Files; "
                    f"'{node_id}' está fuera de ella."
                )

    async def check_args(self, tool: str, args: dict[str, Any]) -> str | None:
        """Verificación previa para la tarjeta de aprobación y la barrera."""
        ids = [args.get(k) for k in ("node_id", "folder_id", "parent_id", "destination_id")]
        try:
            await self.ensure_inside(*[i for i in ids if i])
        except OutOfScope as exc:
            return str(exc)
        return None

    # --- lectura --------------------------------------------------------------

    async def list_folder(self, folder_id: str | None = None) -> list[dict]:
        folder_id = folder_id or self.root_id
        await self.ensure_inside(folder_id)
        data = await self._c.graphql(
            "query($id: ID!, $limit: Int!) { getNode(node_id: $id) { __typename "
            "... on Folder { children(limit: $limit, sort: NAME_ASC) "
            f"{{ nodes {{ {NODE_FIELDS} }} }} }} }} }}",
            {"id": folder_id, "limit": PAGE},
        )
        node = data.get("getNode") or {}
        if node.get("__typename") != "Folder":
            raise CarbonioError("Eso no es una carpeta.")
        return [_summary(n) for n in node["children"]["nodes"]]

    async def search(self, keywords: list[str]) -> list[dict]:
        data = await self._c.graphql(
            "query($k: [String!], $f: String, $limit: Int!) { findNodes(keywords: $k, "
            "folder_id: $f, cascade: true, limit: $limit, sort: NAME_ASC) "
            f"{{ nodes {{ {NODE_FIELDS} }} }} }}",
            {"k": keywords, "f": self.root_id, "limit": PAGE},
        )
        nodes = (data.get("findNodes") or {}).get("nodes") or []
        # Doble control: findNodes ya filtra por carpeta, pero se verifica cada resultado.
        return [_summary(n) for n in nodes if await self.is_inside(n["id"])]

    async def read(self, node_id: str) -> dict:
        await self.ensure_inside(node_id)
        node = await self._node(node_id)
        if node.get("__typename") != "File":
            raise CarbonioError("Eso es una carpeta; usa files_list para ver su contenido.")
        content, mime = await self._c.download(node_id)
        name = display_name(node)
        return {
            **_summary(node),
            "texto": extract_text(content, node.get("mime_type") or mime, name),
        }

    # --- escritura (siempre con aprobación) ------------------------------------

    async def create_folder(self, name: str, parent_id: str | None = None) -> dict:
        parent_id = parent_id or self.root_id
        await self.ensure_inside(parent_id)
        data = await self._c.graphql(
            "mutation($d: String!, $n: String!) { createFolder(destination_id: $d, name: $n) "
            f"{{ {NODE_FIELDS} }} }}",
            {"d": parent_id, "n": name},
        )
        node = data["createFolder"]
        self._inside[node["id"]] = True
        return _summary(node)

    async def upload_text(self, name: str, content: str, parent_id: str | None = None) -> dict:
        parent_id = parent_id or self.root_id
        await self.ensure_inside(parent_id)
        node_id = await self._c.upload(parent_id, name, content.encode("utf-8"))
        self._inside[node_id] = True
        return {"id": node_id, "nombre": name, "carpeta": parent_id}

    async def upload_bytes(self, name: str, content: bytes, parent_id: str | None = None) -> dict:
        parent_id = parent_id or self.root_id
        await self.ensure_inside(parent_id)
        node_id = await self._c.upload(parent_id, name, content)
        self._inside[node_id] = True
        return {"id": node_id, "nombre": name, "carpeta": parent_id, "bytes": len(content)}

    async def update_text(self, node_id: str, content: str) -> dict:
        await self.ensure_inside(node_id)
        node = await self._node(node_id)
        if node.get("__typename") != "File":
            raise CarbonioError("Solo se puede actualizar el contenido de un archivo.")
        version = await self._c.upload_version(node_id, display_name(node), content.encode("utf-8"))
        return {"id": node_id, "nombre": display_name(node), "version": version}

    async def rename(self, node_id: str, new_name: str) -> dict:
        await self.ensure_inside(node_id)
        if node_id == self.root_id:
            raise OutOfScope("La carpeta raíz no se puede renombrar.")
        node = await self._node(node_id)
        ext = node.get("extension")
        # Files guarda el nombre sin la extensión.
        if ext and new_name.lower().endswith(f".{ext.lower()}"):
            new_name = new_name[: -(len(ext) + 1)]
        data = await self._c.graphql(
            "mutation($id: String!, $n: String) { updateNode(node_id: $id, name: $n) "
            f"{{ {NODE_FIELDS} }} }}",
            {"id": node_id, "n": new_name},
        )
        return _summary(data["updateNode"])

    async def move(self, node_id: str, destination_id: str) -> dict:
        await self.ensure_inside(node_id, destination_id)
        if node_id == self.root_id:
            raise OutOfScope("La carpeta raíz no se puede mover.")
        await self._c.graphql(
            "mutation($ids: [ID!], $d: ID!) "
            "{ moveNodes(node_ids: $ids, destination_id: $d) { id } }",
            {"ids": [node_id], "d": destination_id},
        )
        return {"id": node_id, "carpeta_destino": destination_id}
