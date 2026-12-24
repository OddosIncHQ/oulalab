"""Precios Book The Look de BO -> bo_exports/btl-prices-AAAA-MM-DD.csv.

Entra a BO con Playwright (mismos secretos que export_bo_csvs.py), abre /book-the-look/prices
y toma los precios, en este orden:

  1. Las respuestas JSON que la propia pantalla pide a la API (se capturan al cargarla).
  2. Las rutas probables de la API (bo_btl_prices.CANDIDATE_PATHS), con el mismo token.
  3. La tabla que muestra la pantalla (todas sus páginas).

El botón "Exportar CSV" de esa pantalla no sirve: baja los precios vacíos (24-dic-2026).
El log es público (repo público): muestra rutas, conteos y la forma de las respuestas, nunca
montos ni datos de clientas. Termina con código 1 si no obtuvo ningún precio.
"""
import json
import os
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

import bo_btl_prices as P

sys.stdout.reconfigure(line_buffering=True)

BO_URL = "https://bo.oulalab.com"
BO_EMAIL = os.environ["BO_EMAIL"]
BO_PASSWORD = os.environ["BO_PASSWORD"]
INVENTORY_PATH = '/api/v1/ms/catalog/admin/inventory'

OUT_DIR = Path(os.environ.get("BO_EXPORT_DIR", "bo_exports"))
OUT_DIR.mkdir(parents=True, exist_ok=True)
DEBUG_DIR = Path("bo_debug")
DEBUG_DIR.mkdir(parents=True, exist_ok=True)


def _login(page):
    print("Iniciando sesión en BO...")
    page.goto(f"{BO_URL}/login", wait_until="domcontentloaded", timeout=30000)
    page.locator('input[type="email"], input[name="email"]').first.wait_for(state="visible", timeout=15000)
    page.fill('input[type="email"], input[name="email"]', BO_EMAIL)
    page.fill('input[type="password"], input[name="password"]', BO_PASSWORD)
    page.click('button[type="submit"]')
    page.wait_for_url("**/dashboard**", timeout=25000)
    print("  Login OK")


def _variants_index(payload):
    """{variantId: {'sku', 'name', 'garmentId'}} desde el inventario de BO."""
    out = {}
    for item in P.list_items(payload):
        if isinstance(item, dict) and item.get('variantId'):
            out[item['variantId']] = {
                'sku': (item.get('sku') or '').strip(),
                'name': (item.get('garmentName') or item.get('title') or '').strip(),
                'garmentId': item.get('garmentId') or item.get('productId') or '',
            }
    return out


def _table_rows(page):
    """Filas de la tabla visible, recorriendo el botón 'Siguiente' si hay páginas."""
    rows, seen = [], set()
    for _ in range(50):
        data = page.evaluate("""() => {
            const t = document.querySelector('table');
            if (!t) return null;
            const head = [...t.querySelectorAll('thead th')].map(th => th.innerText.trim());
            const body = [...t.querySelectorAll('tbody tr')].map(
                tr => [...tr.querySelectorAll('td')].map(td => td.innerText.trim()));
            return {head, body};
        }""")
        if not data or not data.get('head'):
            break
        for r in P.rows_from_table(data['head'], data['body']):
            if r['SKU'] not in seen:
                seen.add(r['SKU'])
                rows.append(r)
        nxt = page.locator('button:has-text("Siguiente"), button[aria-label*="next" i]').first
        if not nxt.count() or not nxt.is_enabled():
            break
        nxt.click()
        page.wait_for_timeout(1200)
    return rows


def run():
    captured = []   # (ruta, payload) de las respuestas JSON de la pantalla
    auth = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()

        def on_request(request):
            header = request.headers.get("authorization")
            if header and "/api/" in request.url:
                auth["value"] = header

        def on_response(response):
            url = response.url
            if "/api/" not in url or response.request.method != "GET":
                return
            if "price" not in url.lower() and "book-the-look" not in url.lower():
                return
            try:
                captured.append((urlparse(url).path, response.json()))
            except Exception:  # noqa: BLE001 (no era JSON)
                pass

        page.on("request", on_request)
        page.on("response", on_response)
        _login(page)

        print(f"Abriendo {P.PRICES_PAGE}...")
        page.goto(f"{BO_URL}{P.PRICES_PAGE}", wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(4000)
        token = auth.get("value")

        def get(path):
            resp = context.request.get(f"{BO_URL}{path}", headers={"authorization": token}, timeout=60000)
            if not resp.ok:
                raise RuntimeError(f"HTTP {resp.status}")
            return resp.json()

        variants = {}
        if token:
            try:
                variants = _variants_index(get(INVENTORY_PATH))
            except Exception as exc:  # noqa: BLE001
                print(f"  AVISO: inventario no disponible ({exc}); el SKU sale solo de precios.")

        rows, source = [], ''
        # 1. Llamadas de la propia pantalla.
        for path, payload in captured:
            found = P.build_rows(P.list_items(payload), variants)
            print(f"  API de la pantalla {path}: {len(found)} ítems, {len(P.priced(found))} con precio")
            print(f"    forma: {P.describe_shape(payload)[:600]}")
            if len(P.priced(found)) > len(P.priced(rows)):
                rows, source = found, path
        # 2. Rutas probables.
        if not P.priced(rows) and token:
            for path in P.CANDIDATE_PATHS:
                try:
                    payload = get(path)
                except Exception as exc:  # noqa: BLE001
                    print(f"  {path}: {exc}")
                    continue
                found = P.build_rows(P.list_items(payload), variants)
                print(f"  {path}: {len(found)} ítems, {len(P.priced(found))} con precio")
                print(f"    forma: {P.describe_shape(payload)[:600]}")
                if P.priced(found):
                    rows, source = found, path
                    break
        # 3. Tabla de la pantalla.
        if not P.priced(rows):
            found = _table_rows(page)
            print(f"  Tabla de la pantalla: {len(found)} filas, {len(P.priced(found))} con precio")
            if P.priced(found):
                rows, source = found, 'tabla'
        if not P.priced(rows):
            page.screenshot(path=str(DEBUG_DIR / "btl_prices.png"), full_page=True)
            (DEBUG_DIR / "btl_prices_rutas.json").write_text(
                json.dumps([path for path, _ in captured], indent=1), encoding="utf-8")
        browser.close()

    priced = P.priced(rows)
    if not priced:
        print("::error title=Precios BTL::No se obtuvo ningún precio de BO (ver forma de las respuestas).")
        sys.exit(1)
    dest = OUT_DIR / f"btl-prices-{date.today().isoformat()}.csv"
    P.write_csv(dest, rows)
    print(f"OK -> {dest} desde {source}: {len(rows)} filas, {len(priced)} con precio, "
          f"{sum(1 for r in priced if r['Suscriptora'] and r['Público general'])} con ambas tarifas.")


if __name__ == "__main__":
    run()
