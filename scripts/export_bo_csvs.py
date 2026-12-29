import csv
import os
import sys
from datetime import date
from pathlib import Path
from playwright.sync_api import sync_playwright

import bo_atributos as atrib
import bo_btl_bookings as btl

# Mostrar logs en vivo en GitHub Actions sin esperar al final del script
sys.stdout.reconfigure(line_buffering=True)

BO_URL = "https://bo.oulalab.com"
BO_EMAIL = os.environ["BO_EMAIL"]
BO_PASSWORD = os.environ["BO_PASSWORD"]
INCLUDE_CATALOG = os.environ.get("INCLUDE_CATALOG", "false").lower() == "true"
# liviana (cargas de mediodía y tarde): sin stock de inventario, que es la comparación
# diaria de stock BO vs Odoo; las reservas de inventario sí se exportan.
LIGHT_MODE = os.environ.get("BO_EXPORT_MODE", "completa").strip().lower() == "liviana"

OUT_DIR = Path("bo_exports")
OUT_DIR.mkdir(parents=True, exist_ok=True)
DEBUG_DIR = Path("bo_debug")
DEBUG_DIR.mkdir(parents=True, exist_ok=True)

DAILY_STANDARD_SECTIONS = [
    ("customers", "/customers"),
    ("leads", "/leads"),
    ("appointments", "/appointments"),
    ("subscriptions", "/subscriptions"),
    ("payments", "/payments"),
    ("rentals", "/rentals"),
    ("orders", "/orders"),
    ("return_orders", "/return-orders"),
]

CATALOG_SECTIONS = [
    ("plans", "/plans"),
    ("categories", "/categories"),
    ("brands", "/brands"),
    ("garments", "/garments"),
]

# Secciones de atributos: el modal «Exportar CSV» las devuelve sin nombres (filas vacías), así
# que se leen de la API que la propia app de BO pide al abrir la página, con el token de sesión
# (mismo patrón que las reservas BTL). Así traen nombre e ID de forma fiable.
ATTRIBUTE_SECTIONS = [
    ("occasions", "/product-attributes/occasions", "occasion"),
    ("colors", "/product-attributes/colors", "color"),
    ("size-guides", "/product-attributes/size-guides", "guide"),
]


def _enable_all_toggles_in_modal(page):
    """Activa TODOS los switches apagados del modal de exportación, incluidos
    los que quedan bajo el borde visible (p. ej. la sección "INTEGRACIÓN Y
    METADATOS", donde está "Arriendo vinculado").

    Hubo dos bugs: (1) iterar ``loc.nth(i)`` sobre un selector dinámico se
    saltaba un switch por medio al achicarse la lista en cada clic; (2) solo se
    activaban los switches del viewport inicial, porque no se hacía scroll hacia
    los de más abajo -> el export de pedidos salía sin "Arriendo vinculado",
    "Cantidades por ítem", etc.

    Solución: tomar un SNAPSHOT de todos los switches apagados como element
    handles (referencias estables que no se invalidan al cambiar aria-checked) y
    hacer scroll_into_view antes de cada clic. Se repite en pasadas hasta que no
    quede ninguno apagado (por si el layout se reacomoda al activar columnas).
    """
    page.wait_for_timeout(400)
    combined = ", ".join([
        '[role="dialog"] [role="switch"][aria-checked="false"]',
        '[role="dialog"] input[type="checkbox"]:not(:checked)',
        '.fixed [role="switch"][aria-checked="false"]',
        '.fixed input[type="checkbox"]:not(:checked)',
    ])
    toggled = 0
    for _ in range(6):  # varias pasadas; corta apenas no quede ninguno apagado
        handles = page.query_selector_all(combined)
        if not handles:
            break
        progressed = False
        for h in handles:
            try:
                h.scroll_into_view_if_needed(timeout=1500)
                h.click(force=True, timeout=2000)
                toggled += 1
                progressed = True
                page.wait_for_timeout(40)
            except Exception:
                continue  # stale/cubierto: se reintenta en la próxima pasada
        if not progressed:
            break
    remaining = len(page.query_selector_all(combined))
    if remaining:
        print(f"    AVISO: quedaron {remaining} switches sin activar en el modal.")
    if toggled:
        print(f"    Activados {toggled} switches de columnas.")


# Columnas que Odoo necesita en cada archivo (el sync de arriendos depende de ellas).
REQUIRED_COLUMNS = {
    "rentals": [
        "ID", "Email", "Estado", "Prendas", "Fecha del arriendo", "Devolución estimada", "Fecha de alta",
    ],
    "orders": [
        "Código del pedido", "Email del cliente", "Estado", "Estado de despacho", "Canal",
        "Fecha de creación", "Arriendo vinculado", "Estado del arriendo vinculado",
        "Estado vínculo pedido–arriendo", "SKUs de ítems", "Nombres de ítems", "Cantidades por ítem",
    ],
}
MISSING_COLUMNS = {}


