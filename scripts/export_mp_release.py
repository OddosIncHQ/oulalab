#!/usr/bin/env python3
"""
Exporta el Reporte de Liberaciones (release_report) de Mercado Pago vía API.

Es la "cartola" de la cuenta: todos los movimientos que afectan el saldo disponible
(cobros liberados, devoluciones, comisiones, transferencias y retiros como "payout",
créditos, bloqueos), con el saldo inicial del período. A diferencia del settlement
(Reporte de Liquidaciones), sí trae las transferencias y retiros, así que con él se
puede reconstruir el saldo de la cuenta en Odoo.

Endpoints (oficiales, mismos que usa export_mp_settlement.py para el settlement):
  GET/POST/PUT https://api.mercadopago.com/v1/account/release_report/config  -> configuración
  POST https://api.mercadopago.com/v1/account/release_report                 -> genera (202, asíncrono)
  GET  https://api.mercadopago.com/v1/account/release_report/list            -> lista (file_name)
  GET  https://api.mercadopago.com/v1/account/release_report/<file>          -> descarga CSV

La configuración debe incluir los retiros (include_withdrawal); si no existe se crea,
y si existe sin esa opción se activa (el resto de la configuración no se toca).

El CSV queda en bo_exports/ y el workflow lo copia al ZIP de Contabilidad. Al final se
imprime un resumen (tipos de movimiento, totales y saldos) para revisar la corrida
desde el log, sin datos de clientes.
"""

import csv
import datetime
import io
import os
import pathlib
import sys
import time
from collections import Counter, defaultdict

import requests

TOKEN = os.environ.get("MP_ACCESS_TOKEN")
DAYS = int(os.environ.get("MP_RELEASE_DAYS", "45"))
POLL_SECONDS = int(os.environ.get("MP_POLL_SECONDS", "15"))
POLL_MAX = int(os.environ.get("MP_POLL_MAX", "40"))  # 40 x 15s = 10 min

OUT_DIR = pathlib.Path("bo_exports")
OUT_DIR.mkdir(parents=True, exist_ok=True)

BASE = "https://api.mercadopago.com/v1/account/release_report"
H_JSON = {"accept": "application/json", "content-type": "application/json",
          "Authorization": f"Bearer {TOKEN}"}
H_GET = {"accept": "application/json", "Authorization": f"Bearer {TOKEN}"}

# Columnas pedidas al crear la configuración (glosario del Reporte de Liberaciones).
COLUMNS = [
    "DATE", "SOURCE_ID", "EXTERNAL_REFERENCE", "RECORD_TYPE", "DESCRIPTION",
    "NET_CREDIT_AMOUNT", "NET_DEBIT_AMOUNT", "GROSS_AMOUNT", "MP_FEE_AMOUNT",
    "FINANCING_FEE_AMOUNT", "SHIPPING_FEE_AMOUNT", "TAXES_AMOUNT", "COUPON_AMOUNT",
    "INSTALLMENTS", "PAYMENT_METHOD", "TAX_DETAIL", "TRANSACTION_APPROVAL_DATE",
    "CURRENCY", "ORDER_ID", "PAYOUT_BANK_ACCOUNT_NUMBER", "SALE_DETAIL", "METADATA",
]
COLUMNS_MIN = [
    "DATE", "SOURCE_ID", "EXTERNAL_REFERENCE", "RECORD_TYPE", "DESCRIPTION",
    "NET_CREDIT_AMOUNT", "NET_DEBIT_AMOUNT", "GROSS_AMOUNT", "MP_FEE_AMOUNT", "METADATA",
]

sys.stdout.reconfigure(line_buffering=True)


def _config_body(columns):
    return {
        "file_name_prefix": "release-report",
        "include_withdrawal": True,
        "display_timezone": "GMT-03",
        "separator": ";",
        # frequency no programa nada por sí sola: solo aplica si se activa /schedule.
        "frequency": {"hour": 0, "type": "monthly", "value": 1},
        "columns": [{"key": c} for c in columns],
    }


def _cfg_para_log(cfg):
    """Configuración para el log, sin correos ni datos SFTP."""
    out = {}
    for k, v in (cfg or {}).items():
        if k == "notification_email_list":
            out[k] = f"<{len(v or [])} correo(s)>"
        elif k == "sftp_info":
            out[k] = "<omitido>"
        elif k == "columns":
            out[k] = ",".join(c.get("key", "?") for c in (v or []) if isinstance(c, dict))
        else:
            out[k] = v
    return out


