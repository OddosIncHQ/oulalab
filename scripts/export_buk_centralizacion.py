#!/usr/bin/env python3
"""Robot de BUK: baja la Centralización Contable del mes cerrado para la Carga Diaria Contable.

El plan de BUK de OulaLab no trae API, así que este robot entra a BUK con un usuario propio
(secretos BUK_URL, BUK_USUARIO y BUK_CLAVE) y baja el Excel de la centralización.

Reglas:
- Primero pregunta a Odoo si el mes ya está cargado en el diario de Remuneraciones. Si está,
  no entra a BUK.
- Si BUK pide un código de verificación o un captcha, o el usuario entra con Google o
  Microsoft, se detiene y lo avisa. No intenta saltarlos.
- Solo hace clic en enlaces y botones de navegación o descarga. Nunca en los que procesan,
  cierran, envían, aprueban o borran algo.
- El Excel queda en buk_privado/, fuera de los artefactos (el repo es público), y lo carga
  scripts/import_to_odoo.py en borrador. Nunca imprime datos del archivo ni de la página.
- Si algo falla, la estructura de la página y una captura van al chatter del diario de
  Remuneraciones en Odoo, nunca a GitHub.

Variables:
  BUK_URL, BUK_USUARIO, BUK_CLAVE   secretos; sin ellos no hace nada.
  BUK_MES      'AAAA-MM' para bajar otro mes (por defecto, el mes anterior en Chile).
  BUK_FORZAR   '1' para bajar aunque el mes ya esté en Odoo (prueba: Odoo no lo duplica).
  BUK_PASOS    clics para llegar a la descarga, separados por '>'; '{mes}' es el mes.
               Ejemplo: 'Remuneraciones > Panel de Control > {mes} > Contabilidad'.
  ODOO_URL, ODOO_DB, ODOO_LOGIN, ODOO_API_KEY, ODOO_UID   para la revisión y el diagnóstico.
"""
import base64
import calendar
import datetime
import json
import os
import pathlib
import re
import socket
import sys
import time
import unicodedata
import xmlrpc.client
from zoneinfo import ZoneInfo

BUK_URL = os.environ.get("BUK_URL", "").strip().rstrip("/")
BUK_USUARIO = os.environ.get("BUK_USUARIO", "").strip()
BUK_CLAVE = os.environ.get("BUK_CLAVE", "")
BUK_MES = os.environ.get("BUK_MES", "").strip()
BUK_FORZAR = os.environ.get("BUK_FORZAR", "").strip().lower() in ("1", "true", "si", "sí", "yes")
BUK_PASOS = os.environ.get("BUK_PASOS", "").strip()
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
    r"\b(cerrar|reabrir|procesar|reprocesar|enviar|eliminar|borrar|aprobar|rechazar|pagar|"
    r"firmar|anular|confirmar|publicar|guardar|desactivar|finiquit\w*|recalcular|importar|"
    r"subir)\b")
# Sin BUK_PASOS: textos que llevan a la centralización (navegación o descarga).
NAVEGACION = ("panel de control", "remuneraciones", "procesos", "archivos", "reportes",
              "descargas")
DESCARGA = ("centralizacion contable", "archivo de contabilidad", "contabilidad",
            "centralizacion", "descargar excel", "excel")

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
            datos = self.call("res.company", "read", [compania], fields=["buk_salary_journal_id"])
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
def revisar_excel(ruta, anio, mes):
    """(True, '') si es la Centralización Contable de ese mes; si no, (False, motivo)."""
    try:
        import openpyxl
        libro = openpyxl.load_workbook(ruta, read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        return False, f"no es un Excel legible ({type(exc).__name__})"
    try:
        periodos = set()
        for fila in libro.active.iter_rows(min_row=1, max_row=25, values_only=True):
            celdas = [str(v).strip() for v in fila if v not in (None, "")]
            if all(h in [c.upper() for c in celdas] for h in ENCABEZADOS):
                if periodos and (anio, mes) not in periodos:
                    return False, "es la centralización de otro mes"
                return True, ""
            for celda in celdas:
                if normal(celda).startswith("periodo"):
                    periodos |= periodos_en_texto(celda)
        return False, "no tiene los encabezados de la Centralización Contable"
    finally:
        libro.close()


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


def elegir_mes_en_selects(page, anio, mes):
    """Si la página tiene un selector con el mes, lo elige. True si cambió algo."""
    variantes = textos_mes(anio, mes)
    for select in page.locator("select:visible").all()[:10]:
        try:
            opciones = select.locator("option").all_inner_texts()
        except Exception:  # noqa: BLE001
            continue
        for texto in opciones:
            if normal(texto) in variantes or periodos_en_texto(texto) == {(anio, mes)}:
                select.select_option(label=texto)
                page.wait_for_timeout(1000)  # el cambio puede recargar la página
                try:
                    page.wait_for_load_state("networkidle", timeout=20000)
                except Exception:  # noqa: BLE001
                    pass
                log("Mes elegido en el selector de periodo.")
                return True
    return False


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


def guardar(descarga, anio, mes):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ruta = OUT_DIR / f"Centralizacion_Contable_BUK_{anio}-{mes:02d}.xlsx"
    descarga.save_as(str(ruta))
    return ruta


def seguir_pasos(page, descargas, anio, mes):
    """Hace los clics de BUK_PASOS; el último debería bajar el archivo."""
    pasos = [p.strip() for p in BUK_PASOS.split(">") if p.strip()]
    for i, paso in enumerate(pasos, 1):
        if "{mes}" in paso:
            if elegir_mes_en_selects(page, anio, mes):
                continue
            patrones = [normal(paso.replace("{mes}", t)) for t in textos_mes(anio, mes)]
        else:
            patrones = [normal(paso)]
        elemento = buscar(page, patrones)
        if not elemento:
            raise Detenido(f"no encontré «{paso}» (paso {i} de {len(pasos)})")
        log(f"Paso {i}/{len(pasos)}: «{paso}».")
        clic(page, elemento)
        if esperar_descarga(page, descargas, 3 if i < len(pasos) else 60):
            return
    raise Detenido("hice todos los pasos y BUK no bajó ningún archivo")


def buscar_sin_pasos(page, descargas, anio, mes):
    """Sin BUK_PASOS: navega por textos conocidos hasta una descarga de la centralización."""
    visitados = set()
    for _ in range(4):
        elegir_mes_en_selects(page, anio, mes)
        elemento = buscar(page, DESCARGA, segundos=4)
        if elemento and elemento["texto"] not in visitados:
            visitados.add(elemento["texto"])
            log(f"Probando «{elemento['texto'][:40]}».")
            clic(page, elemento)
            if esperar_descarga(page, descargas, 20):
                return
            continue
        elemento = buscar(page, [n for n in NAVEGACION if n not in visitados], segundos=4)
        if not elemento:
            break
        visitados.add(normal(elemento["texto"]))
        log(f"Navegando a «{elemento['texto'][:40]}».")
        clic(page, elemento)
    raise Detenido("no encontré la descarga de la Centralización Contable (falta BUK_PASOS)")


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
            if BUK_PASOS:
                seguir_pasos(page, descargas, anio, mes)
            else:
                buscar_sin_pasos(page, descargas, anio, mes)
            ruta = guardar(descargas[0], anio, mes)
            ok, motivo = revisar_excel(ruta, anio, mes)
            if not ok:
                ruta.unlink(missing_ok=True)
                raise Detenido(f"el archivo que bajó BUK {motivo}")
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