def _check_required_columns(name, path):
    """Avisa (y registra) si el CSV descargado no trae las columnas que usa Odoo."""
    required = REQUIRED_COLUMNS.get(name)
    if not required:
        return
    try:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            header = next(csv.reader(fh), [])
    except Exception as exc:
        print(f"    AVISO: no se pudo leer el encabezado de {path}: {exc}")
        return
    present = {h.strip().lower() for h in header}
    missing = [col for col in required if col.lower() not in present]
    if missing:
        MISSING_COLUMNS[name] = missing
        print(f"    AVISO: {name} sin columnas requeridas por Odoo: {', '.join(missing)}")
    else:
        print(f"    Columnas requeridas OK ({len(required)}).")


def _download_from_modal(page, confirm_labels, fallback_name):
    """Activa columnas en el modal y hace clic en el botón rosado de confirmación."""
    _enable_all_toggles_in_modal(page)
    page.wait_for_timeout(300)

    selector = ", ".join(f"button:has-text('{lbl}')" for lbl in confirm_labels)
    confirm_btn = page.locator(selector).last
    confirm_btn.wait_for(state="visible", timeout=10000)

    with page.expect_download(timeout=30000) as dl_info:
        confirm_btn.click(timeout=5000)

    download = dl_info.value
    filename = download.suggested_filename or f"{fallback_name}-{date.today().isoformat()}.csv"
    dest = OUT_DIR / filename
    download.save_as(dest)
    print(f"  OK -> {dest}")
    _check_required_columns(fallback_name, dest)


def _export_attribute_via_api(page, name, path, match):
    """Exporta una sección de atributos leyendo la respuesta de la API que la app de BO pide
    sola al abrir la página (no el modal de CSV, que para estas secciones viene sin nombres)."""
    print(f"Procesando {name} ({path}) via API...")
    capturado = {}
    vistos = []

    def _grab(response):
        try:
            if response.request.method != "GET" or "/api/" not in response.url.lower():
                return
            vistos.append(response.url)
            if match in response.url.lower() and response.ok:
                if "json" in (response.headers or {}).get("content-type", "").lower():
                    data = response.json()
                    if atrib.flatten_payload(data):
                        capturado["url"] = response.url
                        capturado["data"] = data
        except Exception:
            pass

    page.on("response", _grab)
    try:
        page.goto(f"{BO_URL}{path}", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3500)  # deja que la app haga sus XHR de datos
    finally:
        page.remove_listener("response", _grab)

    if "data" not in capturado:
        # Pista para afinar el filtro: qué endpoints de la API vio en esta página.
        candidatos = sorted({u.split("?")[0] for u in vistos})
        print("    API vistas en la pagina: " + (", ".join(candidatos) or "ninguna"))
        raise RuntimeError(f"no se capturo la API de {name} (ajustar el filtro '{match}')")
    rows = atrib.flatten_payload(capturado["data"])
    dest = OUT_DIR / f"{name}-{date.today().isoformat()}.csv"
    atrib.write_rows_csv(dest, rows)
    con_nombre = sum(1 for r in rows if any(str(r.get(k) or "").strip() for k in r if "nam" in k.lower() or "nombre" in k.lower()))
    print(f"  OK -> {dest} ({len(rows)} filas, {con_nombre} con nombre; API {capturado['url']})")


def _export_standard_section(page, name, path):
    print(f"Procesando {name} ({path})...")
    page.goto(f"{BO_URL}{path}", wait_until="domcontentloaded", timeout=30000)

    open_btn = page.locator("button:has-text('Exportar CSV')").first
    open_btn.wait_for(state="visible", timeout=15000)
    page.wait_for_timeout(400)
    open_btn.click(timeout=5000)
    page.wait_for_timeout(500)

    _download_from_modal(page, ["Exportar CSV", "Exportar"], name)


def _export_inventory_menu(page, include_stock=True):
    """En /inventory abre el menú 'Importar' y descarga 'Exportar stock' y 'Exportar reservas'."""
    print(f"Procesando /inventory ({'stock + reservas' if include_stock else 'solo reservas'})...")
    try:
        page.goto(f"{BO_URL}/inventory", wait_until="domcontentloaded", timeout=30000)
        dropdown_btn = page.locator("button:has-text('Importar')").first
        dropdown_btn.wait_for(state="visible", timeout=15000)
        page.wait_for_timeout(400)
    except Exception as exc:
        print(f"  ERROR cargando /inventory: {exc}")
        page.screenshot(path=str(DEBUG_DIR / "error_inventory_load.png"))
        return

    for key, menu_text, confirm_labels in [
        ("inventory", "Exportar stock", ["Exportar stock", "Exportar CSV"]),
        ("inventory_reservations", "Exportar reservas", ["Exportar reservas", "Exportar CSV"]),
    ]:
        if key == "inventory" and not include_stock:
            continue
        try:
            print(f"  -> {menu_text}...")
            dropdown_btn = page.locator("button:has-text('Importar')").first
            dropdown_btn.wait_for(state="visible", timeout=10000)
            dropdown_btn.click(timeout=5000)
            page.wait_for_timeout(400)

            menu_item = page.locator(
                f"button:has-text('{menu_text}'), [role='menuitem']:has-text('{menu_text}')"
            ).first
            menu_item.wait_for(state="visible", timeout=10000)
            menu_item.click(timeout=5000)
            page.wait_for_timeout(500)

            _download_from_modal(page, confirm_labels, key)
            page.wait_for_timeout(600)
        except Exception as exc:
            print(f"  ERROR en {key}: {exc}")
            page.screenshot(path=str(DEBUG_DIR / f"error_{key}.png"))
            page.keyboard.press("Escape")
            page.wait_for_timeout(400)


