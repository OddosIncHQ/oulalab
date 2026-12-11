import csv
import os
import sys
from datetime import date
from pathlib import Path
from playwright.sync_api import sync_playwright

# Mostrar logs en vivo en GitHub Actions sin esperar al final del script
sys.stdout.reconfigure(line_buffering=True)

BO_URL = "https://bo.oulalab.com"
BO_EMAIL = os.environ["BO_EMAIL"]
BO_PASSWORD = os.environ["BO_PASSWORD"]
INCLUDE_CATALOG = os.environ.get("INCLUDE_CATALOG", "false").lower() == "true"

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
    ("occasions", "/product-attributes/occasions"),
    ("colors", "/product-attributes/colors"),
    ("garments", "/garments"),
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


def _export_standard_section(page, name, path):
    print(f"Procesando {name} ({path})...")
    page.goto(f"{BO_URL}{path}", wait_until="domcontentloaded", timeout=30000)

    open_btn = page.locator("button:has-text('Exportar CSV')").first
    open_btn.wait_for(state="visible", timeout=15000)
    page.wait_for_timeout(400)
    open_btn.click(timeout=5000)
    page.wait_for_timeout(500)

    _download_from_modal(page, ["Exportar CSV", "Exportar"], name)


def _export_inventory_menu(page):
    """En /inventory abre el menú 'Importar' y descarga 'Exportar stock' y 'Exportar reservas'."""
    print("Procesando /inventory (stock + reservas)...")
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


def run():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            accept_downloads=True,
            viewport={"width": 1440, "height": 900},
        )
        page = context.new_page()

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

        # 2. Inventario + Reservas (menú desplegable 'Importar')
        _export_inventory_menu(page)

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

        print("Exportación finalizada.")
        browser.close()

    if MISSING_COLUMNS:
        # Aviso visible en el resumen de GitHub Actions sin cortar los pasos de MP y SII.
        detail = "; ".join(f"{k}: {', '.join(v)}" for k, v in MISSING_COLUMNS.items())
        print(f"::warning title=Columnas faltantes en exportación BO::{detail}")


if __name__ == "__main__":
    run()
