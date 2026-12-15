#!/usr/bin/env python3
"""Exporta el estado real de las suscripciones (preapproval) de Mercado Pago a CSV.

El estado de una suscripcion en MP (authorized / pending / paused / cancelled) es
la FUENTE DE VERDAD de si esta vigente o dada de baja. BO genera subciclos
mensuales para calzar cada cobro en el webhook, por lo que un ciclo "cancelled"
en BO no implica la baja de la suscripcion. El import de Odoo cruza este CSV para
cancelar un contrato vigente solo cuando MP confirma la baja.

Auth: solo Access Token de MP (secret MP_ACCESS_TOKEN). No usa navegador.
Endpoint: GET https://api.mercadopago.com/preapproval/search  (paginado)
Salida:   bo_exports/mp_preapproval-<fecha>.csv  (lo sube el mismo artifact del workflow)

Paginacion: con limit/offset solos, MP no garantiza el mismo orden entre paginas,
asi que una preapproval puede venir en dos paginas y otra no venir en ninguna (el
15-dic-2026 salieron 486 filas con 485 IDs distintos). Por eso:
  1. se pide un orden fijo (sort=date_created:asc, documentado por MP); si MP lo
     rechazara con HTTP 400, se sigue sin orden explicito;
  2. se deduplica por ID (manda la ultima version leida);
  3. si los IDs distintos no llegan al paging.total que informa MP, se vuelve a
     recorrer (hasta MP_PREAPPROVAL_PASADAS veces) y se avisa si aun faltan.
El CSV sale ordenado por fecha de creacion e ID, para que dos corridas se puedan
comparar linea a linea.
"""
import os
import sys
import csv
import datetime
import pathlib

import requests

TOKEN = os.environ.get("MP_ACCESS_TOKEN")
LIMIT = int(os.environ.get("MP_PREAPPROVAL_LIMIT", "100"))
SORT = os.environ.get("MP_PREAPPROVAL_SORT", "date_created:asc").strip()
MAX_PASADAS = max(1, int(os.environ.get("MP_PREAPPROVAL_PASADAS", "3")))

OUT_DIR = pathlib.Path("bo_exports")
OUT_DIR.mkdir(parents=True, exist_ok=True)

BASE = "https://api.mercadopago.com/preapproval/search"
HEADERS = {"accept": "application/json", "Authorization": f"Bearer {TOKEN}"}
COLS = ["id", "status", "external_reference", "payer_email", "reason",
        "transaction_amount", "date_created", "last_modified"]

sys.stdout.reconfigure(line_buffering=True)


def to_row(d):
    auto = d.get("auto_recurring") or {}
    return {
        "id": d.get("id") or "",
        "status": (d.get("status") or "").lower(),
        "external_reference": d.get("external_reference") or "",
        "payer_email": (d.get("payer_email") or "").lower(),
        "reason": d.get("reason") or "",
        "transaction_amount": auto.get("transaction_amount") or "",
        "date_created": d.get("date_created") or "",
        "last_modified": d.get("last_modified") or "",
    }


def recorrer(sort):
    """Una pasada completa por todas las paginas.

    Devuelve (filas en orden de llegada, total informado por MP, sort usado).
    """
    filas, offset, total = [], 0, 0
    while True:
        params = {"limit": LIMIT, "offset": offset}
        if sort:
            params["sort"] = sort
        try:
            resp = requests.get(BASE, headers=HEADERS, params=params, timeout=60)
        except requests.RequestException as exc:
            print(f"ERROR de red consultando preapproval/search: {exc}")
            sys.exit(1)
        if resp.status_code == 400 and sort:
            print(f"Aviso: MP rechazo sort={sort} (HTTP 400); sigo sin orden explicito.")
            return recorrer(None)
        if resp.status_code != 200:
            print(f"ERROR preapproval/search HTTP {resp.status_code}: {resp.text[:300]}")
            sys.exit(1)

        data = resp.json() or {}
        results = data.get("results") or []
        filas.extend(to_row(d) for d in results)

        paging = data.get("paging") or {}
        total = int(paging.get("total") or 0)
        offset += LIMIT
        if not results or offset >= total:
            break
    return filas, total, sort


def main():
    if not TOKEN:
        print("ERROR: falta el secret MP_ACCESS_TOKEN")
        sys.exit(1)

    por_id = {}
    total = 0
    sort = SORT or None
    repetidas = 0
    for pasada in range(1, MAX_PASADAS + 1):
        filas, total, sort = recorrer(sort)
        vistos = set()
        for r in filas:
            if not r["id"]:
                continue
            if r["id"] in vistos:
                repetidas += 1
            vistos.add(r["id"])
            por_id[r["id"]] = r  # la ultima version leida manda
        if len(por_id) >= total:
            break
        print(f"Aviso: pasada {pasada}: {len(por_id)} preapprovals distintas de {total} "
              f"informadas por MP; vuelvo a recorrer.")

    rows = sorted(por_id.values(), key=lambda r: (r["date_created"], r["id"]))

    out = OUT_DIR / f"mp_preapproval-{datetime.date.today().isoformat()}.csv"
    with open(out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLS)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)

    by_status = {}
    for r in rows:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    print(f"OK: {len(rows)} preapprovals -> {out}")
    if repetidas:
        print(f"   {repetidas} fila(s) repetidas entre paginas (se dejaron una vez)")
    if total and len(rows) < total:
        print(f"AVISO: MP informa {total} preapprovals y se obtuvieron {len(rows)} distintas "
              f"tras {MAX_PASADAS} pasadas.")
    print(f"   Estados: {by_status}")


if __name__ == "__main__":
    main()
