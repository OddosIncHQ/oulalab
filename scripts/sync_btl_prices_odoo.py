#!/usr/bin/env python3
"""Precios Book The Look de BO -> productos de alquiler de Odoo.

Lee bo_exports/btl-prices-*.csv (export_btl_prices.py; también acepta el CSV del botón de BO)
y deja cada prenda de alquiler como la ficha modelo (PV26-ALL-JKT-ALBA-S-00001):

  * Precio de venta (list_price) = precio público de BO sin IVA.
  * Precio de alquiler del período "BTL" (3 días) sin lista de precios = público sin IVA.
  * Precio de alquiler BTL en la lista "Suscriber" = precio de suscriptora sin IVA.
  * Impuestos de venta = IVA Debito 19 %; de compra = IVA Credito 19 % (Oulalab Chile Spa).
  * Unidad base: 1 x "3 dias (desde entrega)".

Conjuntos (SKU con -CJT-): BO tiene un precio por conjunto y Odoo un producto por pieza; el precio
se reparte en partes iguales entre las piezas (la suma de las piezas = precio del conjunto).

Nunca crea productos: solo actualiza los que ya existen. BO genera todas las tallas posibles de
una prenda aunque exista una sola; el precio de una talla que no está en Odoo no se aplica a otra.

Los montos de BO traen IVA incluido: sin IVA = monto / 1,19 (igual que btl_net_price del sync,
que usan las órdenes BTL-RO-*). Una prenda se busca por ID Prenda BO (bo_garment_id) cuando el
CSV lo trae (antes, por ID de variante BO: x_studio_id_bo_variante), y si no por SKU (x_bo_sku o la
referencia interna); se actualizan todas las unidades que calzan.

Variables de entorno:
  ODOO_URL, ODOO_DB, ODOO_LOGIN, ODOO_API_KEY, ODOO_UID  (como import_to_odoo.py)
  BTL_PRICES_APPLY   1 = escribir en Odoo. Cualquier otro valor = simulación (solo informa).
  BTL_CONFIG_ALL     1 = además, impuestos de venta y compra en TODOS los productos de alquiler
                     de la compañía (los que no tienen precio BTL no cambian de precio).
  BTL_PRICES_CSV     ruta del CSV (por defecto, el btl-prices-*.csv más reciente de bo_exports).

Solo opera sobre Oulalab Chile SpA (company_id = 2, fijo): productos, impuestos, listas de precios y
precios de alquiler se buscan y escriben filtrando esa compañía. Los productos sin compañía no se tocan.
"""
import csv
import glob
import os
import re
import sys
import xmlrpc.client

import bo_btl_prices as P

IVA = 0.19
MIN_CLP, MAX_CLP = 5000, 1000000      # precios fuera de este rango se informan y no se cargan
TOL = 0.01
TAX_SALE = 'IVA Debito 19%'
TAX_PURCHASE = 'IVA Credito 19%'
BASE_UNIT = '3 dias (desde entrega)'
RECURRENCE_NAMES = ('BTL', 'BLT')
COMPANY_ID = 2                         # Oulalab Chile SpA: fija, no configurable
SUB_PRICELIST_LIKE = 'Suscri'          # "Suscriber (CLP)"
PUBLIC_PRICELIST_LIKE = 'Precio de Arriendo Base'   # lista archivada con los precios públicos BTL


def net(gross):
    """Monto sin IVA, con 6 decimales (como btl_net_price del sync)."""
    return round(float(gross) / (1 + IVA), 6)


def _int(value):
    try:
        return int(float(str(value).strip())) if str(value).strip() else None
    except ValueError:
        return P.parse_amount(value)


def clean_prices(rows):
    """[(fila, público, suscriptora)] válidos y [(SKU, motivo)] descartados."""
    ok, skipped = [], []
    for r in rows:
        sku = (r.get('SKU') or '').strip()
        pub, sub = _int(r.get('Público general')), _int(r.get('Suscriptora'))
        if not pub and not sub:
            skipped.append((sku, 'sin precio'))
            continue
        bad = [v for v in (pub, sub) if v and not MIN_CLP <= v <= MAX_CLP]
        if bad:
            skipped.append((sku, f'monto fuera de rango ({bad[0]})'))
            continue
        if pub and sub and sub > pub:
            skipped.append((sku, 'suscriptora mayor que público'))
            continue
        ok.append((r, pub, sub))
    return ok, skipped


