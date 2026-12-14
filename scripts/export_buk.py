#!/usr/bin/env python3
"""
Exporta de BUK la Centralización Contable del mes de remuneración cerrado, vía la
API de BUK (sin navegador), y la deja como Excel en el MISMO formato que importa
buk.import.wizard (módulo oulalab_buk_sii_import).

POR QUÉ API (y no navegador):
  BUK expone la contabilidad centralizada en /api/v1/chile/accounting/... con un
  token (header `auth_token`, permiso Contabilidad: Lectura). Es estable: no depende
  de pantallas, selectores ni del login web.

QUÉ PRODUCE:
  contabilidad/buk_centralizacion_<AAAA>-<MM>.xlsx  con los encabezados que exige
  el importador:
    RUT | APELLIDOS | NOMBRES | CUENTA CONTABLE | VALOR DEBE | VALOR HABER |
    DESCRIPCIÓN CONCEPTO | CENTRO COSTOS
  El mes va en el nombre: la Carga Diaria Contable lo usa para fechar el asiento
  (último día del mes) y para no importar dos veces el mismo mes.

CREDENCIALES / CONFIG (env):
  BUK_API_TOKEN   (secret) token de la API de BUK con permiso Contabilidad: Lectura.
                  Si no está, el paso se omite sin error.
  BUK_URL         default https://blacksheep.buk.cl
  BUK_API_BASE    default /api/v1/chile
  BUK_MONTHS      meses CERRADOS hacia atrás (default 1 = solo el mes anterior)
  BUK_ENDPOINTS   orden de endpoints a probar
                  (default accounting/export,accounting/export_detail,accounting)
  BUK_COMPANY_ID  opcional: ID o RUT de la empresa en BUK, si la cuenta tiene varias.

PRIVACIDAD:
  Los logs de GitHub Actions NUNCA muestran RUT, nombres ni montos: solo conteos y
  nombres de campos.

NOTA DE VALIDACIÓN (importante):
  BUK no publica los campos del JSON de contabilidad. El script reconoce los nombres
  más probables (español/inglés, planos o anidados) y, si no logra armar las columnas
  que exige el importador, falla mostrando SOLO los nombres de campos recibidos, para
  ajustar el mapeo. Igual que export_sii_rcv.py, necesita una corrida de validación.
"""

import datetime
import os
import pathlib
import re
import sys
import unicodedata
from collections import defaultdict

import requests
from openpyxl import Workbook

# --------------------------------------------------------------------------- #
# Configuración
# --------------------------------------------------------------------------- #
TOKEN = os.environ.get("BUK_API_TOKEN", "").strip()
BUK_URL = os.environ.get("BUK_URL", "https://blacksheep.buk.cl").strip().rstrip("/")
API_BASE = "/" + os.environ.get("BUK_API_BASE", "/api/v1/chile").strip().strip("/")
MONTHS_BACK = max(1, int(os.environ.get("BUK_MONTHS", "1") or 1))
ENDPOINTS = [
    e.strip().strip("/")
    for e in os.environ.get(
        "BUK_ENDPOINTS", "accounting/export,accounting/export_detail,accounting"
    ).split(",")
    if e.strip()
]
COMPANY_ID = os.environ.get("BUK_COMPANY_ID", "").strip()

PAGE_SIZE = 100  # máximo que acepta la API de BUK
MAX_PAGES = 200  # tope de seguridad
TIMEOUT = 60
OUT_DIR = pathlib.Path("contabilidad")

HEADERS_OUT = [
    "RUT", "APELLIDOS", "NOMBRES", "CUENTA CONTABLE",
    "VALOR DEBE", "VALOR HABER", "DESCRIPCIÓN CONCEPTO", "CENTRO COSTOS",
]
# Columnas que deben salir de los datos (APELLIDOS/NOMBRES/CENTRO COSTOS pueden ir vacías:
# el importador busca al trabajador por RUT).
REQUIRED = ["RUT", "CUENTA CONTABLE", "VALOR DEBE", "VALOR HABER", "DESCRIPCIÓN CONCEPTO"]