# Columnas que necesita el importador de cartola (oulalab_buk_sii_import).
REQUIRED = [
    "DATE", "SOURCE_ID", "EXTERNAL_REFERENCE", "RECORD_TYPE", "DESCRIPTION",
    "NET_CREDIT_AMOUNT", "NET_DEBIT_AMOUNT", "GROSS_AMOUNT", "MP_FEE_AMOUNT", "METADATA",
]
EDITABLE = (
    "file_name_prefix", "display_timezone", "separator", "columns", "frequency",
    "notification_email_list", "report_translation", "include_withdrawal",
    "include_withdrawal_at_end", "execute_after_withdrawal", "check_available_balance",
    "compensate_detail", "refund_detailed", "coupon_detailed", "unite_reserve",
)


def ensure_config():
    """Deja una configuración que incluya los retiros y las columnas que usa el importador.

    Solo escribe si hace falta: crea la configuración cuando no existe, y si existe
    activa include_withdrawal (cuando viene en false) y agrega las columnas que falten.
    Todo cambio queda impreso en el log.
    """
    r = requests.get(f"{BASE}/config", headers=H_GET, timeout=30)
    cfg = r.json() if r.status_code == 200 and r.content else None
    if isinstance(cfg, dict) and cfg:
        print(f"  Configuración vigente: {_cfg_para_log(cfg)}")
        cambios = {}
        if cfg.get("include_withdrawal") is False:
            cambios["include_withdrawal"] = True
        actuales = [c.get("key") for c in (cfg.get("columns") or []) if isinstance(c, dict)]
        faltan = [c for c in REQUIRED if c not in actuales]
        if faltan:
            cambios["columns"] = [{"key": c} for c in actuales + faltan]
        if not cambios:
            print("  Configuración OK (no se modifica).")
            return cfg
        body = {k: v for k, v in cfg.items() if k in EDITABLE}
        body.update(cambios)
        print(f"  Se actualiza la configuración: include_withdrawal="
              f"{body.get('include_withdrawal')} | columnas agregadas: {faltan or '-'}")
        pr = requests.put(f"{BASE}/config", json=body, headers=H_JSON, timeout=30)
        if pr.status_code not in (200, 201):
            print(f"  AVISO: no se pudo actualizar la configuración: HTTP {pr.status_code} -> {pr.text[:300]}")
            return cfg
        return pr.json() if pr.content else body
    print(f"  Sin configuración (HTTP {r.status_code}): se crea una con retiros incluidos.")
    for cols in (COLUMNS, COLUMNS_MIN):
        pr = requests.post(f"{BASE}/config", json=_config_body(cols), headers=H_JSON, timeout=30)
        if pr.status_code in (200, 201):
            cfg = pr.json() if pr.content else _config_body(cols)
            print(f"  Configuración creada: {_cfg_para_log(cfg)}")
            return cfg
        print(f"  Configuración rechazada con {len(cols)} columnas: HTTP {pr.status_code} -> {pr.text[:300]}")
    print("ERROR: no se pudo crear la configuración del Reporte de Liberaciones.")
    sys.exit(1)


def _list_reports():
    # La documentación muestra GET y POST para /list; el settlement funciona con GET.
    r = requests.get(f"{BASE}/list", headers=H_GET, timeout=30)
    if r.status_code in (404, 405):
        r = requests.post(f"{BASE}/list", headers=H_JSON, timeout=30)
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict):
        data = data.get("results") or data.get("reports") or []
    return [d for d in data if isinstance(d, dict)]


def _names(reports):
    return {d.get("file_name") for d in reports if d.get("file_name")}


def _num(value):
    try:
        return float(str(value or "0").replace(",", "."))
    except ValueError:
        return 0.0


