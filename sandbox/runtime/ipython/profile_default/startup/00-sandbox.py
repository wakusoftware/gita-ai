# Arranque del kernel: importa las bibliotecas pesadas (sandbox caliente) y registra el
# descriptor de gráficos ANTES del backend inline, para leer cada figura antes de que se cierre.
import json as _json
import warnings as _warnings
from pathlib import Path as _Path

import matplotlib.pyplot as plt  # noqa: F401
import numpy as np  # noqa: F401
import pandas as pd  # noqa: F401
import sklearn  # noqa: F401
from IPython import get_ipython as _get_ipython

_warnings.filterwarnings("ignore", category=FutureWarning)
pd.set_option("display.max_columns", 50)
pd.set_option("display.width", 160)

_FIGS = _Path("/tmp/figuras.jsonl")


def _describe_figures():
    """Escribe una descripción textual de cada figura abierta (el modelo no ve la imagen)."""
    try:
        import matplotlib.pyplot as _plt

        for num in _plt.get_fignums():
            fig = _plt.figure(num)
            axes = []
            for ax in fig.get_axes():
                legend = ax.get_legend()
                axes.append(
                    {
                        "titulo": ax.get_title(),
                        "eje_x": ax.get_xlabel(),
                        "eje_y": ax.get_ylabel(),
                        "rango_x": [round(float(v), 4) for v in ax.get_xlim()],
                        "rango_y": [round(float(v), 4) for v in ax.get_ylim()],
                        "lineas": len(ax.get_lines()),
                        "barras_o_areas": len(ax.patches),
                        "puntos_o_colecciones": len(ax.collections),
                        "etiquetas_x": [t.get_text() for t in ax.get_xticklabels()][:30],
                        "leyenda": [t.get_text() for t in legend.get_texts()] if legend else [],
                    }
                )
            title = fig._suptitle.get_text() if fig._suptitle else ""
            with _FIGS.open("a", encoding="utf-8") as fh:
                fh.write(_json.dumps({"titulo": title, "ejes": axes}, ensure_ascii=False) + "\n")
    except Exception as exc:  # noqa: BLE001 - nunca rompe la celda del usuario
        with _FIGS.open("a", encoding="utf-8") as fh:
            fh.write(_json.dumps({"error": str(exc)}) + "\n")


_ip = _get_ipython()
# post_execute corre antes que post_run_cell; el inline cierra las figuras en post_execute.
_ip.events.register("post_execute", _describe_figures)
_ip.run_line_magic("matplotlib", "inline")


def monto(texto) -> float:
    """'Bs. 1.234.567,89' → 1234567.89; 'USD 450,000' → 450000.0; '2,5 millones' → 2500000.0.

    El asistente escribe los montos como texto (p. ej. monto("MONTO_1")); el backend restaura
    el valor real antes de ejecutar, y esta función lo convierte en número.
    """
    import re as _re

    if isinstance(texto, (int, float)):
        return float(texto)
    low = str(texto).lower()
    scale = 1
    for word, factor in (
        ("mil millones", 1e9),
        ("millones", 1e6),
        ("millón", 1e6),
        ("mm", 1e6),
        ("mil", 1e3),
        ("k", 1e3),
        ("m", 1e6),
    ):
        if _re.search(rf"\d\s?{word}\b", low):
            scale = factor
            break
    num = _re.search(r"-?\d[\d.,\s]*", str(texto))
    if not num:
        raise ValueError(f"No hay un número en {texto!r}")
    digits = num.group(0).strip().replace(" ", "")
    if "," in digits and "." in digits:
        dec = "," if digits.rfind(",") > digits.rfind(".") else "."
    elif "," in digits:
        dec = "," if len(digits.rsplit(",", 1)[1]) != 3 else ""
    elif "." in digits:
        dec = "." if len(digits.rsplit(".", 1)[1]) != 3 else ""
    else:
        dec = ""
    for sep in {",", "."} - {dec}:
        digits = digits.replace(sep, "")
    if dec:
        digits = digits.replace(dec, ".")
    return float(digits) * scale
