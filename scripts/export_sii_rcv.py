#!/usr/bin/env python3
"""
Exporta el detalle del Registro de Compra y Venta (RCV) del SII vía Playwright.

POR QUÉ PLAYWRIGHT (y no HTTP directo):
  El SII NO tiene API oficial de RCV. Los endpoints facade que consume el portal
  (getDetalleCompra / getDetalleVenta / getDetalleCompraExport) hoy exigen un token
  reCAPTCHA v3; el token "fijo" que a veces se reutiliza puede dejar de ser aceptado
  en cualquier momento (error RCV_DETALLE_RECAPTCHA). Un navegador real pasa el
  reCAPTCHA de forma natural, por eso automatizamos el portal tal como se baja a mano.

QUÉ PRODUCE:
  Por cada periodo (mes en curso + N anteriores) deja en bo_exports/:
    RCV_COMPRA_<rutempresa>_<AAAAMM>.csv
    RCV_VENTA_<rutempresa>_<AAAAMM>.csv
  en el MISMO formato que ya importa el wizard sii.rcv.import.wizard del módulo
  oulalab_buk_sii_import (CSV separado por ';', columnas Tipo Doc / Folio / RUT ...).
  Si el portal entrega el detalle como .csv.gz (descarga diferida), se descomprime
  y se guarda como .csv para que el wizard lo lea sin cambios.

CREDENCIALES (secrets de GitHub, NUNCA en el repo):
  SII_RUT          RUT de login a sii.cl (con DV, ej: 76207028-6)
  SII_CLAVE        Clave Tributaria de ese RUT
  SII_RUT_EMPRESA  RUT de la empresa cuyo RCV se consulta (default: 78107873-5 OulaLab)
                   -- si el login ya es la empresa, puede ir igual al de login.
  SII_MONTHS       Cuántos meses hacia atrás además del actual (default 2 => 3 periodos)

NOTA DE VALIDACIÓN (importante):
  El portal consdcvinternetui es una SPA Angular; los selectores aquí están basados
  en la estructura conocida del portal y en las capturas del flujo manual. Igual que
  export_bo_csvs.py cuando se escribió, ESTE SCRIPT NECESITA UNA CORRIDA DE VALIDACIÓN
  para afinar selectores / tiempos. Ante fallo deja capturas en bo_debug/ para ajustar.
"""

import datetime
import gzip
import os
import pathlib
import re
import sys

from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

# --------------------------------------------------------------------------- #
# Configuración
# --------------------------------------------------------------------------- #
SII_RUT = os.environ.get("SII_RUT", "").strip()
SII_CLAVE = os.environ.get("SII_CLAVE", "").strip()
SII_RUT_EMPRESA = os.environ.get("SII_RUT_EMPRESA", "78107873-5").strip()
MONTHS_BACK = int(os.environ.get("SII_MONTHS", "2"))

LOGIN_URL = (
    "https://zeusr.sii.cl/AUT2000/InicioAutenticacion/IngresoRutClave.html"
    "?https://misiir.sii.cl/cgi_misii/siihome.cgi"
)
RCV_URL = "https://www4.sii.cl/consdcvinternetui/"

MESES = {
    1: "Enero", 2: "Febrero", 3: "Marzo", 4: "Abril", 5: "Mayo", 6: "Junio",
    7: "Julio", 8: "Agosto", 9: "Septiembre", 10: "Octubre", 11: "Noviembre",
    12: "Diciembre",
}

OUT_DIR = pathlib.Path("bo_exports")
DBG_DIR = pathlib.Path("bo_debug")
OUT_DIR.mkdir(parents=True, exist_ok=True)
DBG_DIR.mkdir(parents=True, exist_ok=True)

sys.stdout.reconfigure(line_buffering=True)


def log(msg):
    print(f"[SII] {msg}")


def rut_digits(rut):
    """'78.107.873-5' -> '78107873-5' (sin puntos, DV en mayúscula)."""
    clean = re.sub(r"[^0-9kK]", "", rut).upper()
    return f"{clean[:-1]}-{clean[-1]}" if len(clean) >= 2 else clean


def periods(months_back):
    """Lista de (año, nº mes, 'AAAAMM') desde el mes actual hacia atrás."""
    today = datetime.date.today()
    y, m = today.year, today.month
    out = []
    for _ in range(months_back + 1):
        out.append((y, m, f"{y}{m:02d}"))
        m -= 1
        if m == 0:
            m, y = 12, y - 1
    return out