def code_sku(default_code):
    """SKU de BO desde la referencia interna (PV26-ALL-JKT-ALBA-S-00001 -> PV26-ALL-JKT-ALBA-S)."""
    return re.sub(r'-\d{5}$', '', (default_code or '').strip())


# Conjuntos que se compraron como unidades completas (2 conjuntos independientes del mismo SKU,
# confirmado el 25-dic-2026): cada unidad de Odoo es un conjunto entero, no una pieza.
COMPLETE_SET_SKUS = {'PV26SHN-IQC-CJT-TAVIRA-L', 'PV26SHN-IQC-CJT-MAREA-M'}


def set_pieces(row, found):
    """Piezas por conjunto (como btl_set_piece_count del sync): 1 si no es conjunto o si cada
    unidad es un conjunto completo; si BO informa stock > 1, unidades / stock."""
    if not is_set(row, found):
        return 1
    skus = {(row.get('SKU') or '').strip().upper()} | {(t.get('x_bo_sku') or '').upper() for t in found}
    if skus & COMPLETE_SET_SKUS:
        return 1
    try:
        stock = int(float(str(row.get('Stock BO') or '').strip() or 0))
    except ValueError:
        stock = 0
    if stock > 1:
        return len(found) // stock if len(found) % stock == 0 else 1
    return len(found)


def is_set(row, found):
    """Fila de un conjunto con 2 o más piezas en Odoo (SKU de BO con -CJT-)."""
    sku = (row.get('SKU') or '').upper()
    codes = {(t.get('x_bo_sku') or '').upper() for t in found}
    return len(found) > 1 and ('-CJT-' in sku or any('-CJT-' in c for c in codes))


def match_templates(row, by_garment, by_sku, by_variant=None):
    """(plantillas, método) para una fila de precios: variante BO, prenda BO o SKU."""
    variant = (row.get('ID de variante') or '').strip()
    if variant and by_variant and variant in by_variant:
        return by_variant[variant], 'ID variante BO'
    garment = (row.get('ID prenda BO') or '').strip()
    sku = (row.get('SKU') or '').strip()
    if garment and garment in by_garment:
        found = by_garment[garment]
        if sku:
            # BO crea todas las tallas de una prenda aunque exista una sola. Una fila de otra talla
            # no se aplica a la que sí existe: queda como "sin producto en Odoo" (nunca se crea).
            found = [t for t in found
                     if sku in {(t.get('x_bo_sku') or '').strip(), code_sku(t.get('default_code'))}]
        if found:
            return found, 'ID prenda BO'
        return [], ''
    if sku and sku in by_sku:
        return by_sku[sku], 'SKU'
    return [], ''


