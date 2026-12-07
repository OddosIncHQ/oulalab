#!/usr/bin/env python3
"""
Exporta el reporte de liquidaciones (settlement_v2) de Mercado Pago vía API.

NO usa navegador ni login de Google: la API de reportes se autentica solo con
un Access Token de la cuenta MP (secret MP_ACCESS_TOKEN). Esto evita el bloqueo
de Google Auth que impide automatizar el portal web.

Endpoints (oficiales):
  POST https://api.mercadopago.com/v1/account/settlement_report          -> genera (202, asíncrono)
  GET  https://api.mercadopago.com/v1/account/settlement_report/list     -> lista (file_name)
  GET  https://api.mercadopago.com/v1/account/settlement_report/<file>   -> descarga CSV (;)

El CSV queda en bo_exports/ para que lo suba el mismo artifact del workflow y lo
consuma el wizard de ciclos / el módulo contable.
"""

import os
import sys
import time
import datetime
import pathlib
import requests

TOKEN = os.environ.get("MP_ACCESS_TOKEN")
DAYS = int(os.environ.get("MP_REPORT_DAYS", "45"))
POLL_SECONDS = int(os.environ.get("MP_POLL_SECONDS", "15"))
POLL_MAX = int(os.environ.get("MP_POLL_MAX", "40"))  # 40 x 15s = 10 min

OUT_DIR = pathlib.Path("bo_exports")
OUT_DIR.mkdir(parents=True, exist_ok=True)

BASE = "https://api.mercadopago.com/v1/account/settlement_report"
H_JSON = {"accept": "application/json", "content-type": "application/json",
          "Authorization": f"Bearer {TOKEN}"}
H_GET = {"accept": "application/json", "Authorization": f"Bearer {TOKEN}"}

sys.stdout.reconfigure(line_buffering=True)


def _list_reports():
    r = requests.get(f"{BASE}/list", headers=H_GET, timeout=30)
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict):
        data = data.get("results") or data.get("reports") or []
    return [d for d in data if isinstance(d, dict)]


def _names(reports):
    return {d.get("file_name") for d in reports if d.get("file_name")}


def main():
    if not TOKEN:
        print("ERROR: falta el secret MP_ACCESS_TOKEN.")
        sys.exit(1)

    end = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    begin = end - datetime.timedelta(days=DAYS)
    body = {
        "begin_date": begin.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "end_date": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }

    try:
        before = _names(_list_reports())
    except requests.RequestException as exc:
        print(f"ERROR listando reportes (token inválido o sin permiso?): {exc}")
        sys.exit(1)

    print(f"Solicitando settlement {body['begin_date']} -> {body['end_date']} ...")
    cr = requests.post(BASE, json=body, headers=H_JSON, timeout=30)
    if cr.status_code not in (200, 201, 202):
        # 203 = MP pide reenviar con otras fechas; cualquier otro = error.
        print(f"ERROR al generar reporte: HTTP {cr.status_code} -> {cr.text[:300]}")
        sys.exit(1)
    print(f"  Generación aceptada (HTTP {cr.status_code}). Esperando a que esté listo...")

    new_file = None
    for attempt in range(1, POLL_MAX + 1):
        time.sleep(POLL_SECONDS)
        try:
            fresh = _names(_list_reports()) - before
        except requests.RequestException as exc:
            print(f"  (reintento list: {exc})")
            continue
        fresh = {n for n in fresh if n}
        if fresh:
            new_file = sorted(fresh)[-1]
            print(f"  Reporte listo: {new_file}")
            break
        print(f"  esperando... ({attempt}/{POLL_MAX})")

    if not new_file:
        # Respaldo: el más reciente disponible (por si el nombre ya existía).
        reps = _list_reports()
        names = sorted(n for n in _names(reps) if n)
        new_file = names[-1] if names else None
        if new_file:
            print(f"  Sin archivo nuevo; uso el más reciente disponible: {new_file}")

    if not new_file:
        print("ERROR: no hay reporte de settlement para descargar.")
        sys.exit(1)

    dr = requests.get(f"{BASE}/{new_file}", headers={"Authorization": f"Bearer {TOKEN}"}, timeout=180)
    dr.raise_for_status()
    fname = new_file if new_file.lower().endswith(".csv") else f"{new_file}.csv"
    dest = OUT_DIR / fname
    dest.write_bytes(dr.content)
    print(f"OK -> {dest} ({len(dr.content)} bytes)")


if __name__ == "__main__":
    main()
