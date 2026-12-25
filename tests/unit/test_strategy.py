"""Procesamiento estratégico (H10) con datos simulados: alineación, radar, personas, tiempo
y agenda sugerida. Todo sin modelo."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from asistente.strategy.agenda import Slots, schedule_prompt, suggest
from asistente.strategy.alignment import Alignment, parse_plan
from asistente.strategy.config import StrategyConfig
from asistente.strategy.people import PeopleIndex, people_view
from asistente.strategy.signals import Event, Inputs, match_project
from asistente.strategy.tiempo import time_view
from asistente.strategy.trends import radar

TZ = ZoneInfo("America/Caracas")
NOW = datetime(2026, 12, 23, 9, 0, tzinfo=TZ)  # miércoles
TODAY = NOW.date()
JORNADA = ("08:00", "17:00")
CFG = StrategyConfig(
    horizonte_dias=5,
    historia_dias=28,
    max_sugerencias=6,
    personas={"dias_sin_contacto": 21, "carga_alta": 3},
    radar={"dias_sin_movimiento": 30, "min_dias_historial": 7, "retraso_alto_dias": 30,
           "retraso_medio_dias": 10, "brecha_crece_puntos": 5},
    tiempo={"dias": 7, "carga_alta": 0.7, "foco_minutos": 90},
    agenda={"dias_para_cierre": 14, "compromisos_por_reunion": 3, "recurrente_min_veces": 3},
    alineacion={"documento": "plan.md", "ano_vigente": 1, "umbral": 0.58, "dudoso": 0.5},
)  # fmt: skip
USERS = [
    {"name": "Carlos Rivas", "email": "carlos@ejemplo.org"},
    {"name": "Ana Pérez", "email": "ana@ejemplo.org"},
    {"name": "Marta Salas", "email": "marta@ejemplo.org"},
]


def project(pid, name, **kw):
    base = {
        "id": pid, "nombre": name, "enlace": f"https://monday/{pid}", "tablero": "Proyectos GITA",
        "grupo": "Innovación", "fase": "En ejecución", "riesgo": None, "prioridad": None,
        "responsable": None, "real": None, "esperado": None, "desvio": None, "inicio": None,
        "fin": None, "actualizado": NOW.isoformat(), "objetivo": None, "activo": True,
        "nivel": None, "motivos": [],
    }  # fmt: skip
    return base | kw


def ev(title, day_offset, hour, minutes=60, **kw):
    start = datetime.combine(TODAY + timedelta(days=day_offset), datetime.min.time(), TZ)
    start = start.replace(hour=hour)
    return Event(title, start, start + timedelta(minutes=minutes), **kw)


@dataclass
class Minute:
    plaud_id: str
    titulo: str
    inicio: str
    participantes: list = field(default_factory=list)
    evento: dict | None = None
    compromisos: list = field(default_factory=list)


PLAN = """
## 5.1 Eje I: Estabilización y Resiliencia Operativa
| Objetivo del Eje I Garantizar la estabilidad de la plataforma operativa. |
| Línea de Acción | Descripción General | Unidad |
| Ciberseguridad operativa | Cifrado de datos y repositorios protegidos. | GSI |
## 5.2 Eje II: Modernización y Transformación Digital
| Objetivo del Eje II Transformar la plataforma tecnológica. |
| Línea de Acción | Descripción General | Unidad |
| Modernización del core bancario | Rediseño de motores transaccionales LBTR. | GSI/GITA |
## 6. RESUMEN TEMPORAL
## AÑO 1 (2026–2027): Estabilización
## Iniciativas GSI (Año 1)
| # | Iniciativa Estratégica | Descripción y Alcance | Plazo | Prioridad | Recursos | Dependencias |
| 1 | Cibersegu-ridad Avanzada | Cifrado y detección de amenazas. | 14 meses | Crítica | 2.0 | — |
| 2 | Modernización Core Bancario / LBTR | Rediseño de motores. | 34 meses | Alta | 5.0 | #1 |
| Total Año 1 · GSI (2 iniciativas) | 7.0 |  |
## AÑO 2 (2027–2028): Datos
## Iniciativas GITA (Año 2)
| # | Iniciativa Estratégica | Descripción y Alcance | Plazo | Prioridad | Recursos | Dependencias |
| 3 (E) | Laboratorio de IA | Modelos predictivos. | 16 meses | Estratégica | 1.3 | #2 |
## 7. GESTIÓN DEL CAMBIO
| 9 | No es una iniciativa | fuera del catálogo | | | | |
"""


def test_plan_parser_reads_axes_lines_and_catalog():
    plan = parse_plan(PLAN, "plan.md")
    assert [a.id for a in plan.ejes] == ["I", "II"]
    assert plan.ejes[0].objetivo.startswith("Garantizar la estabilidad")
    assert plan.ejes[1].lineas[0]["nombre"] == "Modernización del core bancario"
    assert [(i.num, i.ano, i.unidad) for i in plan.iniciativas] == [
        ("1", 1, "GSI"),
        ("2", 1, "GSI"),
        ("3", 2, "GITA"),
    ]
    assert plan.iniciativas[0].nombre == "Ciberseguridad Avanzada"  # sin el guion del PDF


def test_alignment_finds_gaps_and_orphans(tmp_path):
    (tmp_path / "plan.md").write_text(PLAN, encoding="utf-8")
    al = Alignment(tmp_path, CFG)  # sin embeddings: palabras en común
    projects = [
        project("10", "Modernización del core bancario", real=40.0, nivel="alto"),
        project("11", "Estructura organizacional de la gerencia"),
        project("12", "Proyecto cerrado", activo=False),
    ]
    out = asyncio.run(al.view(projects))
    assert out["ok"]
    core = next(i for a in out["ejes"] for i in a["iniciativas"] if i["num"] == "2")
    assert core["estado"] == "cubierta" and core["proyectos"][0]["id"] == "10"
    assert [h["num"] for h in out["huecos"]] == ["1"]  # vigente (año 1) sin proyecto
    assert [o["id"] for o in out["sin_iniciativa"]] == ["11"]
    assert out["totales"]["proyectos"] == 2


def test_radar_flags_stale_late_and_growing_gap():
    old = (NOW - timedelta(days=40)).isoformat()
    projects = [
        project("1", "Estancado", actualizado=old, nivel="alto"),
        project(
            "2", "Lento", real=45.0, esperado=70.0, fin=(TODAY + timedelta(days=20)).isoformat()
        ),
        project(
            "3", "Al día", real=50.0, esperado=50.0, fin=(TODAY + timedelta(days=200)).isoformat()
        ),
        project("4", "Sin historial", real=10.0, inicio="2025-01-01", fin="2027-01-01"),
    ]
    fotos = [
        ((TODAY - timedelta(days=10)).isoformat(),
         {"2": {"real": 40.0, "esperado": 55.0}, "3": {"real": 40.0, "esperado": 40.0}}),
    ]  # fmt: skip
    out = {r["id"]: r for r in radar(projects, fotos, TODAY, CFG)}
    assert out["1"]["nivel"] == "alto" and out["1"]["senales"][0]["tipo"] == "estancado"
    kinds = {s["tipo"] for s in out["2"]["senales"]}
    assert kinds == {"retraso", "brecha"}  # 0,5 %/día → ~110 días; brecha 15 → 25
    assert out["2"]["retraso_dias"] > 30 and out["2"]["nivel"] == "alto"
    assert "3" not in out  # al ritmo medido llega a tiempo
    assert "4" not in out  # sin historial no se proyecta (el avance es de la fase)


def test_people_index_and_cooling_contacts():
    idx = PeopleIndex(USERS, owner_names=["Marta Salas"])
    assert idx.email_of("Carlos Rivas") == "carlos@ejemplo.org"
    assert idx.email_of("Ana") == "ana@ejemplo.org"  # única coincidencia
    assert not idx.is_person("ED2") and idx.is_person("Carla Mendoza")
    assert idx.is_owner("Marta Salas")
    inputs = Inputs(
        hoy=TODAY,
        ahora=NOW,
        proyectos=[
            project("1", "Modernización del core", nivel="alto", responsable="Carlos Rivas"),
            project("2", "Sandbox regulatorio", nivel="alto", responsable="Ana Pérez, ED2"),
            project("3", "Portal web", nivel="medio", responsable="Ana Pérez, Marta Salas"),
            project("4", "Mesa de ayuda", responsable="Carlos Rivas"),
        ],
        pasado=[ev("Revisión Sandbox regulatorio", -5, 10)],
        asignaciones=[{"nombre": "x", "personas": ["Carlos Rivas"], "vencida": True}],
    )
    view = people_view(inputs, idx, CFG)
    cooling = {c["persona"]: c for c in view["enfriandose"]}
    assert set(cooling) == {"Carlos Rivas"}  # Ana tuvo reunión sobre su proyecto hace 5 días
    assert cooling["Carlos Rivas"]["correo"] == "carlos@ejemplo.org"
    load = {r["persona"]: r for r in view["carga"]}
    assert "ED2" not in load and "Marta Salas" not in load
    assert load["Carlos Rivas"]["vencidas"] == 1 and len(load["Carlos Rivas"]["proyectos"]) == 2


def test_time_balance_by_project_and_critical_without_time():
    idx = PeopleIndex(USERS)
    inputs = Inputs(
        hoy=TODAY,
        ahora=NOW,
        proyectos=[
            project("1", "Sandbox regulatorio", nivel="alto", grupo="Innovación"),
            project("2", "Modernización del core", nivel="alto", grupo="Core"),
        ],
        pasado=[
            ev("Comité Sandbox regulatorio", -2, 9, 120),
            ev("Reunión de directorio", -1, 10, 60),
        ],
        proximo=[ev("Otra", 1, 9, 60)],
    )
    t = time_view(inputs, idx, CFG, JORNADA, TZ)
    assert t["horas_reunion"] == 3.0
    assert {g["grupo"]: g["horas"] for g in t["por_grupo"]} == {
        "Innovación": 2.0,
        "Operativo y otros": 1.0,
    }
    assert [p["nombre"] for p in t["criticos_sin_tiempo"]] == ["Modernización del core"]
    assert not t["proxima_semana"]["carga_alta"]


def test_match_project_by_title():
    p = [project("1", "Sandbox Tecnológico"), project("2", "Data Lake y Data Warehouse")]
    assert match_project(ev("Seguimiento sandbox tecnologico", 0, 9), p)["id"] == "1"
    assert match_project(ev("Data Warehouse: arquitectura", 0, 9), p)["id"] == "2"
    assert match_project(ev("Data: arquitectura", 0, 9), p) is None  # 1 de 3 palabras
    assert match_project(ev("Almuerzo", 0, 9), p) is None


def test_slots_skip_busy_time_and_respect_notice():
    busy = [ev("Ocupado", 1, 8, 120)]  # jueves 8–10
    slots = Slots(busy, NOW, 3, JORNADA, TZ)
    first = slots.take(30, after=TODAY + timedelta(days=1))
    assert first[0] == datetime(2026, 12, 24, 10, 0, tzinfo=TZ)  # tras lo ocupado
    prep = slots.take(30, before=datetime(2026, 12, 24, 15, 0, tzinfo=TZ))
    assert prep[1] == datetime(2026, 12, 24, 15, 0, tzinfo=TZ)  # justo antes de la reunión
    assert slots.take(600) is None  # no hay 10 horas libres seguidas


def test_agenda_suggestions_with_evidence_slots_and_dismissal():
    idx = PeopleIndex(USERS, owner_names=["Marta Salas"])
    fin = (TODAY + timedelta(days=5)).isoformat()
    inputs = Inputs(
        hoy=TODAY,
        ahora=NOW,
        proyectos=[
            project(
                "1",
                "Modernización del core",
                nivel="alto",
                responsable="Carlos Rivas",
                motivos=["Riesgo Alto en Monday"],
            ),
            project("2", "Portal institucional", real=40.0, fin=fin, responsable="Ana Pérez"),
        ],  # fmt: skip
        mitigacion=[
            {
                "id": "m1",
                "nombre": "Cifrado",
                "hecho": False,
                "fin": "2026-12-01",
                "dueno": "Ana Pérez",
                "enlace": None,
            },
            {
                "id": "m2",
                "nombre": "HSM",
                "hecho": False,
                "depende": "Cifrado",
                "inicio": "2027-01-10",
                "dueno": "Carlos Rivas",
                "enlace": None,
            },
        ],  # fmt: skip
        minutas=[
            Minute(
                "p1",
                "Comité",
                "2026-12-10T10:00:00-04:00",
                evento={"asistentes": ["ana@ejemplo.org"]},
            )
        ],  # fmt: skip
        seguimiento={
            "compromisos": [
                {
                    "clase": "sin_tarea",
                    "plaud_id": "p1",
                    "reunion": "Comité",
                    "reunion_fecha": "2026-12-10",
                    "que": f"Acuerdo {i}",
                }
                for i in range(4)
            ]
        },  # fmt: skip
    )
    people = people_view(inputs, idx, CFG)
    tiempo = time_view(inputs, idx, CFG, JORNADA, TZ)
    out = suggest(inputs, index=idx, people=people, radar=[], tiempo=tiempo, cfg=CFG,
                  jornada=JORNADA, tz=TZ)  # fmt: skip
    kinds = [s["tipo"] for s in out]
    # El proyecto en riesgo sin reuniones también pide un bloque de foco.
    assert set(kinds) == {"seguimiento", "cierre", "coordinacion", "compromisos", "foco"}
    follow = next(s for s in out if s["tipo"] == "seguimiento")
    assert follow["asistentes"] == [{"nombre": "Carlos Rivas", "correo": "carlos@ejemplo.org"}]
    assert follow["evidencia"][0]["enlace"] == "https://monday/1"
    for s in out:
        start = datetime.fromisoformat(s["hueco"]["inicio"])
        assert start.date() >= TODAY + timedelta(days=1)  # al menos un día de aviso
        assert 8 <= start.hour < 17
    agreements = next(s for s in out if s["tipo"] == "compromisos")
    assert agreements["orden_del_dia"][:4] == [f"Acuerdo {i}" for i in range(4)]
    prompt = schedule_prompt(follow, TZ)
    assert "carlos@ejemplo.org" in prompt and "create_event" in prompt and "asistente" in prompt
    again = suggest(inputs, index=idx, people=people, radar=[], tiempo=tiempo, cfg=CFG,
                    jornada=JORNADA, tz=TZ, dismissed={follow["id"]})  # fmt: skip
    assert follow["id"] not in {s["id"] for s in again}


def test_recurring_meeting_without_records_is_flagged_for_hygiene():
    inputs = Inputs(
        hoy=TODAY,
        ahora=NOW,
        pasado=[ev("Punto de control semanal", -d, 15, 60) for d in (21, 14, 7)],
        proximo=[ev("Punto de control semanal", 7, 15, 60)],
    )
    out = suggest(inputs, index=None, people={}, radar=[], tiempo={}, cfg=CFG,
                  jornada=JORNADA, tz=TZ)  # fmt: skip
    assert [s["tipo"] for s in out] == ["higiene"]
    assert out[0]["hueco"] is None  # no se agenda: se sugiere revisarla


def test_weekly_review_compares_with_last_week_and_exports_to_word():
    from asistente.documents.docx_render import render_docx
    from asistente.documents.style import Style
    from asistente.strategy.weekly import as_document, weekly_review
    from tests.conftest import ROOT

    friday = datetime(2026, 12, 25, 16, 0, tzinfo=TZ)
    inputs = Inputs(
        hoy=friday.date(),
        ahora=friday,
        proyectos=[
            project("1", "Portal", real=60.0, esperado=60.0),
            project("2", "Core", real=40.0, esperado=75.0, nivel="alto"),
            project("3", "Cerrado", real=100.0, activo=False),
        ],
        fotos=[
            (
                "2026-12-18",
                {
                    "1": {"real": 50.0, "esperado": 55.0, "nivel": None},
                    "2": {"real": 40.0, "esperado": 65.0, "nivel": "medio"},
                },
            ),
            ("2026-12-23", {"1": {"real": 58.0, "esperado": 58.0, "nivel": None}}),
        ],  # fmt: skip
        pasado=[ev("Comité", -1, 9, 90), ev("Semana pasada", -7, 9, 60)],
        minutas=[
            Minute(
                "p1",
                "Comité",
                "2026-12-24T09:00:00-04:00",
                compromisos=[{"texto": "a"}, {"texto": "b"}],
            )
        ],  # fmt: skip
        seguimiento={
            "compromisos": [
                {"clase": "sin_tarea", "reunion_fecha": "2026-12-24"},
                {"clase": "sin_tarea", "reunion_fecha": "2026-12-10"},
            ]
        },  # fmt: skip
        asignaciones=[{"nombre": "x", "vencida": True}, {"nombre": "y", "vencida": False}],
    )
    view = {
        "radar": [{"nombre": "Core", "nivel": "alto", "enlace": None,
                   "senales": [{"texto": "Sin cambios en 40 días"}]}],
        "alineacion": {"huecos": [{"num": "7", "nombre": "Laboratorio de IA", "ano": 1}]},
        "agenda": [{"id": "a", "titulo": "Seguimiento con Carlos", "motivo": "riesgo"}],
    }  # fmt: skip
    r = weekly_review(inputs, view)
    assert r["base"] == "2026-12-18"  # la última foto antes del lunes 21
    assert [x["nombre"] for x in r["proyectos"]["avanzaron"]] == ["Portal"]
    late = r["proyectos"]["se_atrasaron"]
    assert late[0]["nombre"] == "Core" and "atención a en riesgo" in late[0]["motivo"]
    assert r["reuniones"] == {
        "eventos": 1, "horas": 1.5, "grabadas": 1, "compromisos_nuevos": 2, "sin_tarea": 1,
    }  # fmt: skip
    assert r["asignaciones"] == {"pendientes": 2, "vencidas": 1}
    assert [p["texto"] for p in r["prioridades"]] == [
        "Destrabar «Core»",
        "Decidir quién lleva la iniciativa #7 «Laboratorio de IA» del plan",
        "Seguimiento con Carlos",
    ]
    doc = as_document(r)
    assert doc.formato == "docx" and doc.nombre_archivo == "revision-semanal-2026-12-25"
    data = render_docx(doc, Style.load(ROOT / "config"), {}, friday.date(), "Marta Salas")
    assert data[:2] == b"PK"  # un .docx válido (zip)