def plan(price_rows, templates, pricings, ids, config_all=False):
    """Cambios a aplicar, sin tocar Odoo.

    templates: product.template (id, default_code, x_bo_sku, bo_garment_id, list_price, taxes_id,
               supplier_taxes_id, base_unit_id, base_unit_count).
    pricings:  product.pricing (id, product_template_id, recurrence_id, pricelist_id, price).
    ids:       {'tax_sale', 'tax_purchase', 'recurrence', 'sub_pricelist', 'base_unit',
               'public_pricelists' (listas cuyo precio BTL es el público)}.
    Devuelve {'template_writes': {id: vals}, 'pricing_writes': {id: price},
              'pricing_creates': [vals], 'report': [filas], 'not_found': [SKU], 'skipped': [...]}
    """
    by_garment, by_sku, by_variant = {}, {}, {}
    for t in templates:
        if t.get('x_studio_id_bo_variante'):
            by_variant.setdefault(t['x_studio_id_bo_variante'], []).append(t)
        if t.get('bo_garment_id'):
            by_garment.setdefault(t['bo_garment_id'], []).append(t)
        # SKU de BO (x_bo_sku) y, si falta o difiere, el que sale de la referencia interna.
        for sku in {t.get('x_bo_sku') or '', code_sku(t.get('default_code'))} - {''}:
            by_sku.setdefault(sku, []).append(t)
    pricing_index = {}
    for pr in pricings:
        tmpl = pr['product_template_id'][0] if pr.get('product_template_id') else None
        rec = pr['recurrence_id'][0] if pr.get('recurrence_id') else None
        plist = pr['pricelist_id'][0] if pr.get('pricelist_id') else False
        pricing_index.setdefault((tmpl, rec, plist), []).append(pr)

    out = {'template_writes': {}, 'pricing_writes': {}, 'pricing_creates': [], 'report': [],
           'not_found': [], 'skipped': []}
    valid, out['skipped'] = clean_prices(price_rows)

    def tax_vals(t):
        vals = {}
        if ids.get('tax_sale') and sorted(t.get('taxes_id') or []) != [ids['tax_sale']]:
            vals['taxes_id'] = [(6, 0, [ids['tax_sale']])]
        if ids.get('tax_purchase') and sorted(t.get('supplier_taxes_id') or []) != [ids['tax_purchase']]:
            vals['supplier_taxes_id'] = [(6, 0, [ids['tax_purchase']])]
        return vals

    def report(t, field, before, after, method=''):
        out['report'].append({'Producto': t.get('default_code') or t['id'], 'Campo': field,
                              'Antes': before, 'Después': after, 'Cruce': method})

    # Un solo create por (plantilla, recurrencia, lista) en toda la corrida: si una misma plantilla
    # se toca en dos filas (p. ej. cruzada por prenda BO y por SKU, o piezas de conjuntos), no se
    # encola dos veces el mismo precio de alquiler. Odoo rechaza dos precios para la misma variante,
    # recurrencia y lista, y antes ese duplicado abortaba el lote entero.
    queued_creates = {}

    def set_pricing(t, plist, price, label, method, also=()):
        key = (t['id'], ids['recurrence'], plist)
        existing = pricing_index.get(key) or []
        # Precios del mismo período en listas equivalentes (p. ej. la lista archivada "Precio de
        # Arriendo Base", que tenía los precios públicos): se igualan para que no queden dos valores.
        others = [pr for extra in also for pr in pricing_index.get((t['id'], ids['recurrence'], extra)) or []]
        for pr in existing + others:
            if abs((pr.get('price') or 0) - price) > TOL:
                out['pricing_writes'][pr['id']] = price
                report(t, label, round(pr.get('price') or 0), round(price), method)
        if existing:
            return
        queued = queued_creates.get(key)
        if queued is not None:
            # Ya hay un create en cola para esta (plantilla, recurrencia, lista): se actualiza su
            # precio en vez de encolar un duplicado que Odoo rechazaría.
            if abs((queued.get('price') or 0) - price) > TOL:
                prev = round(queued.get('price') or 0)
                queued['price'] = price
                report(t, label, prev, round(price), method)
            return
        vals = {'product_template_id': t['id'], 'recurrence_id': ids['recurrence'], 'price': price}
        if plist:
            vals['pricelist_id'] = plist
        out['pricing_creates'].append(vals)
        queued_creates[key] = vals
        report(t, label, '', round(price), method)

    touched = set()
    for row, pub, sub in valid:
        found, method = match_templates(row, by_garment, by_sku, by_variant)
        if not found:
            out['not_found'].append(row.get('SKU') or row.get('ID prenda BO'))
            continue
        # Conjunto (SKU con -CJT-): BO tiene un solo precio para el conjunto y en Odoo cada pieza
        # es un producto. El precio se reparte en partes iguales entre las piezas, para que el
        # arriendo de una pieza suelta no cobre el conjunto completo (decisión 25-dic-2026).
        pieces = set_pieces(row, found)
        if pieces > 1:
            pub = round(pub / pieces) if pub else pub
            sub = round(sub / pieces) if sub else sub
            method = f'{method}, conjunto de {pieces} piezas'
        for t in found:
            touched.add(t['id'])
            vals = tax_vals(t)
            if pub:
                if abs((t.get('list_price') or 0) - net(pub)) > TOL:
                    vals['list_price'] = net(pub)
                    report(t, 'Precio de venta sin IVA', round(t.get('list_price') or 0), round(net(pub)), method)
                set_pricing(t, False, net(pub), 'Alquiler BTL público sin IVA', method,
                            also=ids.get('public_pricelists') or ())
            if sub and ids.get('sub_pricelist'):
                set_pricing(t, ids['sub_pricelist'], net(sub), 'Alquiler BTL suscriptora sin IVA', method)
            base = t['base_unit_id'][0] if t.get('base_unit_id') else None
            if ids.get('base_unit') and (base != ids['base_unit'] or t.get('base_unit_count') != 1):
                vals.update({'base_unit_id': ids['base_unit'], 'base_unit_count': 1})
            for field in ('taxes_id', 'supplier_taxes_id'):
                if field in vals:
                    report(t, field, t.get(field), vals[field][0][2], method)
            if vals:
                out['template_writes'][t['id']] = vals
    if config_all:
        for t in templates:
            if t['id'] in touched:
                continue
            vals = tax_vals(t)
            if vals:
                out['template_writes'][t['id']] = vals
                for field in vals:
                    report(t, field, t.get(field), vals[field][0][2], 'configuración')
    return out