def resumen(raw):
    """Resumen del reporte para el log: columnas, tipos, totales y saldos (sin datos de clientes)."""
    text = raw.decode("utf-8-sig", errors="replace")
    first = text.splitlines()[0] if text else ""
    sep = ";" if first.count(";") >= first.count(",") else ","
    rows = list(csv.DictReader(io.StringIO(text), delimiter=sep))
    print(f"[MP] Columnas ({sep!r}): {first}")
    print(f"[MP] Filas: {len(rows)}")
    if not rows:
        return
    kinds = Counter((r.get("RECORD_TYPE", ""), r.get("DESCRIPTION", "")) for r in rows)
    sums = defaultdict(lambda: [0.0, 0.0])
    for r in rows:
        k = (r.get("RECORD_TYPE", ""), r.get("DESCRIPTION", ""))
        sums[k][0] += _num(r.get("NET_CREDIT_AMOUNT"))
        sums[k][1] += _num(r.get("NET_DEBIT_AMOUNT"))
    print("[MP] RECORD_TYPE / DESCRIPTION -> filas | crédito neto | débito neto")
    for k, n in sorted(kinds.items()):
        print(f"[MP]   {k[0]:<28} {k[1]:<34} {n:>4} | {sums[k][0]:>14,.0f} | {sums[k][1]:>14,.0f}")
    def neto(r):
        return _num(r.get("NET_CREDIT_AMOUNT")) - _num(r.get("NET_DEBIT_AMOUNT"))
    ini = sum(neto(r) for r in rows if r.get("RECORD_TYPE") == "initial_available_balance")
    movs = sum(neto(r) for r in rows if r.get("RECORD_TYPE") in ("release", "block", "unblock", "fullblock"))
    tot = [neto(r) for r in rows if r.get("RECORD_TYPE") == "total"]
    print(f"[MP] Saldo inicial {ini:,.0f} + movimientos {movs:,.0f} = {ini + movs:,.0f}"
          f" | fila total: {', '.join(f'{t:,.0f}' for t in tot) or '-'}")
    fechas = sorted(r.get("DATE", "") for r in rows if r.get("DATE"))
    if fechas:
        print(f"[MP] Fechas: {fechas[0]} -> {fechas[-1]}")
    muestra = ("DATE", "SOURCE_ID", "RECORD_TYPE", "DESCRIPTION", "NET_CREDIT_AMOUNT",
               "NET_DEBIT_AMOUNT", "GROSS_AMOUNT", "MP_FEE_AMOUNT", "BALANCE_AMOUNT")
    vistos = Counter()
    for r in rows:
        k = (r.get("RECORD_TYPE", ""), r.get("DESCRIPTION", ""))
        if vistos[k] < 2:
            vistos[k] += 1
            print("[MP]   ej. " + " | ".join(f"{c}={r.get(c, '')}" for c in muestra if c in r))


def main():
    if not TOKEN:
        print("ERROR: falta el secret MP_ACCESS_TOKEN.")
        sys.exit(1)

    try:
        ensure_config()
        before = _names(_list_reports())
    except requests.RequestException as exc:
        print(f"ERROR consultando la API de reportes (token inválido o sin permiso?): {exc}")
        sys.exit(1)

    end = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    begin = end - datetime.timedelta(days=DAYS)
    body = {
        "begin_date": begin.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "end_date": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    print(f"Solicitando Reporte de Liberaciones {body['begin_date']} -> {body['end_date']} ...")
    cr = requests.post(BASE, json=body, headers=H_JSON, timeout=30)
    if cr.status_code not in (200, 201, 202):
        # 203 = MP pide reenviar con las mismas fechas; cualquier otro = error.
        print(f"ERROR al generar reporte: HTTP {cr.status_code} -> {cr.text[:300]}")
        sys.exit(1)
    print(f"  Generación aceptada (HTTP {cr.status_code}). Esperando a que esté listo...")

    new_file = None
    for attempt in range(1, POLL_MAX + 1):
        time.sleep(POLL_SECONDS)
        try:
            fresh = {n for n in _names(_list_reports()) - before if n}
        except requests.RequestException as exc:
            print(f"  (reintento list: {exc})")
            continue
        if fresh:
            new_file = sorted(fresh)[-1]
            print(f"  Reporte listo: {new_file}")
            break
        print(f"  esperando... ({attempt}/{POLL_MAX})")

    if not new_file:
        print("ERROR: el Reporte de Liberaciones no quedó listo a tiempo.")
        sys.exit(1)

    dr = None
    for intento in range(1, 7):
        dr = requests.get(f"{BASE}/{new_file}", headers={"Authorization": f"Bearer {TOKEN}"}, timeout=180)
        if dr.status_code != 404:
            break
        print(f"  archivo aún no disponible para descarga ({intento}/6)...")
        time.sleep(POLL_SECONDS)
    dr.raise_for_status()
    fname = new_file if new_file.lower().endswith(".csv") else f"{new_file}.csv"
    if not fname.lower().startswith("release"):
        fname = f"release-report-{fname}"
    dest = OUT_DIR / fname
    dest.write_bytes(dr.content)
    print(f"OK -> {dest} ({len(dr.content)} bytes)")
    resumen(dr.content)


if __name__ == "__main__":
    main()
