"""Estilo de los documentos generados (`config/plantillas/estilo.yaml`) y texto en línea."""

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

INLINE = re.compile(r"(\*\*[^*\n]+\*\*|\*[^*\n]+\*)")


@dataclass
class Style:
    primario: str = "1F3864"
    acento: str = "2E75B6"
    texto: str = "262626"
    suave: str = "7F7F7F"
    tabla_cabecera: str = "1F3864"
    tabla_cebra: str = "EEF3FA"
    fuente_titulos: str = "Calibri"
    fuente_cuerpo: str = "Calibri"
    pie: str = "Documento de trabajo"
    base_docx: Path | None = None
    logo: bytes | None = field(default=None, repr=False)

    @classmethod
    def load(cls, config_dir: Path) -> "Style":
        folder = config_dir / "plantillas"
        path = folder / "estilo.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
        data = data or {}
        colors = {k: str(v).lstrip("#") for k, v in (data.get("colores") or {}).items()}
        fonts = data.get("fuentes") or {}
        style = cls(
            **{k: v for k, v in colors.items() if k in cls.__dataclass_fields__},
            fuente_titulos=fonts.get("titulos", "Calibri"),
            fuente_cuerpo=fonts.get("cuerpo", "Calibri"),
            pie=str(data.get("pie") or cls.pie),
        )
        if (folder / "documento.docx").exists():
            style.base_docx = folder / "documento.docx"
        if (folder / "logo.png").exists():
            style.logo = (folder / "logo.png").read_bytes()
        return style


def runs(text: str) -> list[tuple[str, bool, bool]]:
    """'Hola **mundo**' → [('Hola ', False, False), ('mundo', True, False)]."""
    out = []
    for part in INLINE.split(text or ""):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            out.append((part[2:-2], True, False))
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            out.append((part[1:-1], False, True))
        else:
            out.append((part, False, False))
    return out


def plain(text: str) -> str:
    return "".join(t for t, _, _ in runs(text))
