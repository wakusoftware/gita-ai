"""Portafolio de proyectos (spec 9.1, punto 3, y 10.2): Proyectos GITA y GSI.

Lee los tableros por GraphQL de **solo lectura**, sin el modelo: nada de esto sale hacia
OpenAI. Calcula, por tablero, las cifras de los gráficos del HUD (fases, riesgo, avance real
frente al esperado, grupos) y la lista de proyectos en riesgo con su motivo, según las reglas
de `config/briefing.yaml`. Cada tablero trae columnas distintas (GITA tiene Riesgo pero no
avance cargado; GSI, avance y avance esperado pero no Riesgo): lo que falta queda en `None`
y la interfaz no dibuja ese gráfico.
"""

import asyncio
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from asistente.connectors.asignaciones import _column, _fold, _values
from asistente.connectors.monday_boards import Board
from asistente.knowledge.sources import MondayReader

QUERY = """
query($board: [ID!], $cursor: String) {
  boards(ids: $board) {
    name
    items_page(limit: 500, cursor: $cursor) {
      cursor
      items { id name url updated_at group { title } column_values { id type text } }
    }
  }
}
"""
NEXT = """
query($cursor: String!) {
  next_items_page(limit: 500, cursor: $cursor) {
    cursor
    items { id name url updated_at group { title } column_values { id type text } }
  }
}
"""
SIN_DATO = "Sin dato"
EMOJI_RE = re.compile(r"^[^\wÁÉÍÓÚÑáéíóúñ¿¡(]+")
WEEKDAYS = ["lun", "mar", "mie", "jue", "vie", "sab", "dom"]


@dataclass
class BriefingConfig:
    dias: list[str] = field(default_factory=lambda: WEEKDAYS[:5])
    jornada: tuple[str, str] = ("08:00", "17:00")
    reuniones_recientes_horas: int = 48
    minutas_relacionadas_dias: int = 90
    riesgo: dict[str, Any] = field(default_factory=dict)
    max_en_riesgo: int = 8
    fases_cerradas: list[str] = field(default_factory=lambda: ["Completado", "Cancelado"])
    orden_fases: list[str] = field(default_factory=list)
    tableros: list[dict] = field(default_factory=list)

    @classmethod
    def load(cls, config_dir: Path) -> "BriefingConfig":
        path = config_dir / "briefing.yaml"
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
        raw = raw or {}
        if "jornada" in raw:
            raw["jornada"] = tuple(raw["jornada"])
        return cls(**{k: v for k, v in raw.items() if k in cls.__dataclass_fields__})

    def rule(self, name: str, default):
        return self.riesgo.get(name, default)

    def weekday_on(self, day: date) -> bool:
        return WEEKDAYS[day.weekday()] in [_fold(d)[:3] for d in self.dias]


def _number(text: str | None) -> float | None:
    try:
        return round(float((text or "").replace(",", ".").replace("%", "").strip()), 1)
    except ValueError:
        return None


def _timeline(text: str | None) -> tuple[date | None, date | None]:
    """'2026-09-01 - 2026-10-30' -> (inicio, fin)."""
    found = re.findall(r"\d{4}-\d{2}-\d{2}", text or "")
    dates = [date.fromisoformat(d) for d in found]
    if not dates:
        return None, None
    return dates[0], dates[-1]


def clean_group(title: str) -> str:
    return EMOJI_RE.sub("", title or "").strip() or SIN_DATO


async def read_items(reader: MondayReader, board_id: int) -> list[dict]:
    data = await reader._query(QUERY, {"board": [str(board_id)], "cursor": None})
    boards = data.get("boards") or []
    if not boards:
        return []
    page = boards[0]["items_page"]
    items, cursor = list(page["items"]), page.get("cursor")
    while cursor:
        nxt = (await reader._query(NEXT, {"cursor": cursor}))["next_items_page"]
        items += nxt["items"]
        cursor = nxt.get("cursor")
    return items


def _phase_key(phase: str, order: list[str]) -> tuple[int, str]:
    folded = _fold(phase)
    for i, name in enumerate(order):
        if folded.startswith(_fold(name)):
            return i, folded
    return len(order), folded


def _phase_label(phase: str, order: list[str]) -> str:
    """Une variantes de una fase ('En Conceptualización (Definición…)' -> la del orden)."""
    folded = _fold(phase)
    for name in order:
        if folded.startswith(_fold(name)):
            return name
    return phase or SIN_DATO