# --------------------------------------------------------------------------- Odoo (XML-RPC)

def _connect():
    url = os.environ["ODOO_URL"].strip().rstrip("/")
    db = os.environ["ODOO_DB"].strip()
    login = os.environ["ODOO_LOGIN"].strip()
    key = os.environ["ODOO_API_KEY"].strip()
    uid_fallback = os.environ.get("ODOO_UID", "").strip()
    common = xmlrpc.client.ServerProxy(f"{url}/xmlrpc/2/common", allow_none=True)
    models = xmlrpc.client.ServerProxy(f"{url}/xmlrpc/2/object", allow_none=True)
    try:
        uid = common.authenticate(db, login, key, {})
    except Exception:  # noqa: BLE001
        uid = False
    if not uid and uid_fallback.isdigit():
        uid = int(uid_fallback)
        rec = models.execute_kw(db, uid, key, "res.users", "read", [[uid]], {"fields": ["login"]})
        if not rec or (rec[0].get("login") or "").lower() != login.lower():
            sys.exit("ERROR: ODOO_UID no corresponde a ODOO_LOGIN")
    if not uid:
        sys.exit("ERROR: no se pudo autenticar en Odoo")
    # Regla Oulalab: todo opera solo sobre Oulalab Chile SpA (company_id = 2), sin mezclar compañías.
    company = COMPANY_ID
    ctx = {"allowed_company_ids": [company], "active_test": True}

    def call(model, method, *args, **kw):
        kw.setdefault("context", ctx)
        return models.execute_kw(db, uid, key, model, method, list(args), kw)
    return call, company


def _one(call, model, domain, label):
    found = call(model, "search", domain, limit=2)
    if len(found) != 1:
        print(f"  AVISO: {label}: {len(found)} coincidencias; ese ajuste se omite.")
        return None
    return found[0]


def _create_pricings(call, creates):
    """Crea los precios de alquiler en un lote. Si Odoo rechaza por duplicado (misma variante,
    recurrencia y lista), reintenta uno a uno y, en el que choca, actualiza el precio del existente
    en vez de abortar toda la corrida. Robusto ante un precio ya presente que no vino en la
    consulta previa."""
    def _es_duplicado(exc):
        msg = (getattr(exc, "faultString", "") or "").lower()
        return "variante" in msg or "variant" in msg
    try:
        call("product.pricing", "create", creates)
        return
    except xmlrpc.client.Fault as exc:
        if not _es_duplicado(exc):
            raise
        print("  AVISO: precio de alquiler duplicado en el lote; se crea uno a uno con recuperación.")
    for vals in creates:
        try:
            call("product.pricing", "create", [vals])
        except xmlrpc.client.Fault as exc:
            if not _es_duplicado(exc):
                raise
            domain = [("product_template_id", "=", vals["product_template_id"]),
                      ("recurrence_id", "=", vals["recurrence_id"]),
                      ("pricelist_id", "=", vals.get("pricelist_id") or False)]
            found = call("product.pricing", "search", domain, limit=1)
            if not found:
                raise
            call("product.pricing", "write", found, {"price": vals["price"]})
            print(f"    recuperado: precio existente de la plantilla {vals['product_template_id']} "
                  f"actualizado a {vals['price']}.")


