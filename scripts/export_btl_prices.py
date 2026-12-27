"""Precios Book The Look de BO -> bo_exports/btl-prices-AAAA-MM-DD.csv.

Entra a BO con Playwright (mismos secretos que export_bo_csvs.py), abre /book-the-look/prices
y toma los precios, en este orden:

  1. Las respuestas JSON que la propia pantalla pide a la API (se capturan al cargarla).
  2. Las rutas probables de la API (bo_btl_prices.CANDIDATE_PATHS), con el mismo token.
  3. La tabla que muestra la pantalla (todas sus páginas).
  4. Las listas de precios de BO (/price-lists): btl_subscriber y btl_public activas.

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

from playwright.sync_api import TimeoutError as PlaywrightTimeout, sync_playwright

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


def _open_screen(page, path, label, wait_for=None, settle_ms=4000):
    """Abre una pantalla de BO sin exigir que la red quede en silencio.

    BO mantiene pedidos abiertos y el estado "networkidle" puede no llegar nunca: con
    wait_until="networkidle" las corridas del 25 al 27-dic-2026 terminaron en TimeoutError a
    los 60 s, antes de leer nada. Igual que export_bo_csvs.py, se entra con "domcontentloaded".
    Después la pantalla tiene un plazo para mostrar su tabla y para dejar de pedir datos; si
    no alcanza, se sigue con lo que la API ya respondió (on_response lo captura igual) y con
    las demás fuentes de run()."""
    page.goto(f"{BO_URL}{path}", wait_until="domcontentloaded", timeout=60000)
    if wait_for:
        try:
            page.locator(wait_for).first.wait_for(state="visible", timeout=30000)
        except PlaywrightTimeout:
            print(f"  {label}: la tabla no apareció en 30 s; se sigue con la API.")
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except PlaywrightTimeout:
        print(f"  {label}: la pantalla sigue pidiendo datos; se continúa con lo ya recibido.")
    page.wait_for_timeout(settle_ms)


def _variants_index(payload):
    """{variantId: {'sku', 'name', 'garmentId'}} desde el inventario de BO."""
    out = {}
    for item in P.list_items(payload):
        if isinstance(item, dict) and item.get('variantId'):
            out[item['variantId']] = {
                'sku': (item.get('sku') or '').strip(),
                'name': (item.get('garmentName') or item.get('title') or '').strip(),
                'garmentId': item.get('garmentId') or item.get('productId') or '',
                'stock': next((item[k] for k in ('stocked', 'stock', 'Stock', 'totalStock')
                               if item.get(k) not in (None, '')), ''),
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


PRICE_LIST_API = [
    '/api/v1/ms/catalog/admin/price-lists',
    '/api/v1/ms/pricing/admin/price-lists',
    '/api/v1/ms/rental/admin/price-lists',
]


def _price_list_rows(page, captured, get, variants):
    """Filas desde /price-lists: abre la lista y el detalle de cada lista BTL activa, y toma
    las respuestas de la API que esas pantallas piden (o las rutas probables con el token)."""
    start = len(captured)
    _open_screen(page, P.PRICE_LISTS_PAGE, P.PRICE_LISTS_PAGE, settle_ms=3000)
    lists = []
    for path, payload in captured[start:]:
        lists += [x for x in P.list_items(payload) if isinstance(x, dict) and x.get('id') and x.get('name')]
        print(f"    {path}: forma {P.describe_shape(payload)[:400]}")
    if not lists and get:
        for path in PRICE_LIST_API:
            try:
                payload = get(path)
            except Exception as exc:  # noqa: BLE001
                print(f"    {path}: {exc}")
                continue
            lists = [x for x in P.list_items(payload) if isinstance(x, dict) and x.get('id')]
            print(f"    {path}: {len(lists)} listas; forma {P.describe_shape(payload)[:400]}")
            if lists:
                break
    pairs = []
    for pl in lists:
        role = P.price_list_role(pl)
        print(f"    Lista {pl.get('name')}: {role or 'no se usa'}")
        if not role:
            continue
        items = [x for x in pl.get('items') or pl.get('prices') or pl.get('variants') or [] if isinstance(x, dict)]
        if not items:
            mark = len(captured)
            _open_screen(page, f"{P.PRICE_LISTS_PAGE}/{pl['id']}", f"{P.PRICE_LISTS_PAGE}/<id>", settle_ms=3000)
            for path, payload in captured[mark:]:
                found = [x for x in P.list_items(payload) if isinstance(x, dict)]
                if any(P.list_item_amount(x) for x in found):
                    items = found
                    print(f"      {path}: {len(found)} ítems; forma {P.describe_shape(payload)[:400]}")
                    break
        if not items and get:
            for base in PRICE_LIST_API:
                for suffix in ('', '/items', '/prices', '/variants'):
                    try:
                        payload = get(f"{base}/{pl['id']}{suffix}")
                    except Exception:  # noqa: BLE001
                        continue
                    found = [x for x in P.list_items(payload) if isinstance(x, dict)]
                    if any(P.list_item_amount(x) for x in found):
                        items = found
                        print(f"      {base}/<id>{suffix}: {len(found)} ítems")
                        break
                if items:
                    break
        pairs.append((pl, items))
    return P.rows_from_price_lists(pairs, variants)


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
            if not any(w in url.lower() for w in ("price", "book-the-look", "pricing")):
                return
            try:
                captured.append((urlparse(url).path, response.json()))
            except Exception:  # noqa: BLE001 (no era JSON)
                pass

        page.on("request", on_request)
        page.on("response", on_response)
        _login(page)

        print(f"Abriendo {P.PRICES_PAGE}...")
        _open_screen(page, P.PRICES_PAGE, P.PRICES_PAGE, wait_for="table tbody tr")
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
        # 4. Listas de precios (/price-lists y el detalle de cada lista BTL activa).
        if not P.priced(rows):
            found = _price_list_rows(page, captured, get if token else None, variants)
            print(f"  Listas de precios: {len(found)} variantes, {len(P.priced(found))} con precio")
            if P.priced(found):
                rows, source = found, 'listas de precios'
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