# Columna del importador -> claves normalizadas posibles, en orden de preferencia.
ALIASES = {
    "RUT": [
        "rut", "rut_colaborador", "rut_trabajador", "rut_empleado", "employee_rut",
        "employee_document_number", "document_number", "numero_documento",
    ],
    "APELLIDOS": [
        "apellidos", "apellido", "last_name", "last_names", "surname", "surnames",
        "employee_last_name", "employee_surname",
    ],
    "NOMBRES": [
        "nombres", "first_name", "first_names", "names", "employee_first_name",
        "nombre_colaborador", "employee_name", "employee_full_name",
        "nombre_completo", "full_name",
    ],
    "CUENTA CONTABLE": [
        "cuenta_contable", "numero_cuenta", "numero_cuenta_contable", "account_number",
        "account_code", "codigo_cuenta", "ledger_account_number", "ledger_account_code",
        "cuenta_contable_numero", "cuenta", "account",
    ],
    "VALOR DEBE": ["valor_debe", "debe", "monto_debe", "debit", "debit_amount", "debito", "cargo"],
    "VALOR HABER": ["valor_haber", "haber", "monto_haber", "credit", "credit_amount", "credito", "abono"],
    "DESCRIPCIÓN CONCEPTO": [
        "descripcion_concepto", "concepto", "descripcion", "glosa", "description",
        "concept", "item_name", "nombre_item", "nombre_concepto", "detalle",
        "account_name", "ledger_account_name",
    ],
    "CENTRO COSTOS": [
        "centro_costos", "centro_costo", "centro_de_costo", "centro_de_costos",
        "cost_center", "cost_center_code", "codigo_centro_costo", "centro_costo_codigo",
    ],
}
# Montos en una sola columna + tipo (D/H), por si la API no separa Debe/Haber.
AMOUNT_KEYS = ["monto", "amount", "valor", "value", "total"]
TYPE_KEYS = ["tipo", "type", "naturaleza", "tipo_movimiento", "movement_type", "debit_credit", "dc"]
DEBIT_TYPES = {"d", "debe", "debit", "debito", "cargo"}
CREDIT_TYPES = {"h", "c", "haber", "credit", "credito", "abono"}
COMPANY_KEYS = [
    "empresa_rut", "company_rut", "rut_empresa",
    "empresa_id", "company_id", "empresa", "company",
]
# Clave con la que BUK agrupa algunas respuestas ({"<clave>": [filas]}); se inyecta en
# cada fila como 'buk_group_key'. Puede ser el RUT de la empresa o el del trabajador.
GROUP_KEY = "buk_group_key"
RUT_LIKE = re.compile(r"^\d{1,3}(\.?\d{3}){2}-?[\dkK]$")

MESES = {
    1: "Enero", 2: "Febrero", 3: "Marzo", 4: "Abril", 5: "Mayo", 6: "Junio",
    7: "Julio", 8: "Agosto", 9: "Septiembre", 10: "Octubre", 11: "Noviembre",
    12: "Diciembre",
}

sys.stdout.reconfigure(line_buffering=True)


class BukAuthError(Exception):
    """Token inválido, sin permiso o API deshabilitada en BUK."""


def log(msg):
    print(f"[BUK] {msg}")


# --------------------------------------------------------------------------- #
# Utilidades
# --------------------------------------------------------------------------- #
def norm(key):
    """'DESCRIPCIÓN Concepto' -> 'descripcion_concepto'; 'employee.rut' -> 'employee_rut'."""
    k = unicodedata.normalize("NFKD", str(key)).encode("ascii", "ignore").decode()
    return re.sub(r"[^0-9a-zA-Z]+", "_", k).strip("_").lower()


def closed_periods(months_back):
    """[(año, mes)] de los últimos N meses CERRADOS (sin el mes en curso)."""
    today = datetime.date.today()
    y, m = today.year, today.month
    out = []
    for _ in range(months_back):
        m -= 1
        if m == 0:
            m, y = 12, y - 1
        out.append((y, m))
    return out


def to_amount(value):
    """Convierte montos de la API (número o texto CL '1.234.567' / '1.234,5') a float."""
    if value is None or value == "":
        return 0.0
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().replace("$", "").replace(" ", "")
    if not s:
        return 0.0
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+", s):  # 1.234.567 = miles chilenos
        s = s.replace(".", "")
    elif "," in s:
        s = s.replace(",", ".")
    return float(s)


def rut_core(value):
    """'12.345.678-9' / '12345678-9' -> '123456789' para comparar RUTs."""
    return re.sub(r"[^0-9K]", "", str(value or "").upper())


