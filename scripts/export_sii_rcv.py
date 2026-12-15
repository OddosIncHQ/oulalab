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
  Las boletas (39 y 41) el SII solo las entrega por descarga diferida; ese archivo
  sale como RCV_VENTA_BOLETAS_<rutempresa>_<AAAAMM>.csv (también empieza por
  RCV_VENTA, así que el wizard contable lo reconoce como venta).

DESCARGAS DIFERIDAS (pestaña "Descargas Diferidas"):
  Cada solicitud es una foto del día en que se pidió. Se baja, en este orden: un
  archivo TERMINADO pedido después del cierre del mes (trae el mes completo); el
  de la solicitud hecha en esta corrida, cuando termina; o el terminado más
  reciente, avisando que puede estar incompleto. El botón "Descargar" de cada fila
  puede ser enlace o botón: se busca por texto dentro de la fila. Cada corrida deja
  en el log las filas que vio (DIAG) y el texto de los avisos del SII.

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
import unicodedata
from zoneinfo import ZoneInfo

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
def _dump_selects(page):
    """Vuelca al log cada <select> y sus opciones (value + texto) para depurar."""
    selects = page.locator("select")
    n = selects.count()
    log(f"  DIAG: {n} <select> detectados:")
    for i in range(n):
        opts = selects.nth(i).locator("option")
        muestra = []
        for j in range(min(opts.count(), 25)):
            val = (opts.nth(j).get_attribute("value") or "").strip()
            txt = (opts.nth(j).inner_text() or "").strip()
            muestra.append(f"[{val}]{txt}")
        log(f"    select#{i} ({opts.count()} opts): {muestra}")


def _digits(s):
    return re.sub(r"[^0-9kK]", "", str(s or "")).upper()


def select_match(page, texts=None, numeric=None, rut=None):
    """
    Selecciona, entre TODOS los <select>, la opción que calce por:
    - texto exacto / mayúsc-minúsc / 'contiene'   (texts)
    - value numérico (numeric, p.ej. mes '12' o año '2026')
    - igualdad por dígitos de RUT                 (rut)
    """
    selects = page.locator("select")
    for i in range(selects.count()):
        sel = selects.nth(i)
        opts = sel.locator("option")
        for j in range(opts.count()):
            txt = (opts.nth(j).inner_text() or "").strip()
            val = (opts.nth(j).get_attribute("value") or "").strip()
            if rut and _digits(txt) == _digits(rut):
                sel.select_option(index=j); return True
            if numeric and val in (str(numeric), str(int(numeric))):
                sel.select_option(index=j); return True
            if texts:
                for c in texts:
                    if txt.lower() == c.lower() or (len(c) > 2 and c.lower() in txt.lower()):
                        sel.select_option(index=j); return True
    return False