def shot(page, name):
    """Captura de pantalla para depurar un fallo."""
    try:
        path = DBG_DIR / f"sii_{name}.png"
        page.screenshot(path=str(path), full_page=True)
        log(f"  captura -> {path}")
    except Exception as exc:  # noqa: BLE001
        log(f"  (no se pudo capturar {name}: {exc})")


# --------------------------------------------------------------------------- #
# Login
# --------------------------------------------------------------------------- #
def sii_login(page):
    log("Abriendo login del SII...")
    page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)

    # El formulario clásico de Clave Tributaria usa #rutcntr / #clave / #bt_ingresar.
    rut_box = page.locator("#rutcntr")
    rut_box.wait_for(state="visible", timeout=30000)
    rut_box.fill(rut_digits(SII_RUT))
    page.locator("#clave").fill(SII_CLAVE)
    page.locator("#bt_ingresar").click()

    # Esperar a salir de la página de autenticación.
    try:
        page.wait_for_url(lambda u: "InicioAutenticacion" not in u, timeout=45000)
    except PWTimeout:
        # Puede quedar en la misma URL pero con sesión iniciada; validamos abajo.
        pass

    body = page.content().lower()
    if "clave" in body and ("no es correcta" in body or "incorrecta" in body):
        shot(page, "login_fallido")
        raise RuntimeError("Login SII rechazado: revisa SII_RUT / SII_CLAVE.")
    log("Login OK (sesión iniciada).")


# --------------------------------------------------------------------------- #
# Selección de periodo + consulta
# --------------------------------------------------------------------------- #
def select_with_option(page, label):
    """Selecciona, entre todos los <select>, el que contenga esa opción visible."""
    selects = page.locator("select")
    for i in range(selects.count()):
        sel = selects.nth(i)
        opts = sel.locator("option")
        for j in range(opts.count()):
            if opts.nth(j).inner_text().strip() == label:
                sel.select_option(label=label)
                return True
    return False


def consultar_periodo(page, anio, mes_num):
    page.goto(RCV_URL, wait_until="domcontentloaded", timeout=60000)
    # Dar tiempo a que la SPA cargue la barra de consulta.
    page.wait_for_selector("select", timeout=30000)

    # RUT de la empresa (si el login puede actuar por varias). Si no está, sigue con default.
    if not select_with_option(page, rut_digits(SII_RUT_EMPRESA)):
        log(f"  (RUT empresa {rut_digits(SII_RUT_EMPRESA)} no está en el selector; uso el que trae)")

    if not select_with_option(page, MESES[mes_num]):
        raise RuntimeError(f"No encontré el mes '{MESES[mes_num]}' en el selector de periodo.")
    if not select_with_option(page, str(anio)):
        raise RuntimeError(f"No encontré el año '{anio}' en el selector de periodo.")

    page.get_by_role("button", name=re.compile("Consultar", re.I)).first.click()
    # Esperar a que aparezca el botón de descarga (señal de que cargó el registro).
    page.get_by_role("button", name=re.compile("Descargar Detalles", re.I)).first.wait_for(
        state="visible", timeout=45000
    )


# --------------------------------------------------------------------------- #
# Descarga del detalle (directa o diferida)
# --------------------------------------------------------------------------- #
def ir_a_tab(page, nombre):
    """Cambia a la pestaña COMPRA o VENTA."""
    page.get_by_role("link", name=re.compile(rf"^{nombre}$", re.I)).first.click()
    page.get_by_role("button", name=re.compile("Descargar Detalles", re.I)).first.wait_for(
        state="visible", timeout=30000
    )


def save_download(download, dest_base):
    """Guarda la descarga; si viene .gz la descomprime a .csv."""
    suggested = download.suggested_filename or ""
    tmp = DBG_DIR / f"_raw_{suggested or dest_base.name}"
    download.save_as(str(tmp))
    data = tmp.read_bytes()
    if suggested.lower().endswith(".gz") or data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    dest = dest_base.with_suffix(".csv")
    dest.write_bytes(data)
    try:
        tmp.unlink()
    except OSError:
        pass
    log(f"  OK -> {dest} ({len(data)} bytes)")
    return dest


