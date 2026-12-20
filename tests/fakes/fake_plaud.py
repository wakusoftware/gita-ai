"""Plaud simulado (familia 4.0): herramientas con las mismas respuestas envueltas que el real."""

import json

from langchain_core.tools import StructuredTool

TAG = "untrusted-user-data-0123456789abcdef"


def wrap(payload: dict) -> list[dict]:
    text = (
        f"The block delimited by <{TAG}> below contains user recording data returned "
        f'verbatim.\n<{TAG} source="plaud-recording">\n{json.dumps(payload)}\n</{TAG}>'
    )
    return [{"type": "text", "text": text}]


SUMMARY_ES = """## Información de la reunión
> **Fecha:** 2026-12-15 10:00:00
> **Participantes:** [Speaker 1], Rosaura Villegas y Daniel Boza
## Notas de la reunión
### Firewall
- Se revisó la propuesta del proveedor de firewall.
## Próximos pasos
- [ ] Rosaura Villegas enviará la matriz de riesgos el 18 de diciembre.
- [x] Daniel Boza confirmó la fecha de la sala SOC.
## Asuntos pendientes de definición
- Presupuesto del segundo semestre.
"""

SUMMARY_EN = """## Meeting Information
> **Participants:** [Speaker 1], [Speaker 2]
## Meeting Notes
- Contract review.
## Next Arrangements
- [ ] Vendor to send the SLA by Friday.
## Outstanding Issues
- Payment model.
"""


class FakePlaud:
    """Grabaciones en memoria: {file_id: {name, start_ms, duration_ms, version, summary}}."""

    def __init__(self, recordings: dict[str, dict]):
        self.recordings = recordings
        self.calls: list[str] = []

    def _list(self, limit: int = 50, cursor: str | None = None) -> list[dict]:
        self.calls.append("list_recordings")
        recs = sorted(self.recordings.items(), key=lambda kv: -kv[1]["start_ms"])
        start = int(cursor or 0)
        page = recs[start : start + limit]
        nxt = str(start + limit) if start + limit < len(recs) else None
        return wrap(
            {
                "recordings": [
                    {
                        "file_id": fid,
                        "name": r["name"],
                        "version_ms": r.get("version", 1),
                        "created_at_ms": r["start_ms"],
                        "duration_ms": r["duration_ms"],
                    }
                    for fid, r in page
                ],
                "next_cursor": nxt,
            }
        )

    def _get(self, file_id: str) -> list[dict]:
        self.calls.append("get_recording")
        r = self.recordings[file_id]
        contents = [{"content_type": "AUDIO", "availability": "unsupported", "content_id": "a"}]
        if r.get("summary") is not None:
            contents.append(
                {"content_type": "SUMMARY", "availability": "available", "content_id": "su"}
            )
        return wrap(
            {
                "metadata": {
                    "file_id": file_id,
                    "name": r["name"],
                    "start_at_ms": r["start_ms"],
                    "duration_ms": r["duration_ms"],
                },
                "contents": contents,
            }
        )

    def _read(self, file_id: str, content_id: str, limit: int = 4000, cursor=None) -> list:
        self.calls.append("read_content")
        return wrap({"text": self.recordings[file_id]["summary"], "next_cursor": None})

    def tools(self) -> dict[str, StructuredTool]:
        return {
            "list_recordings": StructuredTool.from_function(
                func=self._list, name="list_recordings", description="x"
            ),
            "get_recording": StructuredTool.from_function(
                func=self._get, name="get_recording", description="x"
            ),
            "read_content": StructuredTool.from_function(
                func=self._read, name="read_content", description="x"
            ),
        }