def consultar_periodo(page, anio, mes_num):
    page.goto(RCV_URL, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_selector("select", timeout=30000)
    # CLAVE: la SPA (AngularJS) llena las <option> por AJAX DESPUÉS de crear el <select>.
    # Esperar hasta que alguna opción contenga un mes o un año (no solo a que exista el select).
    try:
        page.wait_for_function(
            """() => {
                const sels=[...document.querySelectorAll('select')];
                const re=/enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre|20\\d\\d/i;
                return sels.some(s => [...s.options].some(o => re.test((o.textContent||'')+' '+(o.value||''))));
            }""",
            timeout=30000,
        )
    except PWTimeout:
        log("  (aviso: las opciones de periodo no se poblaron en 30s; intento igual)")
    page.wait_for_timeout(1000)

    mes_nombre = MESES[mes_num]
    # RUT empresa: por dígitos (el option puede venir con puntos o como razón social).
    if not select_match(page, rut=rut_digits(SII_RUT_EMPRESA)):
        log(f"  (RUT empresa {rut_digits(SII_RUT_EMPRESA)} no está en el selector; uso el que trae)")

    if not select_match(page, texts=[mes_nombre], numeric=mes_num):
        _dump_selects(page)
        raise RuntimeError(f"No encontré el mes '{mes_nombre}' (ni value '{mes_num}') en el selector.")
    if not select_match(page, texts=[str(anio)], numeric=anio):
        _dump_selects(page)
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
    # Filas y cabecera en el log: así se puede revisar el formato sin bajar el artifact.
    try:
        texto = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = data.decode("latin-1")
    lineas = [ln for ln in texto.splitlines() if ln.strip()]
    cabecera = lineas[0][:160] if lineas else ""
    log(f"  OK -> {dest} ({len(data)} bytes, {max(len(lineas) - 1, 0)} filas) cabecera: {cabecera}")
    return dest


# El SII entrega el detalle de dos formas:
#  - directa: "Descargar Detalles" baja el CSV de inmediato (facturas, notas...);
#  - diferida: el SII arma el archivo en segundo plano y lo deja en la pestaña
#    "Descargas Diferidas" (Fecha petición / Periodo / Tipo Documento / Estado /
#    Archivo CSV). Así llegan las boletas (39 y 41).
TZ_CL = ZoneInfo("America/Santiago")
FECHA_RE = re.compile(r"(\d{2})/(\d{2})/(\d{4})\s+(\d{2}):(\d{2})(?::(\d{2}))?")
PERIODO_RE = re.compile(r"\b(20\d{2}(?:0[1-9]|1[0-2]))\b")
ESTADO_RE = re.compile(r"TERMINAD[AO]|EN PROCESO|PROCESANDO|PENDIENTE|INICIAD[AO]|ERROR|RECHAZAD[AO]", re.I)
BOTON_CONFIRMAR = re.compile(r"^\s*(Confirmar|Aceptar|S[ií]|Solicitar|Continuar)\s*$", re.I)
BOTON_CERRAR = re.compile(r"^\s*(Cerrar|Cancelar|OK|Volver|Close|×)\s*$", re.I)
DIF_INTENTOS = int(os.environ.get("SII_DIF_INTENTOS", "20"))
DIF_ESPERA_MS = int(os.environ.get("SII_DIF_ESPERA_MS", "15000"))
DIF_APARICION = int(os.environ.get("SII_DIF_APARICION", "3"))


def ahora_cl():
    """Hora de Chile sin zona (el SII muestra las fechas en hora de Chile)."""
    return datetime.datetime.now(TZ_CL).replace(tzinfo=None)


def parse_fecha(texto):
    """'11/12/2026 12:36:59' -> datetime; None si no hay fecha."""
    m = FECHA_RE.search(texto or "")
    if not m:
        return None
    d, mo, y, h, mi, s = (int(x) if x else 0 for x in m.groups())
    try:
        return datetime.datetime(y, mo, d, h, mi, s)
    except ValueError:
        return None


def fin_de_periodo(anio, mes):
    """Primer instante del mes siguiente: un archivo pedido desde ahí trae el mes completo."""
    return datetime.datetime(anio + 1, 1, 1) if mes == 12 else datetime.datetime(anio, mes + 1, 1)


def _norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip().lower()


def fila_desde_js(raw):
    """Convierte una fila leída del DOM (JS_FILAS) en un dict con fecha, periodo, tipo y estado."""
    celdas = raw.get("celdas") or {}

    def campo(*claves):
        for k, v in celdas.items():
            if any(c in _norm(k) for c in claves):
                return v or ""
        return ""

    texto = raw.get("texto") or ""
    m_per = PERIODO_RE.search(campo("periodo") or texto)
    m_est = ESTADO_RE.search(campo("estado") or texto)
    return {
        "idx": raw.get("idx"),
        "seccion": (raw.get("seccion") or "").strip(),
        "fecha": parse_fecha(campo("fecha") or texto),
        "periodo": m_per.group(1) if m_per else "",
        "tipo": campo("tipo"),
        "estado": m_est.group(0).upper() if m_est else "",
        "descarga": bool(raw.get("descarga")),
        "texto": texto,
    }


def es_terminada(f):
    return f["estado"].startswith("TERMINAD") and f["descarga"]


def elegir_fila(filas, seccion, periodo, fin_periodo, pedido_desde=None,
                intento=1, intentos=None, espera_aparicion=None):
    """Decide qué hacer en 'Descargas Diferidas'.

    Devuelve ('bajar', fila) | ('esperar', motivo) | ('fallar', motivo). Preferencia:
      1. un archivo TERMINADO pedido después del cierre del periodo (mes completo);
      2. el de la solicitud hecha en esta corrida (pedido_desde), cuando termina;
         mientras está en proceso se espera; si no aparece tras unos intentos se
         asume que el SII no creó una nueva;
      3. el archivo terminado más reciente, aunque sea parcial.
    """
    intentos = intentos or DIF_INTENTOS
    espera_aparicion = espera_aparicion or DIF_APARICION
    con_seccion = any(f["seccion"] for f in filas)
    propias = [f for f in filas
               if (not con_seccion or f["seccion"].lower() == seccion.lower())
               and (not f["periodo"] or f["periodo"] == periodo)]

    def clave(f):
        return f["fecha"] or datetime.datetime.min

    terminadas = sorted((f for f in propias if es_terminada(f)), key=clave, reverse=True)
    completas = [f for f in terminadas if f["fecha"] and f["fecha"] >= fin_periodo]
    if completas:
        return "bajar", completas[0]
    ultimo = intento >= intentos
    if pedido_desde is not None:
        nuevas = [f for f in propias if f["fecha"] and f["fecha"] >= pedido_desde]
        nuevas_ok = [f for f in terminadas if f in nuevas]
        if nuevas_ok:
            return "bajar", nuevas_ok[0]
        if nuevas and not ultimo:
            return "esperar", "la solicitud de esta corrida sigue en proceso"
        if not nuevas and intento < espera_aparicion:
            return "esperar", "la solicitud de esta corrida aún no aparece"
    if terminadas:
        return "bajar", terminadas[0]
    if not propias and pedido_desde is None:
        return "fallar", "no hay solicitudes para esta sección y periodo"
    if ultimo:
        return "fallar", "ninguna solicitud quedó TERMINADA a tiempo"
    return "esperar", "hay solicitudes en proceso"


def nombre_diferida(seccion, rut_emp, periodo, tipo, hubo_directa):
    """Nombre base del CSV de una descarga diferida."""
    codigos = set(re.findall(r"\d+", tipo or ""))
    if codigos and codigos <= {"39", "41"}:
        return f"RCV_{seccion}_BOLETAS_{rut_emp}_{periodo}"
    if hubo_directa:
        return f"RCV_{seccion}_DIFERIDA_{rut_emp}_{periodo}"
    return f"RCV_{seccion}_{rut_emp}_{periodo}"


# Lee las filas de todas las tablas de la página y, para cada una, la sección
# (el título "Compra" o "Venta" más cercano que la precede), sus celdas por
# encabezado y si tiene un control "Descargar" (enlace o botón). Marca la fila y
# su control con data-oula-* para poder hacer clic después.
JS_FILAS = r"""
() => {
  const propio = el => [...el.childNodes].filter(n => n.nodeType === 3)
      .map(n => n.textContent).join(' ').replace(/\s+/g, ' ').trim();
  const limpio = el => (el.textContent || '').replace(/\s+/g, ' ').trim();
  const titulos = [...document.querySelectorAll('body *')].filter(el => /^(compra|venta)$/i.test(propio(el)));
  document.querySelectorAll('[data-oula-row]').forEach(el => el.removeAttribute('data-oula-row'));
  document.querySelectorAll('[data-oula-dl]').forEach(el => el.removeAttribute('data-oula-dl'));
  const out = [];
  const vistos = new Set();
  let i = 0;
  for (const tabla of document.querySelectorAll('table')) {
    const ths = [...tabla.querySelectorAll('th')].map(limpio);
    for (const tr of tabla.querySelectorAll('tr')) {
      if (vistos.has(tr)) continue;
      vistos.add(tr);
      const tds = [...tr.children].filter(c => c.tagName === 'TD');
      if (!tds.length) continue;
      let seccion = '';
      for (const t of titulos) {
        if (t.compareDocumentPosition(tr) & Node.DOCUMENT_POSITION_FOLLOWING) seccion = propio(t);
      }
      const celdas = {};
      tds.forEach((td, k) => { celdas[ths[k] || ('col' + k)] = limpio(td); });
      const controles = [...tr.querySelectorAll('a, button, input[type=button], input[type=submit], [role=button], [role=link]')];
      const dl = controles.find(c => /descargar/i.test([c.textContent, c.value, c.getAttribute('title'),
                                                        c.getAttribute('aria-label')].filter(Boolean).join(' ')));
      tr.setAttribute('data-oula-row', String(i));
      if (dl) dl.setAttribute('data-oula-dl', String(i));
      out.push({idx: i, seccion, celdas, texto: limpio(tr), descarga: !!dl});
      i++;
    }
  }
  return out;
}
"""

# Texto de los avisos visibles (modales y alertas) del portal.
JS_AVISO = r"""
() => {
  const visible = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
                          return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  return [...document.querySelectorAll('.modal, [role=dialog], [role=alertdialog], .swal2-popup, .bootbox, .alert')]
      .filter(visible)
      .map(c => (c.innerText || c.textContent || '').replace(/\s+/g, ' ').trim())
      .filter(Boolean).join(' | ');
}
"""


def texto_aviso(page):
    try:
        return page.evaluate(JS_AVISO) or ""
    except Exception:  # noqa: BLE001
        return ""


def clic_visible(page, patron):
    """Clic en el primer botón visible cuyo nombre calce con el patrón. True si hizo clic."""
    botones = page.get_by_role("button", name=patron)
    for i in range(botones.count()):
        b = botones.nth(i)
        try:
            if b.is_visible():
                b.click()
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def leer_filas(page):
    return [fila_desde_js(r) for r in (page.evaluate(JS_FILAS) or [])]


def log_filas(filas):
    if not filas:
        log("  DIAG diferidas: sin filas")
    for f in filas:
        fecha = f["fecha"].strftime("%d/%m/%Y %H:%M:%S") if f["fecha"] else "?"
        log(f"  DIAG diferidas: {f['seccion'] or '?'} | {fecha} | {f['periodo'] or '?'} | "
            f"tipo {f['tipo'] or '?'} | {f['estado'] or '?'} | descarga: {'sí' if f['descarga'] else 'no'}")


def ir_a_diferidas(page):
    page.get_by_role("link", name=re.compile("Descargas Diferidas", re.I)).first.click()
    page.wait_for_timeout(1500)


def bajar_fila(page, fila, dest_base):
    control = page.locator(f"[data-oula-dl='{fila['idx']}']").first
    with page.expect_download(timeout=20000) as dl_info:
        control.click()
    return save_download(dl_info.value, dest_base)


def descargar_detalle(page, seccion, rut_emp, anio, mes, periodo):
    """
    Baja el detalle de la pestaña actual (COMPRA o VENTA). Devuelve (archivos, avisos).
    1) Descarga directa: "Descargar Detalles" baja el CSV al tiro.
    2) Si el SII muestra un aviso, se deja en el log (texto y captura) y, si ofrece
       confirmar, se confirma: así se pide un archivo diferido nuevo.
    3) Se va a "Descargas Diferidas" si no hubo descarga directa, si se confirmó una
       solicitud o si es VENTA (las boletas 39/41 solo llegan por ahí). Si ya hubo
       descarga directa, no encontrar un archivo diferido no es un error.
    """
    base = OUT_DIR / f"RCV_{seccion}_{rut_emp}_{periodo}"
    boton = page.get_by_role("button", name=re.compile("Descargar Detalles", re.I)).first
    directa = None
    try:
        with page.expect_download(timeout=9000) as dl_info:
            boton.click()
        directa = save_download(dl_info.value, base)
    except PWTimeout:
        pass  # sin descarga directa: el SII la deja diferida

    page.wait_for_timeout(1500)
    pedido_desde = None
    aviso = texto_aviso(page)
    if aviso:
        log(f"  Aviso del SII: {aviso[:300]}")
        shot(page, f"{seccion}_{periodo}_aviso")
        hora = ahora_cl() - datetime.timedelta(minutes=10)
        if clic_visible(page, BOTON_CONFIRMAR):
            pedido_desde = hora
            log("  Aviso confirmado (si el SII lo ofrecía, queda pedido un archivo diferido nuevo).")
            page.wait_for_timeout(1500)
            otro = texto_aviso(page)
            if otro:
                log(f"  Aviso del SII: {otro[:300]}")
        if not clic_visible(page, BOTON_CERRAR) and texto_aviso(page):
            page.keyboard.press("Escape")

    archivos = [directa] if directa else []
    if directa and pedido_desde is None and seccion != "VENTA":
        return archivos, []
    try:
        ruta, avisos = descargar_desde_diferidas(page, seccion, rut_emp, anio, mes, periodo,
                                                 pedido_desde, hubo_directa=bool(directa))
    except Exception as exc:  # noqa: BLE001
        if not directa:
            raise
        log(f"  (sin archivo diferido de {seccion} {periodo}: {exc})")
        return archivos, []
    return archivos + [ruta], avisos


def descargar_desde_diferidas(page, seccion, rut_emp, anio, mes, periodo, pedido_desde=None,
                              hubo_directa=False, intentos=None, espera_ms=None):
    """Va a 'Descargas Diferidas', elige la solicitud (elegir_fila) y baja su archivo."""
    intentos = intentos or DIF_INTENTOS
    espera_ms = DIF_ESPERA_MS if espera_ms is None else espera_ms
    fin = fin_de_periodo(anio, mes)
    ir_a_diferidas(page)
    visto = None
    for intento in range(1, intentos + 1):
        filas = leer_filas(page)
        resumen = [(f["seccion"], f["fecha"], f["periodo"], f["tipo"], f["estado"], f["descarga"]) for f in filas]
        if resumen != visto:
            log_filas(filas)
            visto = resumen
        accion, x = elegir_fila(filas, seccion, periodo, fin, pedido_desde, intento, intentos)
        if accion == "fallar":
            raise RuntimeError(f"Descarga diferida de {seccion} {periodo}: {x}.")
        if accion == "bajar":
            base = OUT_DIR / nombre_diferida(seccion, rut_emp, periodo, x["tipo"], hubo_directa)
            try:
                ruta = bajar_fila(page, x, base)
            except PWTimeout:
                log("  el control 'Descargar' no inició una descarga; reintento")
            else:
                avisos = []
                if x["fecha"] and x["fecha"] < fin and (pedido_desde is None or x["fecha"] < pedido_desde):
                    msg = (f"{seccion} {periodo}: el archivo del SII se pidió el {x['fecha']:%d/%m/%Y %H:%M}, "
                           f"antes del cierre del periodo; puede faltar lo posterior a esa fecha")
                    log(f"  OJO: {msg}")
                    avisos.append(msg)
                return ruta, avisos
        elif intento == 1 or intento % 5 == 0:
            log(f"  esperando descarga diferida ({intento}/{intentos}): {x}")
        clic_visible(page, re.compile("Refrescar", re.I))
        page.wait_for_timeout(espera_ms)
    raise RuntimeError(f"La descarga diferida de {seccion} {periodo} no quedó TERMINADA a tiempo.")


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
    avisos = []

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
                try:
                    ir_a_tab(page, tab)
                    _, av = descargar_detalle(page, seccion, rut_emp, anio, mes_num, periodo)
                    avisos.extend(av)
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

    if avisos:
        log(f"Avisos ({len(avisos)}):")
        for a in avisos:
            log(f"  - {a}")
    if errores:
        log(f"Terminado con {len(errores)} fallo(s): {', '.join(errores)}")
        # No abortamos el workflow: lo ya descargado se sube igual por el artifact.
        sys.exit(0 if len(errores) < 99 else 1)
    log("Todos los periodos descargados correctamente.")


if __name__ == "__main__":
    main()
