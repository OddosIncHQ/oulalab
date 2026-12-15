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

Configuración del reporte en la cuenta MP: si no existe, MP genera el reporte con sus
columnas por defecto (y deja creada esa configuración). Si existe y le faltan columnas
que usa el importador de cartola (EXTERNAL_REFERENCE para reconocer préstamos y clientes,
RECORD_TYPE, METADATA...), se agregan; si trae include_withdrawal en false, se activa.
El resto de la configuración no se toca y todo cambio queda impreso en el log.

El CSV queda en bo_exports/ y el workflow lo copia al ZIP de Contabilidad. Al final se
imprime un resumen (tipos de movimiento, totales y saldos) para revisar la corrida
desde el log, sin datos de clientes.
"""

import csv
import datetime
import io
import os
import pathlib
import re
import sys
import time
from collections import Counter, defaultdict

import requests

TOKEN = os.environ.get("MP_ACCESS_TOKEN")
DAYS = int(os.environ.get("MP_RELEASE_DAYS", "45"))
POLL_SECONDS = int(os.environ.get("MP_POLL_SECONDS", "15"))
# El Reporte de Liberaciones a veces tarda más que el settlement (15-dic-2026: no estuvo
# listo en 10 min): se espera hasta 15 min y, si no llega, se usa el último disponible.
POLL_MAX = int(os.environ.get("MP_RELEASE_POLL_MAX", "60"))  # 60 x 15s = 15 min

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


def _config_bodies(columns):
    """Cuerpos para crear la configuración, del más completo al mínimo.

    La referencia de la API documenta include_withdrawal_at_end (no include_withdrawal,
    que solo aparece en la guía); se prueban ambas variantes y, al final, el mínimo.
    """
    base = {
        "file_name_prefix": "release-report-oulalab",
        "display_timezone": "GMT-03",
        "separator": ";",
        "notification_email_list": [],
        # frequency no programa nada por sí sola: solo aplica si se activa /schedule.
        "frequency": {"hour": 0, "type": "monthly", "value": 1},
        "columns": [{"key": c} for c in columns],
    }
    docs = dict(base, include_withdrawal_at_end=True, execute_after_withdrawal=False,
                check_available_balance=False, compensate_detail=False)
    yield "referencia API", docs
    yield "guía (include_withdrawal)", dict(docs, include_withdrawal=True)
    yield "mínimo", {k: base[k] for k in ("file_name_prefix", "frequency", "columns")}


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


def get_config():
    """Configuración vigente, o None si la cuenta no tiene (404)."""
    r = requests.get(f"{BASE}/config", headers=H_GET, timeout=30)
    if r.status_code == 404:
        print("  La cuenta no tiene configuración del Reporte de Liberaciones (se usan los valores de MP).")
        return None
    r.raise_for_status()
    cfg = r.json() if r.content else {}
    print(f"  Configuración vigente: {_cfg_para_log(cfg)}")
    return cfg


def update_config(cfg):
    """Si a la configuración existente le faltan columnas o los retiros, la completa."""
    cambios = {}
    if cfg.get("include_withdrawal") is False:
        cambios["include_withdrawal"] = True
    actuales = [c.get("key") for c in (cfg.get("columns") or []) if isinstance(c, dict)]
    faltan = [c for c in REQUIRED if c not in actuales]
    if faltan:
        cambios["columns"] = [{"key": c} for c in actuales + faltan]
    if not cambios:
        print("  Configuración OK (no se modifica).")
        return
    body = {k: v for k, v in cfg.items() if k in EDITABLE}
    body.update(cambios)
    print(f"  Se actualiza la configuración: {sorted(cambios)} | columnas agregadas: {faltan or '-'}")
    pr = requests.put(f"{BASE}/config", json=body, headers=H_JSON, timeout=30)
    if pr.status_code not in (200, 201):
        print(f"  AVISO: no se pudo actualizar la configuración: HTTP {pr.status_code} -> {pr.text[:300]}")


def create_config():
    for cols in (COLUMNS, COLUMNS_MIN):
        for nombre, body in _config_bodies(cols):
            pr = requests.post(f"{BASE}/config", json=body, headers=H_JSON, timeout=30)
            if pr.status_code in (200, 201):
                cfg = pr.json() if pr.content else body
                print(f"  Configuración creada ({nombre}, {len(cols)} columnas): {_cfg_para_log(cfg)}")
                return cfg
            print(f"  Configuración rechazada ({nombre}, {len(cols)} columnas): HTTP {pr.status_code} -> {pr.text[:200]}")
    return None


def generate(body):
    cr = requests.post(BASE, json=body, headers=H_JSON, timeout=30)
    if cr.status_code in (200, 201, 202):
        print(f"  Generación aceptada (HTTP {cr.status_code}). Esperando a que esté listo...")
        return True
    # 203 = MP pide reenviar con las mismas fechas; cualquier otro = error.
    print(f"  Generación rechazada: HTTP {cr.status_code} -> {cr.text[:300]}")
    return False


def _list_reports():
    # La documentación muestra GET y POST para /list; el settlement funciona con GET.
    r = requests.get(f"{BASE}/list", headers=H_GET, timeout=30)
    if r.status_code in (404, 405):
        r = requests.post(f"{BASE}/list", headers=H_JSON, timeout=30)
    if r.status_code == 404:
        return []
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict):
        data = data.get("results") or data.get("reports") or []
    return [d for d in data if isinstance(d, dict)]


def _names(reports):
    return {d.get("file_name") for d in reports if d.get("file_name")}


def _orden_reporte(name):
    """Clave para ordenar reportes por la fecha y hora que trae el nombre (…-AAAA-MM-DD-HHMMSS)."""
    m = re.search(r"(\d{4}-\d{2}-\d{2})-(\d{6})", name or "")
    return (m.group(1), m.group(2), name) if m else ("", "", name or "")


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


def main():
    if not TOKEN:
        print("ERROR: falta el secret MP_ACCESS_TOKEN.")
        sys.exit(1)

    try:
        cfg = get_config()
        if cfg:
            update_config(cfg)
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
    ok = generate(body)
    if not ok and cfg is None:
        print("  Se crea la configuración del reporte y se reintenta.")
        if create_config():
            ok = generate(body)
    if not ok:
        print("ERROR: Mercado Pago no generó el Reporte de Liberaciones.")
        sys.exit(1)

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
        # Respaldo: el reporte más reciente que ya existe. El importador de cartola solo
        # carga lo que falta, así que uno de unas horas antes no duplica nada.
        try:
            names = sorted((n for n in _names(_list_reports()) if n), key=_orden_reporte)
        except requests.RequestException as exc:
            print(f"ERROR listando reportes: {exc}")
            sys.exit(1)
        print(f"  Últimos reportes en la cuenta: {', '.join(names[-5:]) or '(ninguno)'}")
        if not names:
            print("ERROR: el Reporte de Liberaciones no quedó listo y no hay uno anterior para usar.")
            sys.exit(1)
        new_file = names[-1]
        print(f"AVISO: Mercado Pago no entregó el reporte nuevo en {POLL_MAX * POLL_SECONDS // 60} min; "
              f"se usa el más reciente disponible: {new_file}")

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
