"""Normalización de las respuestas de la API de atributos de BO (colores, ocasiones…).

Funciones puras, sin Playwright ni red, para poder probarlas con Python solo.
"""
import csv


def flatten_payload(payload):
    """Encuentra la lista de ítems en la respuesta de la API, sea ``[...]`` o ``{data:[...]}`` /
    ``{items:[...]}`` / ``{data:{items:[...]}}``, y devuelve cada ítem como un dict de campos
    escalares (id, nombre, hex, orden, activo, fecha…). Ignora campos anidados."""
    items = None
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        for key in ("data", "items", "results", "records", "rows", "colors", "occasions", "list"):
            v = payload.get(key)
            if isinstance(v, list):
                items = v
                break
        if items is None:  # anidado: {data: {items: [...]}}
            for v in payload.values():
                if isinstance(v, dict):
                    for vv in v.values():
                        if isinstance(vv, list):
                            items = vv
                            break
                if items is not None:
                    break
    if not items:
        return []
    rows = []
    for it in items:
        if isinstance(it, dict):
            rows.append({k: v for k, v in it.items() if not isinstance(v, (dict, list))})
    return rows


def write_rows_csv(dest, rows):
    cols = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    with open(dest, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols)
        writer.writeheader()
        for r in rows:
            writer.writerow(r)
    return cols
