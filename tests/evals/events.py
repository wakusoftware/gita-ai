"""Lectura de los eventos del chat, igual con el agente único y con el supervisor (7.5)."""


def tool_names(events) -> list[str]:
    """Herramientas usadas en orden. Una delegación de un especialista (`consultar_*`) se
    reemplaza por lo que consultó, para que la misma evaluación sirva en ambos modos."""
    subs = {d["id"]: d["sub"] for k, d in events if k == "tool_end" and d.get("sub")}
    names: list[str] = []
    for k, d in events:
        if k == "tool_start":
            names += [c["name"] for c in subs[d["id"]]] if d["id"] in subs else [d["name"]]
    return names