def project_rows(board: Board, items: list[dict], cfg: BriefingConfig, today: date) -> list[dict]:
    """Un registro por proyecto con sus datos y, si está activo, su nivel de riesgo."""
    col = {
        "fase": _column(board, "fase"),
        "riesgo": _column(board, "riesgo"),
        "prioridad": _column(board, "prioridad"),
        "responsable": _column(board, "responsable"),
        "lider": _column(board, "lider"),
        "real": _column(board, "avance de la fase", "avance"),
        "esperado": _column(board, "avance esperado"),
        "cronograma": _column(board, "cronograma"),
        "objetivo": _column(board, "objetivo"),
    }
    grouping = next(
        (t.get("agrupar", "grupo") for t in cfg.tableros if t.get("key") == board.key), "grupo"
    )
    group_col = None if _fold(grouping) == "grupo" else _column(board, _fold(grouping))
    closed = {_fold(f) for f in cfg.fases_cerradas}
    alto = {_fold(v) for v in cfg.rule("alto", ["Alto"])}
    medio = {_fold(v) for v in cfg.rule("medio", ["Medio"])}
    rows = []
    for item in items:
        v = _values(item)
        phase_raw = v.get(col["fase"] or "", "")
        phase = _phase_label(phase_raw, cfg.orden_fases) if phase_raw else SIN_DATO
        start, end = _timeline(v.get(col["cronograma"] or ""))
        real = _number(v.get(col["real"] or ""))
        expected = _number(v.get(col["esperado"] or ""))
        group = (
            clean_group((item.get("group") or {}).get("title", ""))
            if group_col is None
            else (v.get(group_col) or SIN_DATO)
        )
        row = {
            "id": str(item.get("id")),
            "nombre": item.get("name", ""),
            "enlace": item.get("url", ""),
            "grupo": group,
            "fase": phase,
            "riesgo": (v.get(col["riesgo"]) or None) if col["riesgo"] else None,
            "prioridad": v.get(col["prioridad"] or "") or None,
            "responsable": v.get(col["responsable"] or "") or v.get(col["lider"] or "") or None,
            "real": real,
            "esperado": expected,
            "desvio": round(expected - real, 1)
            if real is not None and expected is not None
            else None,
            "inicio": start.isoformat() if start else None,
            "fin": end.isoformat() if end else None,
            "actualizado": item.get("updated_at"),
            "objetivo": v.get(col["objetivo"] or "") or None,
            "activo": _fold(phase_raw) not in closed
            and not any(_fold(phase_raw).startswith(c) for c in closed if c),
            "nivel": None,
            "motivos": [],
        }
        if row["activo"]:
            _assess(row, end, today, cfg, alto, medio)
        rows.append(row)
    return rows


def _assess(row: dict, end: date | None, today: date, cfg, alto: set, medio: set) -> None:
    reasons_hi, reasons_mid = [], []
    risk = _fold(row["riesgo"] or "")
    if risk and risk in alto:
        reasons_hi.append(f"Riesgo {row['riesgo']} en Monday")
    elif risk and risk in medio:
        reasons_mid.append(f"Riesgo {row['riesgo']} en Monday")
    gap = row["desvio"]
    if gap is not None:
        text = f"Avance {row['real']:g} % frente a {row['esperado']:g} % esperado"
        if gap >= cfg.rule("desvio_alto", 15):
            reasons_hi.append(text)
        elif gap >= cfg.rule("desvio_medio", 8):
            reasons_mid.append(text)
    done = row["real"] is not None and row["real"] >= 100
    if end and not done:
        days = (end - today).days
        if days < 0:
            reasons_hi.append(f"Cronograma vencido hace {-days} días")
        elif days <= cfg.rule("dias_para_cierre", 14) and (row["real"] is None or row["real"] < 90):
            progress = (
                f"{row['real']:g} % de avance" if row["real"] is not None else "sin avance cargado"
            )
            reasons_mid.append(f"Cierra en {days} días con {progress}")
    if reasons_hi:
        row["nivel"], row["motivos"] = "alto", reasons_hi + reasons_mid
    elif reasons_mid:
        row["nivel"], row["motivos"] = "medio", reasons_mid


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 1) if values else None


def board_stats(board: Board, rows: list[dict], cfg: BriefingConfig) -> dict:
    active = [r for r in rows if r["activo"]]
    phases: dict[str, int] = {}
    for r in rows:
        phases[r["fase"]] = phases.get(r["fase"], 0) + 1
    by_phase = [
        {"fase": f, "n": n}
        for f, n in sorted(phases.items(), key=lambda kv: _phase_key(kv[0], cfg.orden_fases))
    ]
    has_risk_col = any(r["riesgo"] is not None for r in rows) or _column(board, "riesgo")
    risk = None
    if has_risk_col:
        counts = {"Alto": 0, "Medio": 0, "Bajo": 0, SIN_DATO: 0}
        for r in active:
            label = (r["riesgo"] or SIN_DATO).capitalize() if r["riesgo"] else SIN_DATO
            counts[label if label in counts else SIN_DATO] += 1
        risk = [{"nivel": k, "n": v} for k, v in counts.items()]
    groups: dict[str, list[dict]] = {}
    for r in active:
        groups.setdefault(r["grupo"], []).append(r)
    by_group = sorted(
        (
            {
                "grupo": g,
                "n": len(rs),
                "avance_promedio": _mean([r["real"] for r in rs if r["real"] is not None]),
                "en_riesgo": sum(1 for r in rs if r["nivel"] == "alto"),
            }
            for g, rs in groups.items()
        ),
        key=lambda x: -x["n"],
    )
    progress = sorted(
        (
            {
                k: r[k]
                for k in ("id", "nombre", "enlace", "real", "esperado", "desvio", "nivel", "fase")
            }
            for r in active
            if r["real"] is not None or r["esperado"] is not None
        ),
        key=lambda x: -(x["desvio"] if x["desvio"] is not None else -999),
    )
    return {
        "key": board.key,
        "nombre": board.name,
        "enlace": board.url,
        "total": len(rows),
        "activos": len(active),
        "completados": sum(1 for r in rows if _fold(r["fase"]).startswith("complet")),
        "en_riesgo": sum(1 for r in active if r["nivel"] == "alto"),
        "atencion": sum(1 for r in active if r["nivel"] == "medio"),
        "vencidos": sum(
            1 for r in active if any(m.startswith("Cronograma vencido") for m in r["motivos"])
        ),
        "avance_promedio": _mean([r["real"] for r in active if r["real"] is not None]),
        "esperado_promedio": _mean([r["esperado"] for r in active if r["esperado"] is not None]),
        "por_fase": by_phase,
        "por_riesgo": risk,
        "por_grupo": by_group,
        "avance": progress or None,
    }