def descargar_detalle(page, seccion, dest_base):
    """
    Intenta la descarga del detalle de la pestaña actual.
    1) Descarga directa: el botón dispara un download inmediato.
    2) Descarga diferida: aparece modal 'Confirmar' -> se encola -> se baja desde
       la pestaña 'Descargas Diferidas' cuando el estado es TERMINADA.
    """
    boton = page.get_by_role("button", name=re.compile("Descargar Detalles", re.I)).first

    # (1) Intento de descarga directa.
    try:
        with page.expect_download(timeout=9000) as dl_info:
            boton.click()
        return save_download(dl_info.value, dest_base)
    except PWTimeout:
        pass  # No hubo descarga directa: probablemente es diferida.

    # (2) ¿Apareció un modal de confirmación? Confirmar para encolar el trabajo.
    confirmar = page.get_by_role("button", name=re.compile(r"^Confirmar$", re.I))
    if confirmar.count() and confirmar.first.is_visible():
        confirmar.first.click()
        log("  Descarga encolada (diferida). Esperando a que esté TERMINADA...")

    # Cerrar cualquier modal informativo ('Atención' / 'Cerrar').
    cerrar = page.get_by_role("button", name=re.compile(r"^Cerrar$", re.I))
    if cerrar.count() and cerrar.first.is_visible():
        cerrar.first.click()

    return descargar_desde_diferidas(page, seccion, dest_base)


def descargar_desde_diferidas(page, seccion, dest_base, intentos=20, espera_ms=15000):
    """Va a 'Descargas Diferidas', refresca hasta TERMINADA y baja el .csv.gz."""
    page.get_by_role("link", name=re.compile("Descargas Diferidas", re.I)).first.click()
    page.wait_for_timeout(1500)

    for intento in range(1, intentos + 1):
        # Buscar una fila TERMINADA con enlace Descargar dentro del bloque de la sección.
        filas = page.locator("tr", has_text=re.compile("TERMINADA", re.I))
        for k in range(filas.count()):
            fila = filas.nth(k)
            enlace = fila.get_by_role("link", name=re.compile("Descargar", re.I))
            if enlace.count():
                try:
                    with page.expect_download(timeout=20000) as dl_info:
                        enlace.first.click()
                    return save_download(dl_info.value, dest_base)
                except PWTimeout:
                    continue
        # Refrescar y reintentar.
        refrescar = page.get_by_role("button", name=re.compile("Refrescar", re.I))
        if refrescar.count():
            refrescar.first.click()
        log(f"  esperando descarga diferida ({intento}/{intentos})...")
        page.wait_for_timeout(espera_ms)

    raise RuntimeError(f"La descarga diferida de {seccion} no quedó TERMINADA a tiempo.")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main():
    faltan = [k for k, v in (("SII_RUT", SII_RUT), ("SII_CLAVE", SII_CLAVE)) if not v]
    if faltan:
        log(f"ERROR: faltan secrets: {', '.join(faltan)}.")
        sys.exit(1)

    rut_emp = rut_digits(SII_RUT_EMPRESA).replace("-", "")
    errores = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(accept_downloads=True)
        page = ctx.new_page()
        page.set_default_timeout(30000)

        try:
            sii_login(page)
        except Exception as exc:  # noqa: BLE001
            shot(page, "login")
            log(f"ERROR en login: {exc}")
            browser.close()
            sys.exit(1)

        for anio, mes_num, periodo in periods(MONTHS_BACK):
            log(f"=== Periodo {MESES[mes_num]} {anio} ({periodo}) ===")
            try:
                consultar_periodo(page, anio, mes_num)
            except Exception as exc:  # noqa: BLE001
                shot(page, f"consulta_{periodo}")
                log(f"  ERROR consultando periodo {periodo}: {exc}")
                errores.append(f"{periodo}: consulta")
                continue

            for seccion, tab in (("COMPRA", "COMPRA"), ("VENTA", "VENTA")):
                dest = OUT_DIR / f"RCV_{seccion}_{rut_emp}_{periodo}"
                try:
                    ir_a_tab(page, tab)
                    descargar_detalle(page, seccion, dest)
                except Exception as exc:  # noqa: BLE001
                    shot(page, f"{seccion}_{periodo}")
                    log(f"  ERROR descargando {seccion} {periodo}: {exc}")
                    errores.append(f"{periodo}: {seccion}")
                    # Volver al RCV para el siguiente intento.
                    try:
                        consultar_periodo(page, anio, mes_num)
                    except Exception:  # noqa: BLE001
                        pass

        browser.close()

    if errores:
        log(f"Terminado con {len(errores)} fallo(s): {', '.join(errores)}")
        # No abortamos el workflow: lo ya descargado se sube igual por el artifact.
        sys.exit(0 if len(errores) < 99 else 1)
    log("Todos los periodos descargados correctamente.")


if __name__ == "__main__":
    main()
