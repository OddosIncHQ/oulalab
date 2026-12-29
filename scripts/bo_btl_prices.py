"""Precios Book The Look (BTL) de BO -> btl-prices-AAAA-MM-DD.csv para Odoo.

El botón "Exportar CSV" de /book-the-look/prices baja el SKU con Suscriptora, Público general
y Diferencia vacíos (revisado el 24-dic-2026, igual que pasaba con /book-the-look/bookings).
Por eso el export (scripts/export_btl_prices.py) lee los precios de la API que usa esa misma
pantalla y, si no los encuentra ahí, de la tabla que la pantalla muestra.

La forma exacta de la respuesta de la API no está documentada: este módulo reconoce los
nombres de campo habituales (sku, variantId, garmentId y montos de suscriptora y público) y,
si no los reconoce, no inventa precios: deja la fila sin precio y el log muestra la forma de
la respuesta (solo nombres de campo, nunca valores) para ajustar los nombres.

Este módulo solo arma las filas, sin red ni Playwright, para poder probarlo sin BO.
Los montos de BO son en CLP con IVA incluido.
"""
import csv
import re
import unicodedata

PRICES_PAGE = '/book-the-look/prices'

# Rutas probables de la API de la pantalla de precios. La primera que responda con precios
# gana; las llamadas que la propia pantalla hace se capturan antes (ver export_btl_prices.py).
CANDIDATE_PATHS = [
    '/api/v1/ms/rental/admin/book-the-look/prices',
    '/api/v1/ms/rental/admin/book-the-look/pricing',
    '/api/v1/ms/rental/admin/book-the-look/price-tiers',
    '/api/v1/ms/rental/admin/book-the-look/garments',
    '/api/v1/ms/catalog/admin/book-the-look/prices',
]

COLUMNS = ['SKU', 'ID prenda BO', 'ID de variante', 'Prenda', 'Suscriptora', 'Público general',
           'Diferencia', 'Stock BO']

_SKU_KEYS = ('sku', 'variantsku', 'skucode', 'code')
_VARIANT_KEYS = ('variantid', 'productvariantid')
_GARMENT_KEYS = ('garmentid', 'productid', 'garment_id')
_NAME_KEYS = ('garmentname', 'productname', 'name', 'title')
# Montos: el nombre del campo dice la tarifa. 'member' y 'discount' cuentan como suscriptora.
_SUB_RE = re.compile(r'(subscri|suscri|member|discount)')
_PUB_RE = re.compile(r'(public|publico|regular|general|standard|full|base|nonsub|guest)')
_AMOUNT_RE = re.compile(r'(price|amount|precio|monto|clp|value|valor)')
# Tarifas dentro de una lista [{tier|type|name: 'subscriber', amount: ...}].
_TIER_KEYS = ('tier', 'pricetier', 'type', 'name', 'audience', 'kind', 'label')


def _norm(key):
    text = unicodedata.normalize('NFKD', str(key)).encode('ascii', 'ignore').decode()
    return re.sub(r'[^a-z0-9_]', '', text.lower())


def parse_amount(value):
    """CLP entero desde 115000, '115000', '$115.000', '115.000,00' o {'amountClp': ...}."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, dict):
        for key, inner in value.items():
            if _AMOUNT_RE.search(_norm(key)):
                found = parse_amount(inner)
                if found is not None:
                    return found
        return None
    if isinstance(value, (int, float)):
        return int(round(value)) if value > 0 else None
    text = str(value).strip().replace('$', '').replace(' ', '')
    if not text:
        return None
    if re.fullmatch(r'\d{1,3}(\.\d{3})+(,\d+)?', text):      # 115.000 / 115.000,00
        text = text.split(',')[0].replace('.', '')
    elif re.fullmatch(r'\d{1,3}(,\d{3})+(\.\d+)?', text):    # 115,000 / 115,000.00
        text = text.split('.')[0].replace(',', '')
    else:
        text = text.replace(',', '.')
    try:
        amount = float(text)
    except ValueError:
        return None
    return int(round(amount)) if amount > 0 else None


def list_items(payload):
    """Ítems de una respuesta: lista directa o dict con la lista adentro."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ('items', 'data', 'results', 'rows', 'prices', 'garments'):
            if isinstance(payload.get(key), list):
                return payload[key]
            if isinstance(payload.get(key), dict):
                inner = list_items(payload[key])
                if inner:
                    return inner
        return next((v for v in payload.values() if isinstance(v, list)), [])
    return []