def at_risk(rows: list[dict]) -> list[dict]:
    """Proyectos en riesgo, del más grave al menos: nivel, número de motivos, desvío."""
    flagged = [r for r in rows if r["nivel"]]
    return sorted(
        flagged,
        key=lambda r: (
            0 if r["nivel"] == "alto" else 1,
            -len(r["motivos"]),
            -(r["desvio"] or 0),
            r["nombre"],
        ),
    )


def snapshot_of(rows_by_board: dict[str, list[dict]]) -> dict[str, dict]:
    """Foto que se guarda con cada briefing para ver los cambios al día siguiente."""
    return {
        r["id"]: {
            "tablero": key,
            "nombre": r["nombre"],
            "enlace": r["enlace"],
            "fase": r["fase"],
            "riesgo": r["riesgo"],
            "real": r["real"],
            "esperado": r["esperado"],
            "fin": r["fin"],
            "nivel": r["nivel"],
        }
        for key, rows in rows_by_board.items()
        for r in rows
    }


NIVEL = {None: "sin riesgo", "medio": "atención", "alto": "en riesgo"}


def changes(before: dict[str, dict] | None, after: dict[str, dict], limit: int = 12) -> list[dict]:
    """Cambios de fase, riesgo, avance y nivel entre dos fotos."""
    if not before:
        return []
    out = []
    for pid, now in after.items():
        prev = before.get(pid)
        base = {"nombre": now["nombre"], "enlace": now["enlace"], "tablero": now["tablero"]}
        if prev is None:
            out.append({**base, "cambio": "Proyecto nuevo en el tablero", "peor": False})
            continue
        notes, worse = [], False
        if prev.get("fase") != now["fase"]:
            notes.append(f"Fase: {prev.get('fase')} → {now['fase']}")
        if (prev.get("riesgo") or None) != (now["riesgo"] or None):
            notes.append(f"Riesgo: {prev.get('riesgo') or SIN_DATO} → {now['riesgo'] or SIN_DATO}")
        if prev.get("real") is not None and now["real"] is not None and prev["real"] != now["real"]:
            notes.append(f"Avance: {prev['real']:g} → {now['real']:g} %")
        rank = {None: 0, "medio": 1, "alto": 2}
        if rank.get(prev.get("nivel"), 0) != rank.get(now["nivel"], 0):
            worse = rank.get(now["nivel"], 0) > rank.get(prev.get("nivel"), 0)
            notes.append(f"Pasó a {NIVEL[now['nivel']]}")
        if notes:
            out.append({**base, "cambio": " · ".join(notes), "peor": worse})
    out.sort(key=lambda c: (not c["peor"], c["nombre"]))
    return out[:limit]


class Portfolio:
    """Lee los tableros de proyectos y arma las cifras; caché corta para el HUD."""

    CACHE_S = 300

    def __init__(self, reader: MondayReader, boards: list[Board], cfg: BriefingConfig):
        self.reader = reader
        by_key = {b.key: b for b in boards}
        self.boards = [by_key[t["key"]] for t in cfg.tableros if t.get("key") in by_key]
        self.cfg = cfg
        self._cache: tuple[float, dict] | None = None

    async def read(self, today: date, fresh: bool = False) -> dict:
        loop = asyncio.get_running_loop()
        if not fresh and self._cache and loop.time() - self._cache[0] < self.CACHE_S:
            return self._cache[1]
        results = await asyncio.gather(
            *(read_items(self.reader, b.id) for b in self.boards), return_exceptions=True
        )
        rows_by_board, stats, errors = {}, [], []
        for board, items in zip(self.boards, results, strict=True):
            if isinstance(items, BaseException):
                errors.append(f"No se pudo leer {board.name}.")
                continue
            rows = project_rows(board, items, self.cfg, today)
            rows_by_board[board.key] = rows
            stats.append(board_stats(board, rows, self.cfg))
        data = {"rows": rows_by_board, "tableros": stats, "errores": errors}
        if not errors:
            self._cache = (loop.time(), data)
        return data
