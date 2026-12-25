"""Alineación estratégica (H10, función 2): portafolio ↔ plan estratégico de TI.

Del PMTI (`data/conocimiento/`, configurable) salen los ejes, sus líneas de acción y el
catálogo de iniciativas por año. Cada proyecto activo de GITA y GSI se cruza con las
iniciativas por parecido de embeddings locales (sin el modelo); el dueño puede fijar o
corregir una asignación (tabla `alineacion_fijada`). Resultado: iniciativas vigentes sin
proyecto (huecos), proyectos que no apuntan a ninguna iniciativa, y avance y riesgo por eje.
"""

import logging
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from asistente.strategy.config import StrategyConfig
from asistente.strategy.signals import words

log = logging.getLogger(__name__)

INSTRUCTION = (
    "Instruct: Dado un proyecto de tecnología de un banco central, encuentra la iniciativa del "
    "plan estratégico a la que contribuye\nQuery: "
)
EJE_RE = re.compile(r"^#+\s*[\d.]*\s*Eje\s+([IVX]+)\s*:\s*(.+)$", re.I)
YEAR_RE = re.compile(r"^#+\s*A[ÑN]O\s+(\d+)", re.I)
UNIT_RE = re.compile(r"^#+\s*Iniciativas\s+(.+?)\s*\(A[ñn]o", re.I)
ROW_NUM = re.compile(r"^(\d+)\s*(\(E\))?$")
NONE = "ninguna"
LEXICAL = 0.05


def _clean(text: str) -> str:
    text = re.sub(r"([a-záéíóúñ])-([a-záéíóúñ])", r"\1\2", text or "")  # «segu-ridad»
    return " ".join(text.replace("**", "").split())


def _cells(line: str) -> list[str]:
    return [_clean(c) for c in line.strip().strip("|").split("|")]


@dataclass
class Initiative:
    num: str
    nombre: str
    descripcion: str = ""
    ano: int | None = None
    unidad: str = ""
    plazo: str = ""
    prioridad: str = ""
    recursos: str = ""
    dependencias: str = ""
    eje: str | None = None

    @property
    def texto(self) -> str:
        return f"{self.nombre}. {self.descripcion}".strip()


@dataclass
class Axis:
    id: str
    titulo: str
    objetivo: str = ""
    lineas: list[dict] = field(default_factory=list)  # {nombre, descripcion, unidad}


@dataclass
class Plan:
    documento: str
    ejes: list[Axis]
    iniciativas: list[Initiative]


def parse_plan(text: str, documento: str = "") -> Plan:
    """Ejes (con objetivo y líneas de acción) e iniciativas del catálogo por año."""
    axes: list[Axis] = []
    initiatives: list[Initiative] = []
    axis: Axis | None = None
    year: int | None = None
    unit = ""
    in_catalog = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            if m := EJE_RE.match(line):
                axis, in_catalog = Axis(m.group(1).upper(), _clean(m.group(2))), False
                axes.append(axis)
            elif m := YEAR_RE.match(line):
                year, in_catalog, axis = int(m.group(1)), True, None
            elif m := UNIT_RE.match(line):
                unit = re.sub(r"^(Conjuntas|Estratégicas Clave)\s*", "", _clean(m.group(1)))
                unit = unit.strip("() ")
            elif re.match(r"^#+\s*\d+(\.\d+)*\.?\s", line):
                axis, in_catalog = None, False  # otra sección numerada
            continue
        if not line.startswith("|"):
            continue
        cells = _cells(line)
        if axis is not None:
            if cells and cells[0].lower().startswith("objetivo del eje"):
                axis.objetivo = re.sub(r"(?i)^objetivo del eje\s+[ivx]+\s*", "", cells[0])
            elif len(cells) >= 2 and cells[0] and not cells[0].lower().startswith("línea"):
                axis.lineas.append(
                    {
                        "nombre": cells[0],
                        "descripcion": cells[1],
                        "unidad": cells[2] if len(cells) > 2 else "",
                    }
                )
            continue
        if in_catalog and cells:
            m = ROW_NUM.match(cells[0])
            if not m or len(cells) < 2:
                continue
            cells += [""] * (7 - len(cells))
            initiatives.append(
                Initiative(
                    num=m.group(1),
                    nombre=cells[1],
                    descripcion=cells[2],
                    ano=year,
                    unidad=unit,
                    plazo=cells[3],
                    prioridad=cells[4],
                    recursos=cells[5],
                    dependencias=cells[6],
                )
            )
    return Plan(documento, axes, initiatives)


