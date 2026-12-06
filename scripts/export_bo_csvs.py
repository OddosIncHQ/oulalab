import os
from datetime import date
from pathlib import Path
from playwright.sync_api import sync_playwright

BO_URL = "https://bo.oulalab.com"
BO_EMAIL = os.environ["BO_EMAIL"]
BO_PASSWORD = os.environ["BO_PASSWORD"]

OUT_DIR = Path("bo_exports")
OUT_DIR.mkdir(parents=True, exist_ok=True)
DEBUG_DIR = Path("bo_debug")
DEBUG_DIR.mkdir(parents=True, exist_ok=True)

# Rutas del BO (ajusta si alguna URL exacta en tu navegador es distinta)
SECTIONS = [
    ("inventory", "/inventory"),
    ("customers", "/customers"),
    ("subscriptions", "/subscriptions"),
    ("payments", "/payments"),
    ("rentals", "/rentals"),
    ("orders", "/orders"),
    ("inventory_reservations", "/inventory-reservations"),
    ("return_orders", "/return-orders"),
]


def run():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(accept_downloads=True, viewport={"width": 1440, "height": 900})
        page = context.new_page()

        # 1. Iniciar sesión en BO
        print("Iniciando sesión en BO...")
        page.goto(f"{BO_URL}/login", wait_until="networkidle", timeout=30000)
        page.fill('input[type="email"], input[name="email"]', BO_EMAIL)
        page.fill('input[type="password"], input[name="password"]', BO_PASSWORD)
        page.click('button[type="submit"]')
        page.wait_for_load_state("networkidle", timeout=30000)
        page.wait_for_timeout(2000)

        # 2. Descargar cada CSV
        for name, path in SECTIONS:
            try:
                print(f"Procesando {name} ({path})...")
                page.goto(f"{BO_URL}{path}", wait_until="networkidle", timeout=30000)
                page.wait_for_timeout(1500)

                export_btn = page.locator(
                    "button:has-text('Exportar'), button:has-text('CSV'), a:has-text('Exportar')"
                ).first
                export_btn.wait_for(state="visible", timeout=15000)

                with page.expect_download(timeout=30000) as dl_info:
                    export_btn.click()

                download = dl_info.value
                filename = download.suggested_filename or f"{name}-{date.today().isoformat()}.csv"
                dest = OUT_DIR / filename
                download.save_as(dest)
                print(f"  OK -> {dest}")
            except Exception as exc:
                print(f"  ERROR en {name}: {exc}")
                page.screenshot(path=str(DEBUG_DIR / f"error_{name}.png"))

        browser.close()


if __name__ == "__main__":
    run()