def _first(item, keys):
    for key, value in item.items():
        if _norm(key) in keys and value not in (None, ''):
            return value
    return None


def _tier_amounts(item):
    """(suscriptora, público) de un ítem: campos sueltos, objeto anidado o lista de tarifas."""
    sub = pub = None
    for key, value in item.items():
        k = _norm(key)
        if isinstance(value, list):
            for tier in value:
                if not isinstance(tier, dict):
                    continue
                label = _norm(_first(tier, _TIER_KEYS) or '')
                amount = parse_amount({kk: vv for kk, vv in tier.items()
                                       if _AMOUNT_RE.search(_norm(kk))})
                if amount is None:
                    continue
                if _SUB_RE.search(label) and sub is None:
                    sub = amount
                elif _PUB_RE.search(label) and pub is None:
                    pub = amount
            continue
        if isinstance(value, dict) and not (_SUB_RE.search(k) or _PUB_RE.search(k)):
            inner_sub, inner_pub = _tier_amounts(value)
            sub = sub if sub is not None else inner_sub
            pub = pub if pub is not None else inner_pub
            continue
        if _SUB_RE.search(k) and sub is None:
            sub = parse_amount(value)
        elif _PUB_RE.search(k) and pub is None and (_AMOUNT_RE.search(k) or isinstance(value, dict)):
            pub = parse_amount(value)
    return sub, pub


def build_rows(items, variants_by_id=None):
    """Filas del CSV, una por ítem con SKU, variante o prenda (en el orden de la API).

    ``variants_by_id`` ({variantId: {'sku', 'name'}}, del inventario de BO) completa el SKU
    cuando el ítem de precios solo trae la variante.
    """
    variants_by_id = variants_by_id or {}
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        variant_id = _first(item, _VARIANT_KEYS) or ''
        var = variants_by_id.get(variant_id) or {}
        sku = str(_first(item, _SKU_KEYS) or var.get('sku') or '').strip()
        garment_id = str(_first(item, _GARMENT_KEYS) or var.get('garmentId') or '').strip()
        if not (sku or variant_id or garment_id):
            continue
        sub, pub = _tier_amounts(item)
        name = _first(item, _NAME_KEYS)
        rows.append({
            'SKU': sku,
            'ID prenda BO': garment_id,
            'ID de variante': variant_id,
            'Prenda': (name if isinstance(name, str) else var.get('name', '')).strip(),
            'Suscriptora': sub or '',
            'Público general': pub or '',
            'Diferencia': (pub - sub) if (sub and pub) else '',
            'Stock BO': var.get('stock', ''),
        })
    return rows


def rows_from_table(headers, body_rows):
    """Filas desde la tabla de la pantalla (encabezados y textos de celdas)."""
    idx = {_norm(h): i for i, h in enumerate(headers)}

    def col(*names):
        return next((idx[n] for n in names if n in idx), None)

    i_sku = col('sku')
    i_sub = col('suscriptora', 'suscriptor', 'subscriber')
    i_pub = col('publicogeneral', 'publico', 'public')
    i_name = col('prenda', 'producto', 'nombre')
    if i_sku is None or (i_sub is None and i_pub is None):
        return []
    rows = []
    for cells in body_rows:
        def cell(i):
            return cells[i].strip() if i is not None and i < len(cells) else ''
        sku = cell(i_sku)
        if not sku:
            continue
        sub, pub = parse_amount(cell(i_sub)), parse_amount(cell(i_pub))
        rows.append({
            'SKU': sku, 'ID prenda BO': '', 'ID de variante': '', 'Prenda': cell(i_name),
            'Suscriptora': sub or '', 'Público general': pub or '',
            'Diferencia': (pub - sub) if (sub and pub) else '',
        })
    return rows