def _export_btl_bookings(context, page, auth):
    """Reservas Book The Look desde la API de BO (ver scripts/bo_btl_bookings.py).

    Usa la misma sesión del navegador: el token que la app de BO manda en sus propias
    llamadas a la API (header Authorization), capturado en ``auth``.
    """
    print("Procesando Book The Look (reservas BTL vía API)...")
    if not auth.get("value"):
        page.goto(f"{BO_URL}/book-the-look/bookings", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(5000)
    token = auth.get("value")
    if not token:
        print("  ERROR: no se obtuvo la sesión de la API de BO; reservas BTL no exportadas.")
        return

    def get(path):
        resp = context.request.get(f"{BO_URL}{path}", headers={"authorization": token}, timeout=60000)
        if not resp.ok:
            raise RuntimeError(f"{path} -> HTTP {resp.status}")
        return resp.json()

    bookings = btl.list_items(get(btl.BOOKINGS_PATH))
    variants = btl.variants_index(get(btl.INVENTORY_PATH))
    profiles = btl.profiles_index(get(btl.PROFILES_PATH))
    for pid in btl.missing_profile_ids(bookings, profiles):
        try:
            profiles[pid] = get(f"{btl.PROFILES_PATH}/{pid}")
        except Exception as exc:  # noqa: BLE001 (la reserva sale igual, sin email)
            print(f"  AVISO: perfil {pid[:8]} no disponible: {exc}")
    rows = btl.build_rows(bookings, profiles, variants)
    dest = OUT_DIR / f"btl-bookings-{date.today().isoformat()}.csv"
    btl.write_csv(dest, rows)
    print(
        f"  OK -> {dest} ({len(rows)} reservas; sin SKU: {sum(1 for r in rows if not r['SKU'])}; "
        f"sin email: {sum(1 for r in rows if not r['Email'])})"
    )


def run():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            accept_downloads=True,
            viewport={"width": 1440, "height": 900},
        )
        page = context.new_page()

        # Token que la app de BO manda a su API (para leer las reservas BTL).
        auth = {}

        def _remember_auth(request):
            header = request.headers.get("authorization")
            if header and "/api/" in request.url:
                auth["value"] = header

        page.on("request", _remember_auth)

        # 1. Login en BO
        print("Iniciando sesión en BO...")
        page.goto(f"{BO_URL}/login", wait_until="domcontentloaded", timeout=30000)
        page.locator('input[type="email"], input[name="email"]').first.wait_for(state="visible", timeout=15000)
        page.fill('input[type="email"], input[name="email"]', BO_EMAIL)
        page.fill('input[type="password"], input[name="password"]', BO_PASSWORD)
        page.click('button[type="submit"]')
        page.wait_for_url("**/dashboard**", timeout=25000)
        page.wait_for_timeout(1000)
        print("  Login OK ->", page.url)

        # 2. Inventario + Reservas (menú desplegable 'Importar'); la liviana, solo reservas
        print(f"Modo de exportación: {'liviana' if LIGHT_MODE else 'completa'}")
        _export_inventory_menu(page, include_stock=not LIGHT_MODE)

        # 3. Secciones diarias estándar
        sections = list(DAILY_STANDARD_SECTIONS)
        if INCLUDE_CATALOG:
            sections.extend(CATALOG_SECTIONS)

        for name, path in sections:
            try:
                _export_standard_section(page, name, path)
            except Exception as exc:
                print(f"  ERROR en {name}: {exc}")
                page.screenshot(path=str(DEBUG_DIR / f"error_{name}.png"))

        # 3b. Atributos (colores, ocasiones) por API: el modal los da sin nombres.
        if INCLUDE_CATALOG:
            for name, path, match in ATTRIBUTE_SECTIONS:
                try:
                    _export_attribute_via_api(page, name, path, match)
                except Exception as exc:
                    print(f"  ERROR en {name}: {exc}")
                    page.screenshot(path=str(DEBUG_DIR / f"error_{name}.png"))

        # 4. Reservas Book The Look (no vienen en ninguna exportación de BO)
        try:
            _export_btl_bookings(context, page, auth)
        except Exception as exc:
            print(f"  ERROR en reservas BTL: {exc}")
            page.screenshot(path=str(DEBUG_DIR / "error_btl_bookings.png"))

        print("Exportación finalizada.")
        browser.close()

    if MISSING_COLUMNS:
        # Aviso visible en el resumen de GitHub Actions sin cortar los pasos de MP y SII.
        detail = "; ".join(f"{k}: {', '.join(v)}" for k, v in MISSING_COLUMNS.items())
        print(f"::warning title=Columnas faltantes en exportación BO::{detail}")


if __name__ == "__main__":
    run()
