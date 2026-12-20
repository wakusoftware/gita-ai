"""Estructura de un documento generado (spec 7.10): el modelo entrega datos, no archivos.

`bloques` en orden (títulos, párrafos, viñetas, tablas, imágenes…), y el backend lo genera en
Word, PDF, Markdown o texto. El texto admite **negrita** e *itálica* en línea; nada más se
interpreta (sin HTML ni campos). Las presentaciones quedan para más adelante (decisión del
dueño, 2026-12-20).
"""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

MAX_BLOCKS = 400


class Tabla(BaseModel):
    columnas: list[str] = Field(min_length=1, max_length=12)
    filas: list[list[str | int | float | None]] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def _shape(self) -> "Tabla":
        # Celdas a texto (el modelo a veces manda números) y filas al ancho de las columnas.
        n = len(self.columnas)
        cells = [["" if v is None else str(v) for v in r] for r in self.filas]
        self.filas = [(r + [""] * n)[:n] for r in cells]
        return self


class Bloque(BaseModel):
    tipo: Literal["titulo", "parrafo", "vinetas", "numerada", "tabla", "imagen", "cita", "salto"]
    texto: str | None = Field(
        default=None, description="titulo, parrafo y cita: el texto. Admite **negrita**."
    )
    nivel: int = Field(default=1, ge=1, le=3, description="titulo: 1 a 3")
    items: list[str] = Field(default_factory=list, description="vinetas y numerada")
    tabla: Tabla | None = None
    imagen: str | None = Field(
        default=None,
        description="imagen: nombre de un gráfico generado en esta conversación, "
        "p. ej. 'grafico-2-1.png' (en md y txt queda como referencia)",
    )
    pie: str | None = Field(default=None, description="imagen o tabla: leyenda")


class Documento(BaseModel):
    formato: Literal["docx", "pdf", "md", "txt"] = Field(
        description="docx (Word), pdf, md (Markdown) o txt (texto plano)"
    )
    titulo: str = Field(min_length=1, max_length=200)
    subtitulo: str | None = None
    autor: str | None = Field(default=None, description="Por omisión, el usuario")
    bloques: list[Bloque] = Field(min_length=1, max_length=MAX_BLOCKS)
    fuentes: list[str] = Field(
        default_factory=list, description="Fuentes de los datos, una por línea"
    )
    nombre_archivo: str | None = Field(default=None, description="Sin extensión; opcional")

    def images(self) -> list[str]:
        return [b.imagen for b in self.bloques if b.imagen]
