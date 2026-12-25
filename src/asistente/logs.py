"""Registro del backend sin secretos: la clave de Whisper forma parte de la ruta (spec 8.3) y
httpx escribe la dirección completa de cada llamada."""

import logging
import re

_SECRET_PATH = re.compile(r"(/inference-)[^\s\"'?]+")


class RedactingFormatter(logging.Formatter):
    """Oculta la clave en la línea ya formada: mensaje, argumentos y traza de errores."""

    def format(self, record: logging.LogRecord) -> str:
        return _SECRET_PATH.sub(r"\1***", super().format(record))


def setup(level: str) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingFormatter(logging.BASIC_FORMAT))
    logging.basicConfig(level=level, handlers=[handler])
