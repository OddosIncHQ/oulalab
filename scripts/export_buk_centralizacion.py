#!/usr/bin/env python3
"""Robot de BUK: baja la Centralización Contable del mes cerrado para la Carga Diaria Contable.

El plan de BUK de OulaLab no trae API, así que este robot entra a BUK con un usuario propio
(secretos BUK_URL, BUK_USUARIO y BUK_CLAVE) y hace lo mismo que se hace a mano:
cierra los avisos, va a Remuneraciones → Procesos, abre el mes, revisa que el proceso de OulaLab
esté Pagado y, en Proceso general → Contabilidad, regenera si no dice «Actualizado» y descarga.
BUK baja un ZIP con la contabilidad de todas las empresas: el robot se queda solo con la de
OulaLab (por el RUT de la compañía en Odoo) y del mes pedido.

Reglas:
- Primero pregunta a Odoo si el mes ya está cargado en el diario de Remuneraciones. Si está,
  no entra a BUK.
- Si BUK pide un código de verificación o un captcha, o el usuario entra con Google o
  Microsoft, se detiene y lo avisa. No intenta saltarlos.
- Solo cierra avisos, navega, regenera la contabilidad del mes y la descarga. Nunca hace clic
  en lo que procesa, cierra periodos, envía, aprueba, crea o borra algo.
- El Excel queda en buk_privado/, fuera de los artefactos (el repo es público), y lo carga
  scripts/import_to_odoo.py en borrador. Nunca imprime datos del archivo ni de la página.
- Si algo falla, la estructura de la página y una captura van al chatter del diario de
  Remuneraciones en Odoo, nunca a GitHub.

Variables:
  BUK_URL, BUK_USUARIO, BUK_CLAVE   secretos; sin ellos no hace nada.
  BUK_MES      'AAAA-MM' para bajar otro mes (por defecto, el mes anterior en Chile).
  BUK_FORZAR   '1' para bajar aunque el mes ya esté en Odoo (prueba: Odoo no lo duplica).
  BUK_RUTA_PROCESOS  ruta de Remuneraciones → Procesos (por defecto /cl/variables).
  BUK_PROCESO  nombre del proceso de la empresa en la lista del mes (por defecto 'oulalab');
               si no está Pagado, el robot espera al día siguiente.
  BUK_RUT_EMPRESA  RUT de la empresa si Odoo no responde (el de la compañía en Odoo manda).
  ODOO_URL, ODOO_DB, ODOO_LOGIN, ODOO_API_KEY, ODOO_UID   para la revisión y el diagnóstico.
"""
import base64
import calendar
import datetime
import io
import json
import os
import pathlib
import re
import shutil
import socket
import sys
import tempfile
import time
import unicodedata
import xmlrpc.client
import zipfile
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

BUK_URL = os.environ.get("BUK_URL", "").strip().rstrip("/")
# Las rutas de BUK se arman desde la dirección base: BUK_URL puede venir con la página de
# inicio de sesión (…/users/sign_in) y entonces …/users/sign_in/cl/variables da 404.
BUK_BASE = (lambda p: f"{p.scheme}://{p.netloc}" if p.netloc else BUK_URL)(urlsplit(BUK_URL))
BUK_USUARIO = os.environ.get("BUK_USUARIO", "").strip()
BUK_CLAVE = os.environ.get("BUK_CLAVE", "")
BUK_MES = os.environ.get("BUK_MES", "").strip()
BUK_FORZAR = os.environ.get("BUK_FORZAR", "").strip().lower() in ("1", "true", "si", "sí", "yes")
BUK_RUTA = "/" + os.environ.get("BUK_RUTA_PROCESOS", "/cl/variables").strip().strip("/")
BUK_PROCESO = os.environ.get("BUK_PROCESO", "").strip() or "oulalab"
BUK_RUT_EMPRESA = os.environ.get("BUK_RUT_EMPRESA", "").strip()
OUT_DIR = pathlib.Path(os.environ.get("BUK_DIR", "buk_privado"))
CHROME = os.environ.get("BUK_CHROME", "").strip()  # solo para pruebas locales

ZONA = ZoneInfo("America/Santiago")
MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre")
ABREV = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
ENCABEZADOS = ("RUT", "CUENTA CONTABLE", "VALOR DEBE", "VALOR HABER")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# Clics que el robot nunca hace, aunque el texto calce con un paso.
PROHIBIDOS = re.compile(
    r"\b(cerrar|reabrir|abrir nuevo|procesar|reprocesar|enviar|eliminar|borrar|aprobar|"
    r"rechazar|pagar|firmar|anular|confirmar|publicar|guardar|desactivar|finiquit\w*|"
    r"recalcular|importar|subir|crear|analizar)\b")
MAX_DESCARGA = 200 * 1024 * 1024  # bytes descomprimidos que se aceptan del ZIP de BUK

sys.stdout.reconfigure(line_buffering=True)


class Detenido(Exception):
    """BUK pidió algo que el robot no debe resolver (código, captcha, SSO) o no hay salida."""


def log(msg):
    print(f"[BUK] {msg}")


