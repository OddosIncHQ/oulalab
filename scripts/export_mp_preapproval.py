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
"""
import os
import sys
import csv
import datetime
import pathlib

import requests

TOKEN = os.environ.get("MP_ACCESS_TOKEN")
LIMIT = int(os.environ.get("MP_PREAPPROVAL_LIMIT", "100"))

OUT_DIR = pathlib.Path("bo_exports")
OUT_DIR.mkdir(parents=True, exist_ok=True)

BASE = "https://api.mercadopago.com/preapproval/search"
HEADERS = {"accept": "application/json", "Authorization": f"Bearer {TOKEN}"}
COLS = ["id", "status", "external_reference", "payer_email", "reason",
        "transaction_amount", "date_created", "last_modified"]

sys.stdout.reconfigure(line_buffering=True)


def main():
    if not TOKEN:
        print("ERROR: falta el secret MP_ACCESS_TOKEN")
        sys.exit(1)

    rows = []
    offset = 0
    while True:
        try:
            resp = requests.get(
                BASE, headers=HEADERS,
                params={"limit": LIMIT, "offset": offset}, timeout=60,
            )
        except requests.RequestException as exc:
            print(f"ERROR de red consultando preapproval/search: {exc}")
            sys.exit(1)
        if resp.status_code != 200:
            print(f"ERROR preapproval/search HTTP {resp.status_code}: {resp.text[:300]}")
            sys.exit(1)

        data = resp.json() or {}
        results = data.get("results") or []
        for d in results:
            auto = d.get("auto_recurring") or {}
            rows.append({
                "id": d.get("id") or "",
                "status": (d.get("status") or "").lower(),
                "external_reference": d.get("external_reference") or "",
                "payer_email": (d.get("payer_email") or "").lower(),
                "reason": d.get("reason") or "",
                "transaction_amount": auto.get("transaction_amount") or "",
                "date_created": d.get("date_created") or "",
                "last_modified": d.get("last_modified") or "",
            })

        paging = data.get("paging") or {}
        total = int(paging.get("total") or 0)
        offset += LIMIT
        if not results or offset >= total:
            break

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
    print(f"   Estados: {by_status}")


if __name__ == "__main__":
    main()