def main():
    path = os.environ.get("BTL_PRICES_CSV") or max(
        glob.glob(os.path.join(os.environ.get("BO_EXPORT_DIR", "bo_exports"), "btl-prices-*.csv")) or [''])
    if not path or not os.path.exists(path):
        sys.exit("ERROR: no hay CSV de precios BTL (correr antes export_btl_prices.py)")
    apply = os.environ.get("BTL_PRICES_APPLY", "").strip() == "1"
    config_all = os.environ.get("BTL_CONFIG_ALL", "").strip() == "1"
    rows = P.read_csv(path)
    print(f"Precios BTL: {os.path.basename(path)} ({len(rows)} filas, {len(P.priced(rows))} con precio). "
          f"Modo: {'APLICAR' if apply else 'SIMULACIÓN'}{' + configuración de todos' if config_all else ''}")
    if not P.priced(rows) and not config_all:
        sys.exit("ERROR: el CSV no trae precios (el botón Exportar CSV de BO los baja vacíos).")

    call, company = _connect()
    ids = {
        'tax_sale': _one(call, 'account.tax', [('name', '=', TAX_SALE), ('type_tax_use', '=', 'sale'),
                                                ('company_id', '=', company)], TAX_SALE),
        'tax_purchase': _one(call, 'account.tax', [('name', '=', TAX_PURCHASE), ('type_tax_use', '=', 'purchase'),
                                                    ('company_id', '=', company)], TAX_PURCHASE),
        'recurrence': _one(call, 'sale.temporal.recurrence', [('name', 'in', list(RECURRENCE_NAMES)),
                                                               ('duration', '=', 3), ('unit', '=', 'day')], 'período BTL'),
        'sub_pricelist': _one(call, 'product.pricelist', [('name', 'ilike', SUB_PRICELIST_LIKE),
                                                          ('company_id', '=', company)], 'lista Suscriber'),
        'base_unit': _one(call, 'website.base.unit', [('name', '=', BASE_UNIT)], BASE_UNIT),
        'public_pricelists': call('product.pricelist', 'search',
                                  [('name', 'ilike', PUBLIC_PRICELIST_LIKE), ('active', 'in', [True, False]),
                                   ('company_id', '=', company)]),
    }
    # La lista archivada "Precio de Arriendo Base" solo se iguala al precio público; nunca puede
    # ser la lista Suscriber ni una lista activa, para no tocar precios de suscriptora.
    ids['public_pricelists'] = [
        pl['id'] for pl in call('product.pricelist', 'read', ids['public_pricelists'], fields=['active'])
        if not pl['active'] and pl['id'] != ids['sub_pricelist']]
    if not ids['recurrence']:
        sys.exit("ERROR: sin período BTL de 3 días en Odoo")
    templates = call('product.template', 'search_read',
                     [('rent_ok', '=', True), ('company_id', '=', company)],
                     fields=['id', 'default_code', 'x_bo_sku', 'bo_garment_id', 'x_studio_id_bo_variante', 'list_price', 'taxes_id',
                             'supplier_taxes_id', 'base_unit_id', 'base_unit_count'])
    pricings = call('product.pricing', 'search_read',
                    [('product_template_id', 'in', [t['id'] for t in templates]),
                     ('product_template_id.company_id', '=', company),
                     ('recurrence_id', '=', ids['recurrence'])],
                    fields=['id', 'product_template_id', 'recurrence_id', 'pricelist_id', 'price'])
    result = plan(rows, templates, pricings, ids, config_all=config_all)

    for line in result['report']:
        print(f"  {line['Producto']}: {line['Campo']}: {line['Antes']} -> {line['Después']} ({line['Cruce']})")
    print(f"Resumen: {len(result['template_writes'])} productos, {len(result['pricing_writes'])} precios de "
          f"alquiler a actualizar, {len(result['pricing_creates'])} a crear; "
          f"{len(result['not_found'])} SKU sin producto en Odoo; {len(result['skipped'])} filas descartadas.")
    if result['not_found']:
        print("  Sin producto en Odoo: " + ", ".join(sorted(map(str, result['not_found']))))
    for sku, why in result['skipped'][:40]:
        print(f"  Descartada {sku}: {why}")
    report_path = os.path.join(os.path.dirname(path), "btl-prices-cambios.csv")
    with open(report_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=['Producto', 'Campo', 'Antes', 'Después', 'Cruce'])
        w.writeheader()
        w.writerows(result['report'])

    if not apply:
        print("Simulación: no se escribió nada en Odoo (BTL_PRICES_APPLY=1 para aplicar).")
        return
    for tmpl_id, vals in result['template_writes'].items():
        call('product.template', 'write', [tmpl_id], vals)
    for pricing_id, price in result['pricing_writes'].items():
        call('product.pricing', 'write', [pricing_id], {'price': price})
    if result['pricing_creates']:
        _create_pricings(call, result['pricing_creates'])
    print("Aplicado en Odoo.")


if __name__ == "__main__":
    main()