# Listas de precios de BO (/price-lists): btl_subscriber (tarifa suscriptora) y btl_public
# (público). Una lista en borrador (Activo = draft, p. ej. btl_public2) no se usa.
PRICE_LISTS_PAGE = '/price-lists'


def price_list_role(price_list):
    """'Suscriptora', 'Público general' o None para una lista de precios de BO activa."""
    if not isinstance(price_list, dict):
        return None
    status = _norm(price_list.get('status') or price_list.get('state') or price_list.get('active') or '')
    if status in ('draft', 'false', 'inactive', 'archived', 'borrador'):
        return None
    name = _norm(price_list.get('name') or price_list.get('code') or '')
    if 'btl' not in name:
        return None
    if _SUB_RE.search(name):
        return 'Suscriptora'
    if _PUB_RE.search(name):
        return 'Público general'
    return None


def list_item_amount(item):
    """Monto de un ítem de una lista de precios (sin mirar campos de comparación o costo)."""
    for key, value in item.items():
        k = _norm(key)
        if _AMOUNT_RE.search(k) and not re.search(r'(compare|cost|original|before|old|min|max)', k):
            amount = parse_amount(value)
            if amount is not None:
                return amount
    return None


def rows_from_price_lists(lists_with_items, variants_by_id=None):
    """Filas desde las listas de BO: [(lista, [ítems])] -> una fila por variante/SKU.

    La suscriptora sale de btl_subscriber y el público de btl_public. Si una variante no está
    en la lista pública, su público queda vacío: no se calcula desde la suscriptora.
    """
    variants_by_id = variants_by_id or {}
    merged = {}
    for price_list, items in lists_with_items:
        role = price_list_role(price_list)
        if not role:
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            variant_id = _first(item, _VARIANT_KEYS) or ''
            var = variants_by_id.get(variant_id) or {}
            sku = str(_first(item, _SKU_KEYS) or var.get('sku') or '').strip()
            key = variant_id or sku
            amount = list_item_amount(item)
            if not key or amount is None:
                continue
            row = merged.setdefault(key, {
                'SKU': sku, 'ID prenda BO': str(_first(item, _GARMENT_KEYS) or var.get('garmentId') or ''),
                'ID de variante': variant_id, 'Prenda': var.get('name', ''),
                'Suscriptora': '', 'Público general': '', 'Diferencia': '',
                'Stock BO': var.get('stock', '')})
            row['SKU'] = row['SKU'] or sku
            row[role] = amount
    for row in merged.values():
        sub, pub = row['Suscriptora'], row['Público general']
        row['Diferencia'] = (pub - sub) if (sub and pub) else ''
    return list(merged.values())


def priced(rows):
    """Filas con al menos un precio."""
    return [r for r in rows if r.get('Suscriptora') or r.get('Público general')]


def describe_shape(payload, depth=0, max_depth=3):
    """Forma de una respuesta (nombres de campo y tipos, sin valores), para el log público."""
    if depth > max_depth:
        return '...'
    if isinstance(payload, list):
        first = next((x for x in payload if x is not None), None)
        return f'[{len(payload)} x {describe_shape(first, depth + 1, max_depth)}]' if payload else '[]'
    if isinstance(payload, dict):
        parts = [f'{k}: {describe_shape(v, depth + 1, max_depth)}' for k, v in list(payload.items())[:25]]
        return '{' + ', '.join(parts) + '}'
    return type(payload).__name__


def read_csv(path):
    """Filas de un CSV de precios (el de este export o el botón de BO, con o sin BOM)."""
    with open(path, newline='', encoding='utf-8-sig') as fh:
        return [dict(r) for r in csv.DictReader(fh)]


def write_csv(path, rows):
    with open(path, 'w', newline='', encoding='utf-8') as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