def _cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def _overlap(a: str, b: str) -> float:
    """Sin embeddings: parecido por palabras en común (0 si no hay ninguna)."""
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return 0.0
    r = len(wa & wb) / min(len(wa), len(wb))
    return 0.4 + 0.5 * r if r else 0.0


class OverrideStore:
    """Asignaciones fijadas por el dueño: proyecto -> número de iniciativa (o «ninguna»)."""

    def __init__(self, db):
        self.db = db

    async def setup(self) -> None:
        await self.db.execute(
            "CREATE TABLE IF NOT EXISTS alineacion_fijada ("
            " proyecto TEXT PRIMARY KEY, iniciativa TEXT NOT NULL)"
        )

    async def all(self) -> dict[str, str]:
        rows = await self.db.fetchall("SELECT proyecto, iniciativa FROM alineacion_fijada")
        return {r[0]: r[1] for r in rows}

    async def set(self, project: str, initiative: str | None) -> None:
        await self.db.execute("DELETE FROM alineacion_fijada WHERE proyecto = ?", (project,))
        if initiative:
            await self.db.execute(
                "INSERT INTO alineacion_fijada (proyecto, iniciativa) VALUES (?, ?)",
                (project, initiative),
            )


class Alignment:
    def __init__(self, knowledge_dir: Path, cfg: StrategyConfig, embeddings=None, overrides=None):
        self.dir = knowledge_dir
        self.cfg = cfg
        self.embeddings = embeddings
        self.overrides = overrides
        self._plan: tuple[float, Plan] | None = None
        self._cache: dict[str, list[float]] = {}

    async def plan(self) -> Plan | None:
        from asistente.knowledge.sources import local_document

        name = self.cfg.get("alineacion", "documento", "")
        path = self.dir / name
        if not name or not path.exists():
            return None
        mtime = path.stat().st_mtime
        if self._plan and self._plan[0] == mtime:
            return self._plan[1]
        doc = await local_document(self.dir, name)
        plan = parse_plan(doc.texto, name)
        await self._assign_axes(plan)
        self._plan = (mtime, plan)
        return plan

    async def _embed(self, texts: list[str]) -> list[list[float]] | None:
        if self.embeddings is None:
            return None
        missing = [t for t in dict.fromkeys(texts) if t not in self._cache]
        try:
            if missing:
                vectors = await self.embeddings.aembed_documents(missing)
                self._cache.update(zip(missing, vectors, strict=True))
        except Exception as exc:  # sin embeddings, palabras en común
            log.warning("Alineación: embeddings no disponibles: %s", exc)
            return None
        return [self._cache[t] for t in texts]

    async def _similarity(self, queries: list[str], docs: list[str]) -> list[list[float]]:
        vq = await self._embed([INSTRUCTION + q for q in queries])
        vd = await self._embed(docs) if vq is not None else None
        if vq is None or vd is None:
            return [[_overlap(q, d) for d in docs] for q in queries]
        # Una palabra significativa en común en el nombre suma un poco: «Sist. Unificado
        # Planificación» ↔ «Sistema de Planificación» quedaba justo debajo del umbral.
        return [
            [_cos(a, b) + (LEXICAL if words(q.split(".")[0]) & words(d.split(".")[0]) else 0)
             for d, b in zip(docs, vd, strict=True)]
            for q, a in zip(queries, vq, strict=True)
        ]  # fmt: skip

    async def _assign_axes(self, plan: Plan) -> None:
        """Cada iniciativa, al eje de la línea de acción más parecida."""
        lines = [
            (a.id, f"{ln['nombre']}. {ln['descripcion']}") for a in plan.ejes for ln in a.lineas
        ]
        if not lines or not plan.iniciativas:
            return
        sims = await self._similarity([i.texto for i in plan.iniciativas], [t for _, t in lines])
        for ini, row in zip(plan.iniciativas, sims, strict=True):
            best = max(range(len(row)), key=row.__getitem__)
            ini.eje = lines[best][0]

    async def view(self, projects: list[dict]) -> dict:
        plan = await self.plan()
        if plan is None:
            return {
                "ok": False,
                "detalle": "No encuentro el plan estratégico configurado en config/strategy.yaml.",
            }
        if not plan.iniciativas:
            return {"ok": False, "detalle": f"No pude leer iniciativas de {plan.documento}."}
        active = [p for p in projects if p.get("activo")]
        fixed = await self.overrides.all() if self.overrides else {}
        hi = float(self.cfg.get("alineacion", "umbral", 0.62))
        lo = float(self.cfg.get("alineacion", "dudoso", 0.55))
        current = int(self.cfg.get("alineacion", "ano_vigente", 1))
        by_num = {i.num: i for i in plan.iniciativas}
        texts = [
            ". ".join(x for x in (p["nombre"], p.get("objetivo") or "", p.get("grupo") or "") if x)
            for p in active
        ]
        sims = await self._similarity(texts, [i.texto for i in plan.iniciativas]) if active else []
        links: dict[str, list[dict]] = {i.num: [] for i in plan.iniciativas}
        orphans = []
        for p, row in zip(active, sims, strict=True):
            num, score, source = None, 0.0, "cruce"
            if p["id"] in fixed:
                num = fixed[p["id"]] if fixed[p["id"]] in by_num else None
                score, source = 1.0, "fijada"
            else:
                best = max(range(len(row)), key=row.__getitem__)
                score = row[best]
                if score >= lo:
                    num = plan.iniciativas[best].num
            entry = {
                "id": p["id"],
                "nombre": p["nombre"],
                "enlace": p.get("enlace"),
                "tablero": p.get("tablero"),
                "avance": p.get("real"),
                "nivel": p.get("nivel"),
                "fase": p.get("fase"),
                "certeza": "fijada"
                if source == "fijada"
                else ("alta" if score >= hi else "posible"),
                "parecido": round(score, 3),
            }
            if num:
                links[num].append(entry)
            else:
                orphans.append(
                    {k: entry[k] for k in ("id", "nombre", "enlace", "tablero", "nivel")}
                )

        axes = []
        for a in plan.ejes:
            inis = []
            for i in plan.iniciativas:
                if i.eje != a.id:
                    continue
                linked = links[i.num]
                sure = [x for x in linked if x["certeza"] != "posible"]
                state = "cubierta" if sure else ("posible" if linked else "sin_proyecto")
                inis.append(
                    {
                        "num": i.num,
                        "nombre": i.nombre,
                        "descripcion": i.descripcion,
                        "ano": i.ano,
                        "unidad": i.unidad,
                        "prioridad": i.prioridad,
                        "recursos": i.recursos,
                        "vigente": i.ano is not None and i.ano <= current,
                        "estado": state,
                        "proyectos": linked,
                    }
                )
            linked_all = [x for i in inis for x in i["proyectos"]]
            progress = [x["avance"] for x in linked_all if x["avance"] is not None]
            axes.append(
                {
                    "id": a.id,
                    "titulo": a.titulo,
                    "objetivo": a.objetivo,
                    "iniciativas": inis,
                    "proyectos": len(linked_all),
                    "en_riesgo": sum(1 for x in linked_all if x["nivel"] == "alto"),
                    "avance_promedio": round(sum(progress) / len(progress), 1)
                    if progress
                    else None,
                }
            )
        flat = [i for a in axes for i in a["iniciativas"]]
        gaps = [
            {k: i[k] for k in ("num", "nombre", "ano", "unidad", "prioridad", "recursos")}
            for i in flat
            if i["vigente"] and i["estado"] == "sin_proyecto"
        ]
        return {
            "ok": True,
            "detalle": "",
            "documento": plan.documento,
            "ano_vigente": current,
            "ejes": axes,
            "huecos": gaps,
            "sin_iniciativa": orphans,
            "totales": {
                "iniciativas": len(flat),
                "vigentes": sum(1 for i in flat if i["vigente"]),
                "vigentes_cubiertas": sum(
                    1 for i in flat if i["vigente"] and i["estado"] == "cubierta"
                ),
                "vigentes_sin_proyecto": len(gaps),
                "proyectos": len(active),
                "proyectos_sin_iniciativa": len(orphans),
            },
            "iniciativas": [{"num": i.num, "nombre": i.nombre} for i in plan.iniciativas],
        }