def normal(texto):
    """Minúsculas, sin tildes y con un espacio entre palabras."""
    texto = unicodedata.normalize("NFKD", str(texto or ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", texto).strip().lower()


def mes_objetivo(hoy=None):
    """(año, mes) a bajar: BUK_MES o el mes anterior al de hoy en Chile."""
    if BUK_MES:
        match = re.fullmatch(r"(20\d{2})-(0[1-9]|1[0-2])", BUK_MES)
        if not match:
            raise SystemExit(f"[BUK] BUK_MES debe ser AAAA-MM (llegó «{BUK_MES}»).")
        return int(match.group(1)), int(match.group(2))
    hoy = hoy or datetime.datetime.now(ZONA).date()
    primero = hoy.replace(day=1)
    anterior = primero - datetime.timedelta(days=1)
    return anterior.year, anterior.month


def textos_mes(anio, mes):
    """Formas en que BUK puede escribir el mes, ya normalizadas."""
    nombre, corto, yy = MESES[mes - 1], ABREV[mes - 1], f"{anio % 100:02d}"
    return [
        f"{nombre} {anio}", f"{nombre} de {anio}", f"{nombre} '{yy}", f"{nombre} {yy}",
        f"{corto} {anio}", f"{corto}-{anio}", f"{corto}. {anio}", f"{corto} '{yy}",
        f"{mes:02d}/{anio}", f"{mes:02d}-{anio}", f"{anio}-{mes:02d}", f"{anio}/{mes:02d}",
        f"{mes}/{anio}",
    ]


def periodos_en_texto(texto):
    """{(año, mes)} que menciona un texto ('Periodo: Noviembre '26', 'nov-2026', '2026-11')."""
    base = normal(texto)
    hallados = set()
    for i, nombre in enumerate(MESES):
        patron = rf"\b({nombre}|{ABREV[i]})\b\.?[\s/-]*(?:de\s*)?'?(\d{{4}}|\d{{2}})\b"
        for match in re.finditer(patron, base):
            anio = int(match.group(2))
            hallados.add((anio + 2000 if anio < 100 else anio, i + 1))
    for match in re.finditer(r"\b(20\d{2})[-/](0[1-9]|1[0-2])\b", base):
        hallados.add((int(match.group(1)), int(match.group(2))))
    return hallados


# --------------------------------------------------------------------------- #
# Odoo: ¿ya está el mes? y diagnóstico privado
# --------------------------------------------------------------------------- #
class Odoo:
    def __init__(self):
        self.url = os.environ.get("ODOO_URL", "").strip().rstrip("/")
        self.db = os.environ.get("ODOO_DB", "").strip()
        self.login = os.environ.get("ODOO_LOGIN", "").strip()
        self.key = os.environ.get("ODOO_API_KEY", "").strip()
        self.uid_respaldo = os.environ.get("ODOO_UID", "").strip()
        self.uid = None
        self.diario = None
        self.rut_empresa = ""

    def conectar(self):
        if not all((self.url, self.db, self.login, self.key)):
            log("Sin credenciales de Odoo: no reviso si el mes ya está ni dejo diagnóstico.")
            return False
        common = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/common")
        self.models = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/object")
        for intento in range(1, 9):  # Odoo.sh se reinicia unos minutos con cada merge
            try:
                common.version()
                break
            except (xmlrpc.client.ProtocolError, ConnectionError, socket.timeout, OSError) as exc:
                log(f"Odoo no responde ({type(exc).__name__}); reintento {intento}/8 en 45 s...")
                time.sleep(45)
        else:
            log("Odoo no respondió: sigo sin revisar si el mes ya está.")
            return False
        try:
            self.uid = common.authenticate(self.db, self.login, self.key, {})
        except Exception:  # noqa: BLE001
            self.uid = False
        if not self.uid and self.uid_respaldo.isdigit():
            # Igual que import_to_odoo.py: en este Odoo authenticate() rechaza la API key
            # aunque execute_kw la acepta con el uid de su dueño.
            uid = int(self.uid_respaldo)
            try:
                rec = self.models.execute_kw(self.db, uid, self.key, "res.users", "read",
                                             [[uid]], {"fields": ["login"]})
                if rec and (rec[0].get("login") or "").strip().lower() == self.login.lower():
                    self.uid = uid
            except Exception:  # noqa: BLE001
                pass
        if not self.uid:
            log("Odoo rechazó la autenticación: sigo sin revisar si el mes ya está.")
            return False
        return True

    def call(self, model, method, *args, **kw):
        return self.models.execute_kw(self.db, self.uid, self.key, model, method, list(args), kw)

    def mes_cargado(self, anio, mes):
        """Asientos vigentes de 'Remuneracion…' al cierre del mes en el diario de BUK de la
        compañía del usuario (el mismo freno de la Carga Diaria Contable). None si no se sabe."""
        try:
            usuario = self.call("res.users", "read", [self.uid], fields=["company_id"])
            compania = usuario[0]["company_id"][0]
            datos = self.call("res.company", "read", [compania],
                              fields=["buk_salary_journal_id", "vat"])
            self.rut_empresa = nucleo_rut(datos[0].get("vat"))
            diario = datos[0].get("buk_salary_journal_id")
            if not diario:
                log("La compañía no tiene Diario de Remuneraciones (BUK) configurado.")
                return None
            self.diario = diario[0]
            cierre = datetime.date(anio, mes, calendar.monthrange(anio, mes)[1])
            return self.call("account.move", "search_count", [
                ("journal_id", "=", self.diario), ("date", "=", cierre.isoformat()),
                ("state", "!=", "cancel"), ("ref", "ilike", "remuneraci")])
        except Exception as exc:  # noqa: BLE001
            log(f"No pude revisar el mes en Odoo ({type(exc).__name__}).")
            return None

    def diagnostico(self, motivo, estructura, captura=None):
        """Nota privada en el diario de Remuneraciones con la estructura y la captura."""
        if not self.uid or not self.diario:
            log("Sin diario de Odoo para dejar el diagnóstico.")
            return
        try:
            adjuntos = [self.call("ir.attachment", "create", {
                "name": "buk_robot_diagnostico.json", "res_model": "account.journal",
                "res_id": self.diario, "mimetype": "application/json",
                "datas": base64.b64encode(json.dumps(estructura, ensure_ascii=False,
                                                     indent=1).encode()).decode(),
            })]
            if captura:
                adjuntos.append(self.call("ir.attachment", "create", {
                    "name": "buk_robot_captura.png", "res_model": "account.journal",
                    "res_id": self.diario, "mimetype": "image/png",
                    "datas": base64.b64encode(captura).decode(),
                }))
            self.call("account.journal", "message_post", [self.diario],
                      body=f"Robot de BUK: {motivo}", attachment_ids=adjuntos,
                      message_type="comment", subtype_xmlid="mail.mt_note")
            log("Diagnóstico guardado en Odoo (diario de Remuneraciones).")
        except Exception as exc:  # noqa: BLE001
            log(f"No pude guardar el diagnóstico en Odoo ({type(exc).__name__}).")


# --------------------------------------------------------------------------- #
# Excel
# --------------------------------------------------------------------------- #
def nucleo_rut(texto):
    """'78.107.873-5' -> '781078735' (sin puntos ni guion, K mayúscula, sin ceros adelante)."""
    return re.sub(r"[^0-9K]", "", str(texto or "").upper()).lstrip("0")


def leer_hoja(filas):
    """Lo que dicen las primeras filas de una hoja: la fila de encabezados de la
    Centralización Contable (None si no la tiene), los meses de 'Periodo:' y el RUT de
    'Empresa: Nombre (RUT)'."""
    info = {"encabezado": None, "periodos": set(), "rut": ""}
    for i, fila in enumerate(filas[:25]):
        celdas = [str(v).strip() for v in fila if v not in (None, "")]
        if all(h in [c.upper() for c in celdas] for h in ENCABEZADOS):
            info["encabezado"] = i
            break
        for celda in celdas:
            base = normal(celda)
            if base.startswith("periodo"):
                info["periodos"] |= periodos_en_texto(celda)
            elif base.startswith("empresa"):
                match = re.search(r"\(([^)]*)\)\s*$", celda)
                if match:
                    info["rut"] = nucleo_rut(match.group(1))
    return info


def hojas_de(datos, nombre):
    """[(libro, hoja, filas)] del Excel bajado o de cada Excel del ZIP bajado."""
    import openpyxl

    try:
        contenedor = zipfile.ZipFile(io.BytesIO(datos))
    except zipfile.BadZipFile:
        raise Detenido("lo que bajó BUK no es un ZIP ni un Excel") from None
    with contenedor:
        nombres = contenedor.namelist()
        if "xl/workbook.xml" in nombres:  # el Excel mismo (un .xlsx también es un ZIP)
            libros = [(nombre, datos)]
        else:
            libros, total = [], 0
            for miembro in contenedor.infolist():
                if not miembro.filename.lower().endswith((".xlsx", ".xlsm")):
                    continue
                total += miembro.file_size
                if total > MAX_DESCARGA:
                    raise Detenido("el ZIP de BUK es demasiado grande")
                libros.append((pathlib.PurePosixPath(miembro.filename).name,
                               contenedor.read(miembro)))
    hojas = []
    for libro, contenido in libros:
        try:
            wb = openpyxl.load_workbook(io.BytesIO(contenido), read_only=True, data_only=True)
        except Exception:  # noqa: BLE001
            continue
        try:
            for ws in wb.worksheets:
                hojas.append((libro, ws.title, [tuple(f) for f in ws.iter_rows(values_only=True)]))
        finally:
            wb.close()
    return hojas


def extraer_centralizacion(datos, nombre, anio, mes, rut):
    """Filas de la Centralización Contable de la empresa `rut` para ese mes, sacadas del ZIP
    (o del Excel) que bajó BUK. Lanza Detenido si no está, sin datos de la planilla."""
    hojas = hojas_de(datos, nombre)
    if not hojas:
        raise Detenido("la descarga de BUK no trae planillas Excel")
    centralizaciones = [(filas, leer_hoja(filas)) for _, _, filas in hojas]
    centralizaciones = [(f, i) for f, i in centralizaciones if i["encabezado"] is not None]
    if not centralizaciones:
        raise Detenido("la descarga de BUK no trae la Centralización Contable")
    del_mes = [(f, i) for f, i in centralizaciones if not i["periodos"] or (anio, mes) in i["periodos"]]
    if not del_mes:
        raise Detenido("la descarga de BUK es de otro mes")
    if rut:
        propias = [(f, i) for f, i in del_mes if i["rut"] == rut]
    elif len(del_mes) == 1:
        propias = del_mes
    else:
        raise Detenido("la descarga trae varias empresas y no sé el RUT de OulaLab "
                       "(falta el RUT en la compañía de Odoo)")
    if not propias:
        raise Detenido(f"la descarga trae {len(del_mes)} empresa(s) y ninguna con el RUT de la "
                       "compañía de Odoo")
    if len(propias) > 1:
        raise Detenido("la descarga trae más de una planilla de la empresa para ese mes")
    return propias[0][0]


def guardar_filas(filas, anio, mes):
    """Deja en buk_privado/ un Excel solo con la planilla de la empresa."""
    import openpyxl

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    libro = openpyxl.Workbook()
    hoja = libro.active
    hoja.title = "Centralizacion Contable"
    for fila in filas:
        hoja.append(list(fila))
    ruta = OUT_DIR / f"Centralizacion_Contable_BUK_{anio}-{mes:02d}.xlsx"
    libro.save(ruta)
    return ruta


# --------------------------------------------------------------------------- #
# Navegador
# --------------------------------------------------------------------------- #
JS_CANDIDATOS = """
(sel) => {
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const out = [];
  document.querySelectorAll('[data-buk-robot]').forEach(el => el.removeAttribute('data-buk-robot'));
  document.querySelectorAll(sel).forEach((el, i) => {
    if (!visible(el) || el.closest('table')) return;
    const texto = (el.innerText || el.value || el.getAttribute('aria-label') ||
                   el.getAttribute('title') || '').replace(/\\s+/g, ' ').trim();
    if (!texto || texto.length > 80) return;
    el.setAttribute('data-buk-robot', String(i));
    out.push({id: String(i), texto, tag: el.tagName.toLowerCase(),
              href: el.getAttribute('href') || ''});
  });
  return out;
}
"""
CLICABLES = ("a[href], button, [role=button], [role=menuitem], [role=tab], [role=option], "
             "input[type=submit], input[type=button], summary, li[onclick], span[onclick]")


def candidatos(page):
    try:
        return page.evaluate(JS_CANDIDATOS, CLICABLES)
    except Exception:  # noqa: BLE001
        return []


def buscar(page, patrones, segundos=10):
    """Primer elemento visible (fuera de tablas) cuyo texto calza con un patrón, en el orden
    de los patrones; entre iguales, el de texto más corto. Espera hasta `segundos` a que
    aparezca (la página puede estar navegando o dibujándose). None si no hay."""
    limite = time.monotonic() + segundos
    while True:
        elegido = _buscar_una_vez(page, patrones)
        if elegido or time.monotonic() >= limite:
            return elegido
        page.wait_for_timeout(500)


def _buscar_una_vez(page, patrones):
    lista = candidatos(page)
    for patron in patrones:
        exactos, parciales = [], []
        for c in lista:
            texto = normal(c["texto"])
            if PROHIBIDOS.search(texto):
                continue
            if texto == patron:
                exactos.append(c)
            elif patron in texto:
                parciales.append(c)
        elegido = (exactos or sorted(parciales, key=lambda c: len(c["texto"])))[:1]
        if elegido:
            return elegido[0]
    return None


def clic(page, elemento):
    page.locator(f'[data-buk-robot="{elemento["id"]}"]').first.click(timeout=15000)
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:  # noqa: BLE001
        pass


def estructura(page, motivo=""):
    """Cómo está armada la página, sin datos de personas ni montos: textos de menús, botones,
    encabezados y campos (sin valores), y la ruta de la URL sin parámetros."""
    try:
        datos = page.evaluate("""
        () => {
          const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
          const txt = (el) => (el.innerText || el.value || el.getAttribute('aria-label') || '')
                                .replace(/\\s+/g, ' ').trim().slice(0, 60);
          const fuera = (el) => !el.closest('table');
          const uniq = (xs) => [...new Set(xs.filter(Boolean))];
          const ruta = (h) => { try { const u = new URL(h, location.href);
                                return u.host === location.host ? u.pathname : u.host; }
                                catch (e) { return ''; } };
          return {
            titulo: document.title.slice(0, 80),
            encabezados: uniq([...document.querySelectorAll('h1,h2,h3,legend')].filter(vis)
                              .map(txt)).slice(0, 40),
            menus: uniq([...document.querySelectorAll(
                         'nav a, aside a, header a, [role=menuitem], [role=tab]')]
                       .filter(vis).map(txt)).slice(0, 150),
            enlaces: uniq([...document.querySelectorAll('a[href]')].filter(vis).filter(fuera)
                         .map(a => txt(a) + ' -> ' + ruta(a.getAttribute('href')))).slice(0, 200),
            botones: uniq([...document.querySelectorAll('button,[role=button],input[type=submit]')]
                         .filter(vis).filter(fuera).map(txt)).slice(0, 100),
            selectores: [...document.querySelectorAll('select')].filter(vis).slice(0, 10).map(s => ({
                nombre: s.name || s.id || '',
                opciones: [...s.options].slice(0, 40).map(o => o.text.trim().slice(0, 40)) })),
            campos: [...document.querySelectorAll('input,textarea')].filter(vis).slice(0, 40)
                     .map(i => (i.type || 'text') + ':' + (i.name || i.id || i.placeholder || '')),
            iframes: [...document.querySelectorAll('iframe')].map(f => ruta(f.src || '')).slice(0, 10),
            tablas: document.querySelectorAll('table').length,
            // Esqueleto de 'Proceso general' (solo tarjetas, sin personas): etiquetas, clases,
            // rutas y textos cortos, para ajustar el robot si BUK cambia las tarjetas o su menú.
            proceso_general: (() => {
              const n = (t) => String(t || '').replace(/\\s+/g, ' ').trim().toLowerCase();
              const titulo = [...document.querySelectorAll('h1,h2,h3,h4,legend,div,span')]
                .find((e) => e.children.length === 0 && n(e.textContent) === 'proceso general');
              if (!titulo) return null;
              let caja = titulo.parentElement;
              for (let i = 0; i < 4 && caja && !n(caja.innerText).includes('contabilidad'); i += 1) caja = caja.parentElement;
              if (!caja) return null;
              const nodos = [];
              const recorrer = (el, nivel) => {
                if (nodos.length >= 250 || nivel > 9 || el.closest('table')
                    || ['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE'].includes(el.tagName)) return;
                const propio = [...el.childNodes].filter((x) => x.nodeType === 3).map((x) => x.textContent).join(' ');
                nodos.push('  '.repeat(nivel) + [el.tagName.toLowerCase(),
                  String(el.className || '').split(/\\s+/).slice(0, 2).join('.'),
                  el.getAttribute('href') ? 'href=' + ruta(el.getAttribute('href')) : '',
                  el.getAttribute('role') ? 'role=' + el.getAttribute('role') : '',
                  [...el.attributes].filter((x) => x.name.startsWith('data-')).map((x) => x.name).join(','),
                  vis(el) ? '' : '(oculto)', n(propio).slice(0, 25)].filter(Boolean).join(' '));
                if (el.tagName !== 'svg') [...el.children].forEach((h) => recorrer(h, nivel + 1));
              };
              if (['BODY', 'HTML'].includes(caja.tagName) || n(caja.innerText).length > 3000) {
                let h = titulo.nextElementSibling;
                for (let i = 0; i < 12 && h; i += 1, h = h.nextElementSibling) recorrer(h, 0);
              } else {
                recorrer(caja, 0);
              }
              return nodos;
            })(),
          };
        }""")
    except Exception as exc:  # noqa: BLE001
        datos = {"error": type(exc).__name__}
    try:
        from urllib.parse import urlsplit
        partes = urlsplit(page.url)
        datos["url"] = partes.path if partes.netloc == urlsplit(BUK_URL).netloc else partes.netloc
    except Exception:  # noqa: BLE001
        pass
    datos["motivo"] = motivo
    return datos


def hay_captcha(page):
    """True si la página muestra un captcha para resolver. Un reCAPTCHA invisible (v3) no
    cuenta: no pide nada y es BUK quien decide si deja pasar."""
    try:
        return page.evaluate("""() => {
          const marco = (f) => /recaptcha|hcaptcha|turnstile|captcha/i.test((f.src || '') + ' ' + (f.title || ''));
          const grande = (el) => { const r = el.getBoundingClientRect(); return r.width > 30 && r.height > 30; };
          if ([...document.querySelectorAll('iframe')].some(f => marco(f) && !/size=invisible/.test(f.src || '')
                                                               && grande(f))) return true;
          return [...document.querySelectorAll('.g-recaptcha, .h-captcha, .cf-turnstile, [data-sitekey]')]
                   .some(el => (el.getAttribute('data-size') || '') !== 'invisible');
        }""")
    except Exception:  # noqa: BLE001
        return False


def pide_verificacion(page):
    """'captcha', 'codigo', 'sso' o '' según lo que muestra la página."""
    try:
        host = normal(page.url.split("/")[2] if "//" in page.url else "")
    except Exception:  # noqa: BLE001
        host = ""
    if any(h in host for h in ("google.", "microsoftonline.", "live.com", "okta", "auth0")):
        return "sso"
    if hay_captcha(page):
        return "captcha"
    try:
        texto = normal(page.locator("body").inner_text(timeout=5000))
    except Exception:  # noqa: BLE001
        texto = ""
    if re.search(r"codigo (de )?(verificacion|seguridad|acceso)|te (hemos )?enviado un codigo|"
                 r"ingresa el codigo|doble factor|segundo factor", texto):
        return "codigo"
    return ""


def campo(page, selectores):
    for sel in selectores:
        loc = page.locator(sel)
        try:
            if loc.count() and loc.first.is_visible():
                return loc.first
        except Exception:  # noqa: BLE001
            continue
    return None


def enviar_formulario(page, caja):
    boton = campo(page, ("button[type=submit]", "input[type=submit]"))
    if boton is None:
        for texto in ("Continuar", "Siguiente", "Ingresar", "Iniciar sesión", "Entrar"):
            loc = page.get_by_role("button", name=texto)
            if loc.count():
                boton = loc.first
                break
    if boton is not None:
        boton.click()
    else:
        caja.press("Enter")


SSO = "ese usuario entra con Google o Microsoft; el robot necesita uno con correo y clave"
PIDE = {"captcha": "un captcha", "codigo": "un código de verificación (doble factor)"}
CORREO = ("input[type=email]", "input[name*='email' i]", "input[id*='email' i]",
          "input[autocomplete=username]", "input[name*='user' i]", "input[name*='login' i]")
CLAVE = ("input[type=password]",)


def entrar(page):
    """Inicia sesión en BUK con correo y clave. Lanza Detenido si BUK pide otra cosa."""
    log("Abriendo BUK...")
    page.goto(BUK_URL, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:  # noqa: BLE001
        pass
    if hay_captcha(page):
        raise Detenido("BUK muestra un captcha en el inicio de sesión")
    correo = campo(page, CORREO)
    if correo is None and campo(page, CLAVE) is None:
        # Puede que la portada tenga un botón para ir al inicio de sesión.
        boton = buscar(page, ("iniciar sesion", "ingresar", "entrar"), segundos=3)
        if boton:
            clic(page, boton)
            correo = campo(page, CORREO)
    if correo is None:
        raise Detenido("no encontré el campo del correo en la página de inicio de BUK")
    correo.fill(BUK_USUARIO)
    clave = campo(page, CLAVE)
    if clave is None:  # BUK pide primero el correo y después la clave
        enviar_formulario(page, correo)
        try:
            page.locator(CLAVE[0]).first.wait_for(state="visible", timeout=25000)
        except Exception:  # noqa: BLE001
            pass
        clave = campo(page, CLAVE)
    if clave is None:
        motivo = pide_verificacion(page)
        if motivo == "sso":
            raise Detenido(SSO)
        if motivo:
            raise Detenido(f"BUK pidió {PIDE[motivo]} antes de la clave")
        raise Detenido("BUK no mostró el campo de la clave")
    if hay_captcha(page):
        raise Detenido("BUK muestra un captcha junto a la clave")
    clave.fill(BUK_CLAVE)
    enviar_formulario(page, clave)
    for _ in range(45):
        page.wait_for_timeout(1000)
        if campo(page, CLAVE) is None:
            break
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:  # noqa: BLE001
        pass
    motivo = pide_verificacion(page)
    if motivo == "sso":
        raise Detenido(SSO)
    if motivo:
        raise Detenido(f"BUK pidió {PIDE[motivo]} al entrar")
    if campo(page, CLAVE) is not None:
        raise Detenido("BUK no aceptó el usuario o la clave (revisa BUK_USUARIO y BUK_CLAVE)")
    log("Sesión iniciada.")


def esperar_descarga(page, descargas, segundos):
    """Espera la descarga. Con la API síncrona de Playwright los eventos solo llegan mientras
    se llama a Playwright: por eso wait_for_timeout y no time.sleep."""
    for _ in range(segundos * 2):
        if descargas:
            return descargas[0]
        page.wait_for_timeout(500)
    return descargas[0] if descargas else None


# --------------------------------------------------------------------------- #
# El camino de BUK: avisos, Procesos, mes, proceso Pagado, Contabilidad
# --------------------------------------------------------------------------- #
JS_NORMAL = """const norm = (t) => String(t || '').normalize('NFKD').replace(/[\\u0300-\\u036f]/g, '')
                 .replace(/\\s+/g, ' ').trim().toLowerCase();
const ICONOS = ['calculate', 'draft', 'docs', 'blind', 'download', 'menu', 'refresh', 'autorenew',
                'sync', 'description', 'article', 'receipt', 'payments', 'folder', 'delete', 'edit',
                'visibility', 'close', 'check', 'lock', 'add', 'remove'];
const sinIconos = (t) => norm(t).split(' ').filter((w) => w && !w.includes('_') && !ICONOS.includes(w)
                      && !/^[⋮…]$/.test(w)).join(' ');
const vis = (el) => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
                      return r.width > 0 && r.height > 0 && s.visibility !== 'hidden'; };"""

JS_CERRAR_AVISOS = "() => {" + JS_NORMAL + """
  const dialogos = [...document.querySelectorAll(
      '[role=dialog], [role=alertdialog], .modal, .swal2-popup, .ReactModal__Content')].filter(vis);
  for (const d of dialogos) {
    const cerrar = [...d.querySelectorAll('button, a, [role=button], span, i')].find((b) => vis(b) && (
        b.matches('.close, .btn-close, [data-dismiss=modal], [data-bs-dismiss=modal]')
        || /^(close|cerrar)$/.test(norm(b.getAttribute('aria-label')))
        || /^[×✕✖x]$/.test(norm(b.textContent))));
    if (cerrar) { cerrar.click(); return true; }
  }
  return false;
}"""

JS_PERIODO = "(variantes) => {" + JS_NORMAL + """
  for (const a of document.querySelectorAll('table a[href]')) {
    if (variantes.includes(norm(a.textContent))) return a.getAttribute('href');
  }
  return '';
}"""

JS_PROCESO = "(nombre) => {" + JS_NORMAL + """
  const ESTADOS = ['pagado', 'en revision', 'iniciado', 'calculado', 'aprobado', 'cerrado', 'abierto',
                   'en proceso', 'procesado', 'pendiente', 'borrador', 'finalizado', 'anulado'];
  const filas = [...document.querySelectorAll('tr, [role=row]')]
    .filter((f) => vis(f) && norm(f.innerText).includes(nombre) && !f.querySelector('th, [role=columnheader]'));
  if (!filas.length) return {hallado: false, estado: ''};
  filas.sort((a, b) => a.innerText.length - b.innerText.length);
  const fila = filas[0];
  const celdas = [...fila.querySelectorAll('td, [role=cell], [role=gridcell]')].filter(vis);
  const encabezado = [...document.querySelectorAll('th, [role=columnheader]')]
    .find((e) => vis(e) && sinIconos(e.innerText).startsWith('estado'));
  if (encabezado) {
    const r = encabezado.getBoundingClientRect();
    const celda = celdas.find((c) => { const q = c.getBoundingClientRect(); const x = (q.left + q.right) / 2;
                                       return x >= r.left - 2 && x <= r.right + 2; });
    if (celda) return {hallado: true, estado: sinIconos(celda.innerText)};
  }
  const conocida = celdas.map((c) => sinIconos(c.innerText)).find((t) => ESTADOS.includes(t));
  if (conocida) return {hallado: true, estado: conocida};
  const texto = sinIconos(fila.innerText);
  return {hallado: true, estado: ESTADOS.find((e) => texto.includes(e)) || ''};
}"""

# Tarjeta 'Contabilidad' de Proceso general: marca su botón de menú (⋮) y devuelve el estado
# que muestra debajo del título ('actualizado', 'no generado', ...).
JS_TARJETA = "(titulo) => {" + JS_NORMAL + """
  document.querySelectorAll('[data-buk-robot]').forEach((e) => e.removeAttribute('data-buk-robot'));
  const titulos = [...document.querySelectorAll('body *')].filter((el) => vis(el) && !el.closest('table')
      && [...el.childNodes].some((n) => n.nodeType === 3 && sinIconos(n.textContent) === titulo));
  for (const t of titulos) {
    let tarjeta = t.parentElement;
    for (let i = 0; i < 6 && tarjeta; i += 1, tarjeta = tarjeta.parentElement) {
      if (sinIconos(tarjeta.innerText).length > 80) break;
      const hojas = [...tarjeta.querySelectorAll('*')].filter((e) => vis(e) && !e.contains(t));
      const kebab = hojas.find((e) => e.children.length === 0
                                   && /^(more_vert|more_horiz|⋮|…)$/.test(norm(e.textContent)))
        || hojas.find((e) => e.matches(
             'button, [role=button], [data-toggle], [data-bs-toggle], .dropdown-toggle, [aria-haspopup]'));
      if (kebab) {
        kebab.setAttribute('data-buk-robot', 'menu');
        const estado = sinIconos(tarjeta.innerText).split(' ').filter((w) => w !== titulo).join(' ');
        return {hallada: true, estado};
      }
    }
  }
  return {hallada: false, estado: ''};
}"""

JS_OPCION = "(texto) => {" + JS_NORMAL + """
  const menu = document.querySelector('[data-buk-robot="menu"]');
  const m = menu ? menu.getBoundingClientRect() : {left: 0, bottom: 0};
  const opciones = [...document.querySelectorAll(
      'a, button, li, [role=menuitem], [role=option], span, div')]
    .filter((el) => vis(el) && !el.closest('table') && el.innerText.length < 60 && sinIconos(el.innerText) === texto);
  if (!opciones.length) return false;
  const lejos = (el) => { const r = el.getBoundingClientRect();
                          return Math.abs(r.top - m.bottom) + Math.abs(r.left - m.left) / 4; };
  opciones.sort((a, b) => (a.querySelectorAll('*').length - b.querySelectorAll('*').length) || (lejos(a) - lejos(b)));
  const minimo = opciones[0].querySelectorAll('*').length;
  const elegida = opciones.filter((o) => o.querySelectorAll('*').length === minimo)
    .sort((a, b) => lejos(a) - lejos(b))[0];
  elegida.setAttribute('data-buk-robot', 'opcion');
  return true;
}"""

# Botón de confirmación de un aviso que BUK abra después de 'Regenerar'.
JS_CONFIRMAR = "() => {" + JS_NORMAL + """
  const dialogos = [...document.querySelectorAll(
      '[role=dialog], [role=alertdialog], .modal, .swal2-popup')].filter(vis);
  for (const d of dialogos) {
    const b = [...d.querySelectorAll('button, a, [role=button]')].find((x) => vis(x)
        && /^(regenerar|aceptar|si|si, regenerar|confirmar|continuar|ok)$/.test(norm(x.textContent)));
    if (b) { b.click(); return true; }
  }
  return false;
}"""


def esperar_red(page):
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:  # noqa: BLE001
        pass


def cerrar_avisos(page):
    """Cierra con su × los avisos que tapan la página (p. ej. 'Aviso de Facturación')."""
    for _ in range(4):
        try:
            cerro = page.evaluate(JS_CERRAR_AVISOS)
        except Exception:  # noqa: BLE001
            return
        if not cerro:
            return
        log("Cerré un aviso de BUK.")
        page.wait_for_timeout(800)


def ir(page, url):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    esperar_red(page)
    cerrar_avisos(page)


def sondear(page, funcion, segundos):
    """Repite funcion() hasta que devuelva algo verdadero o pasen `segundos`."""
    limite = time.monotonic() + segundos
    while True:
        try:
            valor = funcion()
        except Exception:  # noqa: BLE001  (la página puede estar navegando)
            valor = None
        if valor or time.monotonic() >= limite:
            return valor
        page.wait_for_timeout(500)


def abrir_periodo(page, anio, mes):
    """Remuneraciones → Procesos → el mes, en la pestaña Procesos."""
    ir(page, BUK_BASE + BUK_RUTA)
    variantes = textos_mes(anio, mes)
    href = sondear(page, lambda: page.evaluate(JS_PERIODO, variantes), 15)
    if not href:
        # Si la ruta directa cambió, desde la portada y por el menú, como se hace a mano.
        ir(page, BUK_BASE + "/")
        for texto in ("remuneraciones", "procesos"):
            elemento = buscar(page, (texto,), segundos=8)
            if elemento:
                clic(page, elemento)
                cerrar_avisos(page)
        href = sondear(page, lambda: page.evaluate(JS_PERIODO, variantes), 15)
    if not href:
        raise Detenido(f"no encontré {MESES[mes - 1]} {anio} en Remuneraciones → Procesos")
    partes = urlsplit(urljoin(page.url, href))
    consulta = dict(parse_qsl(partes.query))
    consulta["active_tab"] = "procesos"
    ir(page, partes._replace(query=urlencode(consulta)).geturl())
    log(f"Abrí los procesos de {MESES[mes - 1]} {anio}.")


def estado_proceso(page):
    """Estado del proceso de la empresa en la lista del mes ('pagado', 'en revision', ...)."""
    resultado = sondear(page, lambda: (lambda r: r if r.get("hallado") else None)(
        page.evaluate(JS_PROCESO, normal(BUK_PROCESO))), 15)
    if not resultado:
        raise Detenido(f"no encontré el proceso «{BUK_PROCESO}» en la lista de procesos del mes")
    return resultado["estado"]


def tarjeta_contabilidad(page, segundos=15):
    resultado = sondear(page, lambda: (lambda r: r if r.get("hallada") else None)(
        page.evaluate(JS_TARJETA, "contabilidad")), segundos)
    if not resultado:
        raise Detenido("no encontré la tarjeta Contabilidad en Proceso general")
    return resultado["estado"]


def opcion_menu(page, texto):
    """Abre el menú ⋮ de la tarjeta Contabilidad y hace clic en la opción."""
    tarjeta_contabilidad(page)
    page.locator('[data-buk-robot="menu"]').first.click(timeout=15000)
    if not sondear(page, lambda: page.evaluate(JS_OPCION, texto), 8):
        raise Detenido(f"el menú de Contabilidad no muestra «{texto.capitalize()}»")
    page.locator('[data-buk-robot="opcion"]').first.click(timeout=15000)


def regenerar(page):
    """Regenera la contabilidad del mes y espera a que la tarjeta diga 'Actualizado'."""
    def responder(dialogo):  # el confirm() que abre el clic en Regenerar
        try:
            if dialogo.type in ("confirm", "alert"):
                dialogo.accept()
            else:
                dialogo.dismiss()
        except Exception:  # noqa: BLE001
            pass

    page.on("dialog", responder)
    try:
        opcion_menu(page, "regenerar")
        page.wait_for_timeout(1500)
        if page.evaluate(JS_CONFIRMAR):
            log("Confirmé la regeneración.")
    finally:
        page.remove_listener("dialog", responder)
    for _ in range(30):  # hasta 5 minutos
        page.wait_for_timeout(10000)
        page.reload(wait_until="domcontentloaded")
        esperar_red(page)
        cerrar_avisos(page)
        try:
            if tarjeta_contabilidad(page, segundos=5).startswith("actualizado"):
                log("Contabilidad regenerada.")
                return
        except Detenido:
            continue
    raise Detenido("BUK no terminó de regenerar la contabilidad en 5 minutos")


def descargar(page, descargas):
    """Contabilidad → ⋮ → Descargar. Devuelve (bytes, nombre) del archivo."""
    descargas.clear()
    opcion_menu(page, "descargar")
    descarga = esperar_descarga(page, descargas, 120)
    if not descarga:
        raise Detenido("BUK no bajó el archivo de Contabilidad")
    carpeta = tempfile.mkdtemp(prefix="buk_")
    try:
        ruta = pathlib.Path(carpeta) / "descarga"
        descarga.save_as(str(ruta))
        return ruta.read_bytes(), descarga.suggested_filename or "descarga"
    finally:
        shutil.rmtree(carpeta, ignore_errors=True)


def bajar_centralizacion(anio, mes, odoo):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        opciones = {"headless": True}
        if CHROME:
            opciones["executable_path"] = CHROME
        navegador = p.chromium.launch(**opciones)
        contexto = navegador.new_context(accept_downloads=True, locale="es-CL",
                                         timezone_id="America/Santiago")
        descargas = []

        def anotar(descarga):  # Playwright no acepta list.append como manejador
            descargas.append(descarga)

        contexto.on("page", lambda pagina: pagina.on("download", anotar))  # ventanas nuevas
        page = contexto.new_page()
        page.on("download", anotar)  # si llega dos veces la misma, se usa la primera
        page.set_default_timeout(30000)
        try:
            entrar(page)
            cerrar_avisos(page)
            abrir_periodo(page, anio, mes)
            estado = estado_proceso(page)
            if not estado.startswith("pagado"):
                log(f"El proceso «{BUK_PROCESO}» de {MESES[mes - 1]} {anio} está «{estado or 'sin estado'}»:"
                    " lo bajo cuando esté Pagado.")
                return False
            estado = tarjeta_contabilidad(page)
            if estado.startswith("actualizado"):
                log("Contabilidad dice «Actualizado».")
            else:
                log(f"Contabilidad dice «{estado or 'sin estado'}»: la regenero.")
                regenerar(page)
            datos, nombre = descargar(page, descargas)
            rut = odoo.rut_empresa or nucleo_rut(BUK_RUT_EMPRESA)
            filas = extraer_centralizacion(datos, nombre, anio, mes, rut)
            guardar_filas(filas, anio, mes)
            log(f"Centralización de {MESES[mes - 1]} {anio} lista para cargar en Odoo.")
            return True
        except Detenido as exc:
            log(f"Me detuve: {exc}.")
            captura = None
            try:
                captura = page.screenshot(full_page=False)
            except Exception:  # noqa: BLE001
                pass
            odoo.diagnostico(str(exc), estructura(page, str(exc)), captura)
            return False
        except Exception as exc:  # noqa: BLE001
            log(f"Error inesperado ({type(exc).__name__}).")
            odoo.diagnostico(f"error inesperado {type(exc).__name__}",
                             estructura(page, type(exc).__name__))
            return False
        finally:
            navegador.close()


def main():
    faltan = [n for n, v in (("BUK_URL", BUK_URL), ("BUK_USUARIO", BUK_USUARIO),
                             ("BUK_CLAVE", BUK_CLAVE)) if not v]
    if faltan:
        log(f"Faltan los secretos {', '.join(faltan)}: no bajo la centralización.")
        return
    if not (BUK_URL.startswith("https://")
            or re.match(r"http://(127\.0\.0\.1|localhost)(:\d+)?(/|$)", BUK_URL)):  # pruebas
        log("BUK_URL debe empezar con https://")
        return
    anio, mes = mes_objetivo()
    log(f"Mes a bajar: {MESES[mes - 1]} {anio}.")
    odoo = Odoo()
    if odoo.conectar():
        cargados = odoo.mes_cargado(anio, mes)
        if cargados and not BUK_FORZAR:
            log(f"Odoo ya tiene la remuneración de {MESES[mes - 1]} {anio} "
                f"({cargados} asiento(s)): no entro a BUK.")
            return
        if cargados:
            log("Ese mes ya está en Odoo, pero BUK_FORZAR pide bajarlo igual (Odoo no lo duplicará).")
    bajar_centralizacion(anio, mes, odoo)


if __name__ == "__main__":
    main()
