# -*- coding: utf-8 -*-
"""Reglas puras (sin ORM) para calzar arriendos BO con órdenes de alquiler Odoo.

Este archivo no importa Odoo a propósito: así las reglas se pueden probar fuera del
servidor con los CSV de BO (rentals-*.csv / orders-*.csv).

Regla de negocio (dic-2026)
---------------------------
* Las órdenes de alquiler de suscripción se sincronizan SOLO desde ``rentals-*.csv``.
  ``orders-*.csv`` es una fuente de datos: con el ID del arriendo ("Arriendo vinculado")
  se obtienen el código de pedido y las prendas para completar la orden en Odoo.
* BO puede tener varios arriendos de un mismo cliente el mismo día o dentro del ciclo
  (antes de que corresponda el swap o la siguiente orden inicial): un arriendo cancelado
  y otro nuevo, o dos que se complementan (p. ej. 3 prendas por la app y 1 en showroom).
  Todos ellos se vinculan a la misma orden de Odoo.
* Las órdenes BTL vienen de otro archivo y nunca se calzan con arriendos.
"""

import json

CANCELLED_STATES = ('cancelled', 'canceled')
ACTIVE_STATES = ('active', 'overdue')
CONFIRMABLE_STATES = ('active', 'overdue', 'returned')

PLACEHOLDER_LINE_PREFIX = 'Arriendo BO ('

DEFAULT_CFG = {
    # Calce por mismas prendas: ventana amplia (la prenda identifica la orden).
    'sku_window_days': 20,
    # Complemento / reemplazo sin prendas en común: solo antes de que corresponda el swap.
    'complement_window_days': 5,
    # Prendas por entrega del plan (0 = desconocido).
    'items_per_rental': 0,
    # Sin datos de prendas: solo con fechas casi iguales.
    'same_day_days': 2,
}

MATCH_REASONS = {
    0: 'mismas prendas',
    1: 'complemento dentro del ciclo',
    2: 'fechas coincidentes',
}


def split_list(raw):
    """Divide los campos multivalor de BO ('a;b;c')."""
    return [part.strip() for part in str(raw or '').split(';') if part.strip()]


def dedupe_items(skus, names=None):
    """Prendas únicas por SKU, en el orden de BO (BO repite líneas del mismo SKU)."""
    names = names or []
    seen = set()
    items = []
    for idx, sku in enumerate(skus or []):
        key = (sku or '').strip().upper()
        if not key or key in seen:
            continue
        seen.add(key)
        name = names[idx] if idx < len(names) and names[idx] else sku
        items.append({'sku': sku.strip(), 'name': name})
    return items


def sku_matches(bo_sku, product_codes):
    """True si alguna unidad de Odoo corresponde al SKU BO.

    El SKU BO identifica estilo + talla (``COT-TXC-MAD-CACAO-XL``); la unidad física de
    Odoo agrega un correlativo (``COT-TXC-MAD-CACAO-XL-00002``) o guarda el SKU tal cual
    en ``x_bo_sku``.
    """
    sku = (bo_sku or '').strip().upper()
    if not sku:
        return False
    for code in product_codes or []:
        code_u = (code or '').strip().upper()
        if code_u and (code_u == sku or code_u.startswith(sku + '-')):
            return True
    return False


def count_sku_hits(bo_skus, product_codes):
    unique = {(s or '').strip().upper() for s in (bo_skus or []) if (s or '').strip()}
    return sum(1 for sku in unique if sku_matches(sku, product_codes))


def score_candidate(bo_skus, product_codes, days_diff, garment_count, rental_qty, cfg=None):
    """Clave ordenable (menor = mejor) si la orden calza con el arriendo; None si no calza.

    1. Mismas prendas (SKU) dentro de la ventana del ciclo: calce fuerte.
    2. Sin prendas en común: solo antes de que corresponda el swap y si la suma de
       prendas cabe en una entrega del plan (complemento o reemplazo de un cancelado).
       Si no se conoce el tope del plan, solo con fechas casi iguales.
    3. Sin datos de prendas del arriendo: solo con fechas casi iguales.
    """
    cfg = dict(DEFAULT_CFG, **(cfg or {}))
    if days_diff > cfg['sku_window_days']:
        return None
    if bo_skus:
        hits = count_sku_hits(bo_skus, product_codes)
        if hits:
            return (0, -hits, days_diff)
    cap = cfg.get('items_per_rental') or 0
    if cap:
        fits = (garment_count + rental_qty) <= cap
        if days_diff <= cfg['complement_window_days'] and fits:
            return (1, 0, days_diff)
    elif days_diff <= cfg['same_day_days']:
        return (1, 0, days_diff)
    if not bo_skus and days_diff <= cfg['same_day_days']:
        return (2, 0, days_diff)
    return None


def pick_best(candidates):
    """``candidates``: iterable de (clave, objeto). Devuelve (objeto, clave) del mejor o (None, None)."""
    best_obj, best_key = None, None
    for key, obj in candidates:
        if key is None:
            continue
        if best_key is None or key < best_key:
            best_obj, best_key = obj, key
    return best_obj, best_key


def load_links(raw):
    """Arriendos BO vinculados a una orden: {rental_id: {status, prendas, start, return, orders}}."""
    try:
        data = json.loads(raw or '{}')
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def dump_links(links):
    return json.dumps(links or {}, ensure_ascii=False, sort_keys=True)


def all_links_cancelled(links):
    return bool(links) and all(
        ((info or {}).get('status') or '').lower() in CANCELLED_STATES for info in links.values()
    )


def merge_codes(existing, new_codes):
    """Une códigos de pedido BO ('A, B') sin duplicar, manteniendo el orden."""
    out = []
    for code in split_list((existing or '').replace(',', ';')) + list(new_codes or []):
        code = (code or '').strip()
        if code and code not in out:
            out.append(code)
    return ', '.join(out)