def as_text(value):
    """Texto limpio; 210101.0 -> '210101' (las cuentas contables no llevan decimales)."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def flatten(row, prefix=""):
    """Dict (posiblemente anidado) -> lista de dicts planos con claves normalizadas.

    - Un dict anidado (p.ej. employee) se fusiona con prefijo: employee_rut.
    - Una lista de dicts (p.ej. las líneas de la liquidación) se expande en una fila
      por elemento, heredando los campos del padre (el hijo manda si se repiten).
    """
    base, groups = {}, []
    for k, v in row.items():
        key = norm(f"{prefix}{k}")
        if isinstance(v, dict):
            sub = flatten(v, prefix=f"{key}_")
            if len(sub) == 1:
                base.update(sub[0])
            else:
                groups.append(sub)
        elif isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            rows = []
            for item in v:
                rows.extend(flatten(item))
            groups.append(rows)
        elif isinstance(v, list):
            base[key] = ", ".join(str(x) for x in v)
        else:
            base[key] = v
    if not groups:
        return [base]
    out = []
    for group in groups:
        for child in group:
            merged = dict(base)
            merged.update(child)
            out.append(merged)
    return out


def pick(row, keys):
    for k in keys:
        if k in row and row[k] not in (None, ""):
            return row[k]
    return None


def mask_digits(text):
    """Para logs: reemplaza todo dígito por '#'. Si BUK usara RUTs o IDs como
    nombres de campo/clave, nunca quedan expuestos en GitHub Actions."""
    return re.sub(r"\d", "#", str(text))


def key_shape(obj, depth=0):
    """Estructura (solo nombres de campos y tipos, NUNCA valores) para diagnosticar."""
    if depth > 3:
        return "..."
    if isinstance(obj, dict):
        return {mask_digits(k): key_shape(v, depth + 1) for k, v in list(obj.items())[:40]}
    if isinstance(obj, list):
        return [key_shape(obj[0], depth + 1)] if obj else []
    return type(obj).__name__


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #
def session():
    s = requests.Session()
    s.headers.update({"auth_token": TOKEN, "Accept": "application/json"})
    return s


def check_api(sess):
    """Valida URL base + token con un endpoint liviano (plan de cuentas BUK)."""
    url = f"{BUK_URL}{API_BASE}/ledger_account"
    resp = sess.get(url, params={"page_size": 25}, timeout=TIMEOUT)
    if resp.status_code in (401, 403):
        raise BukAuthError(
            f"HTTP {resp.status_code} en ledger_account: token inválido, sin permiso "
            "Contabilidad: Lectura, o 'Habilitar uso de la API' apagado en BUK."
        )
    if resp.status_code == 404:
        raise RuntimeError(
            f"HTTP 404 en {API_BASE}/ledger_account: la ruta base de la API no existe "
            "(revisa BUK_URL / BUK_API_BASE)."
        )
    resp.raise_for_status()
    log(f"API OK ({BUK_URL}{API_BASE}): token válido con permiso de contabilidad.")


def extract(payload):
    """Normaliza las distintas formas de respuesta de BUK -> (filas, paginación)."""
    if isinstance(payload, list):
        return payload, {}
    if not isinstance(payload, dict):
        return [], {}
    pagination = payload.get("pagination") or payload.get("meta") or {}
    data = payload.get("data", payload)
    if isinstance(data, list):
        return data, pagination
    if isinstance(data, dict):
        items = {k: v for k, v in data.items() if k not in ("pagination", "meta")}
        values = list(items.values())
        if values and all(isinstance(v, list) for v in values):
            # Formato agrupado: {"78.107.873-5": [filas...], ...}
            rows = []
            for group, lst in items.items():
                for item in lst:
                    if isinstance(item, dict):
                        rows.append({**item, GROUP_KEY: group})
            return rows, pagination
        if (len(values) > 1 and all(isinstance(v, dict) for v in values)
                and all(RUT_LIKE.match(str(k)) or str(k).isdigit() for k in items)):
            # Formato indexado por RUT/ID: {"12.345.678-9": {...}, ...}
            return [{**v, GROUP_KEY: k} for k, v in items.items()], pagination
        return [data], pagination
    return [], pagination


def fetch(sess, endpoint, year, month):
    """Descarga todas las páginas de un endpoint para un mes. None si no hay datos."""
    url = f"{BUK_URL}{API_BASE}/{endpoint}"
    rows, page, first_prev = [], 1, None
    while page <= MAX_PAGES:
        params = {"month": month, "year": year, "page": page, "page_size": PAGE_SIZE}
        if COMPANY_ID:
            params["company_id"] = COMPANY_ID
        resp = sess.get(url, params=params, timeout=TIMEOUT)
        if resp.status_code in (401, 403):
            raise BukAuthError(f"HTTP {resp.status_code} en {endpoint}")
        if resp.status_code == 404:
            log(f"  {endpoint}: 404 (sin centralización para el mes)")
            return None
        if resp.status_code >= 400:
            log(f"  {endpoint}: HTTP {resp.status_code} -> {resp.text[:200]!r}")
            return None
        if "json" not in resp.headers.get("Content-Type", "").lower():
            log(f"  {endpoint}: respuesta no JSON ({resp.headers.get('Content-Type')})")
            return None
        payload = resp.json()
        batch, pagination = extract(payload)
        if page == 1:
            log(f"  {endpoint}: estructura de la respuesta = {key_shape(payload)}")
        if not batch:
            break
        if first_prev is not None and batch[0] == first_prev:
            break  # la API ignora 'page': evitar repetir la misma página
        first_prev = batch[0]
        rows.extend(batch)
        total_pages = pagination.get("total_pages") if isinstance(pagination, dict) else None
        if total_pages:
            if page >= int(total_pages):
                break
        elif isinstance(pagination, dict) and pagination.get("next"):
            pass
        elif len(batch) < PAGE_SIZE or not isinstance(payload, list):
            break
        page += 1
    return rows


# --------------------------------------------------------------------------- #
# Armado del Excel
# --------------------------------------------------------------------------- #
def build_table(raw_rows):
    """Filas crudas de la API -> (tabla para el Excel, diagnóstico). Tabla None si no calza."""
    flat = []
    for r in raw_rows:
        if isinstance(r, dict):
            flat.extend(flatten(r))
    diag = {"lineas_api": len(flat)}
    if not flat:
        return None, {**diag, "motivo": "la respuesta no trae filas"}

    keys = sorted({k for row in flat[:200] for k in row})
    mapped = {col: next((a for a in ALIASES[col] if a in keys), None) for col in HEADERS_OUT}
    rut_keys = list(ALIASES["RUT"])
    group_vals = [str(r.get(GROUP_KEY, "")) for r in flat[:200] if r.get(GROUP_KEY)]
    group_is_rut = bool(group_vals) and all(RUT_LIKE.match(v) for v in group_vals)
    if not mapped["RUT"] and group_is_rut:
        # Respuesta agrupada por RUT del trabajador ({"12.345.678-9": [líneas]}).
        mapped["RUT"] = GROUP_KEY
        rut_keys.append(GROUP_KEY)
    has_amount_type = pick({k: 1 for k in keys}, AMOUNT_KEYS) and pick({k: 1 for k in keys}, TYPE_KEYS)
    if not mapped["VALOR DEBE"] and not mapped["VALOR HABER"] and has_amount_type:
        mapped["VALOR DEBE"] = mapped["VALOR HABER"] = "(monto+tipo)"
    missing = [c for c in REQUIRED if not mapped[c]]
    if missing:
        return None, {
            **diag,
            "motivo": f"no encuentro columnas {missing}",
            "campos_recibidos": [mask_digits(k) for k in keys],
        }

    # Más de una empresa mezclada => no exportar (contabilizaría otra empresa en OulaLab).
    company_key = next((k for k in COMPANY_KEYS if k in keys), None)
    if not company_key and GROUP_KEY in keys and mapped["RUT"] != GROUP_KEY:
        # ¿La agrupación es por trabajador (mismo RUT que el campo) o por empresa?
        grouped_by_worker = all(
            rut_core(r.get(GROUP_KEY)) == rut_core(pick(r, ALIASES["RUT"]))
            for r in flat[:200] if r.get(GROUP_KEY)
        )
        if not grouped_by_worker:
            company_key = GROUP_KEY
    if company_key and not COMPANY_ID:
        empresas = {as_text(row.get(company_key)) for row in flat if row.get(company_key) not in (None, "")}
        if len(empresas) > 1:
            return None, {
                **diag,
                "motivo": f"la respuesta trae {len(empresas)} valores distintos en el campo de "
                          f"empresa '{company_key}'; define BUK_COMPANY_ID para no mezclar empresas",
            }

    table, sin_rut = [], 0
    balance = defaultdict(lambda: [0.0, 0.0])
    for row in flat:
        rut = as_text(pick(row, rut_keys))
        if mapped["VALOR DEBE"] == "(monto+tipo)":
            amount = to_amount(pick(row, AMOUNT_KEYS))
            kind = as_text(pick(row, TYPE_KEYS)).lower()
            debe = amount if kind in DEBIT_TYPES else 0.0
            haber = amount if kind in CREDIT_TYPES else 0.0
        else:
            debe = to_amount(pick(row, ALIASES["VALOR DEBE"]))
            haber = to_amount(pick(row, ALIASES["VALOR HABER"]))
        if debe == 0.0 and haber == 0.0:
            continue
        if not rut:
            sin_rut += 1
            continue
        balance[rut][0] += debe
        balance[rut][1] += haber
        table.append([
            rut,
            as_text(pick(row, ALIASES["APELLIDOS"])),
            as_text(pick(row, ALIASES["NOMBRES"])),
            as_text(pick(row, ALIASES["CUENTA CONTABLE"])),
            debe,
            haber,
            as_text(pick(row, ALIASES["DESCRIPCIÓN CONCEPTO"])),
            as_text(pick(row, ALIASES["CENTRO COSTOS"])),
        ])

    descuadrados = sum(1 for d, h in balance.values() if round(d - h, 2) != 0.0)
    diag.update({
        "lineas_excel": len(table),
        "trabajadores": len(balance),
        "lineas_sin_rut": sin_rut,
        "trabajadores_descuadrados": descuadrados,
        "mapeo": {c: mapped[c] for c in HEADERS_OUT if mapped[c]},
    })
    if not table:
        return None, {**diag, "motivo": "ninguna línea con RUT y monto"}
    if descuadrados:
        # El importador exige Debe = Haber por trabajador: un archivo así fallaría en Odoo.
        return None, {**diag, "motivo": f"{descuadrados} trabajador(es) no cuadran Debe/Haber"}
    return table, diag


def write_xlsx(table, year, month):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"buk_centralizacion_{year}-{month:02d}.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Centralizacion"
    ws.append(HEADERS_OUT)
    for row in table:
        ws.append(row)
    wb.save(path)
    return path


def export_month(sess, year, month):
    log(f"Periodo {MESES[month]} {year}:")
    last_diag = None
    for endpoint in ENDPOINTS:
        rows = fetch(sess, endpoint, year, month)
        if rows is None:
            continue
        table, diag = build_table(rows)
        log(f"  {endpoint}: {diag}")
        if table:
            path = write_xlsx(table, year, month)
            log(
                f"  OK -> {path} ({diag['trabajadores']} trabajador(es), "
                f"{diag['lineas_excel']} líneas, Debe = Haber en todos)"
            )
            return True
        last_diag = diag
    if last_diag is None:
        log(f"  {MESES[month]} {year}: BUK aún no tiene centralización (remuneración no procesada). Se omite.")
        return None
    raise RuntimeError(
        f"no se pudo armar la centralización de {MESES[month]} {year} "
        f"con ningún endpoint ({last_diag.get('motivo')})"
    )


def main():
    if not TOKEN:
        log("BUK_API_TOKEN no configurado: se omite la exportación de BUK.")
        log("(Actívalo en BUK > Configuración > Integraciones > 'Habilitar uso de la API'.)")
        return 0
    sess = session()
    try:
        check_api(sess)
    except BukAuthError as exc:
        log(f"ERROR de autenticación: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        log(f"ERROR verificando la API: {type(exc).__name__}: {exc}")
        return 1

    rc = 0
    for year, month in closed_periods(MONTHS_BACK):
        try:
            export_month(sess, year, month)
        except BukAuthError as exc:
            log(f"ERROR de autenticación: {exc}")
            return 1
        except Exception as exc:  # noqa: BLE001
            log(f"ERROR {year}-{month:02d}: {type(exc).__name__}: {exc}")
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
