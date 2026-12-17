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
* Odoo es la fuente de verdad de suscripciones y arriendos. BO aplica las reglas de los
  planes (ventana de swap día 5-20, prendas por entrega) recién desde octubre de 2026; antes,
  las órdenes se creaban o cambiaban en Odoo y no en BO, y hay arriendos solo en Odoo (p. ej.
  influencers). Por eso:
    - las reglas del plan solo se usan para calzar arriendos desde la fecha de la política;
    - la sincronización nunca cambia fechas, prendas ni estado de una orden real, ni la cancela:
      la vincula al arriendo BO e informa las diferencias;
    - solo se crean órdenes para arriendos vigentes ('active') desde la fecha de la política,
      cuando Odoo no tiene ninguna que les corresponda.
"""

import json
from datetime import datetime, timedelta

CANCELLED_STATES = ('cancelled', 'canceled')
# BO informa el arriendo como vigente (el vencido puede ser un dato desactualizado de BO).
ACTIVE_STATES = ('active', 'overdue')
# Únicos estados que pueden crear una orden o completar una de relleno con prendas.
CREATE_STATES = ('active',)

# Desde esta fecha BO aplica las reglas de los planes. Se ajusta en Ajustes > Técnico >
# Parámetros del sistema, clave POLICY_PARAM (formato AAAA-MM-DD).
POLICY_PARAM = 'oulalab_bo_sync.bo_policy_start_date'
DEFAULT_POLICY_START = '2026-10-01'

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
    3: 'orden de Odoo del mismo período sin arriendo BO',
}


def parse_policy_date(raw, default=DEFAULT_POLICY_START):
    """Fecha de inicio de la política de BO (``AAAA-MM-DD``); si no es válida, la por defecto."""
    for value in (raw, default):
        try:
            return datetime.strptime(str(value or '').strip()[:10], '%Y-%m-%d')
        except ValueError:
            continue
    return None


def is_legacy(start_dt, policy_dt):
    """Arriendo anterior a la política de BO (o sin fecha): Odoo manda y no se crean órdenes."""
    if not start_dt:
        return True
    return bool(policy_dt) and start_dt < policy_dt


def matching_cfg(plan_cfg, legacy):
    """Ventanas de calce. Antes de la política no se aplican las reglas del plan."""
    if legacy:
        return dict(DEFAULT_CFG)
    return dict(DEFAULT_CFG, **(plan_cfg or {}))


def is_current(return_dt, now, grace_days=1):
    """El arriendo sigue vigente por fechas: su devolución estimada no ha pasado."""
    return bool(return_dt) and bool(now) and return_dt >= now - timedelta(days=grace_days)


def decide_without_order(status, legacy, has_items, current, traced=False):
    """Qué hacer con un arriendo BO para el que Odoo no tiene orden.

    Odoo es la fuente de verdad: solo se crea lo nuevo. Devuelve:
      * 'create': arriendo vigente con prendas -> orden confirmada;
      * 'create_quotation': vigente sin prendas -> orden en presupuesto con el servicio de relleno;
      * 'skip_cancelled': BO lo informa cancelado;
      * 'skip_legacy': anterior a la política de BO;
      * 'skip_traced': Odoo ya tuvo una orden con este arriendo y la canceló;
      * 'skip_not_current': BO lo informa terminado o vencido, o ya pasó su devolución.
    """
    status = (status or '').lower()
    if status in CANCELLED_STATES:
        return 'skip_cancelled'
    if legacy:
        return 'skip_legacy'
    if traced:
        return 'skip_traced'
    if status not in CREATE_STATES or not current:
        return 'skip_not_current'
    return 'create' if has_items else 'create_quotation'


def decide_for_placeholder(status, legacy, has_items, current, delivered):
    """Qué hacer con una orden de relleno (creada por la sincronización, sin prendas reales).

    No es realidad de Odoo, así que la sincronización la puede completar o cancelar:
      * 'keep': ya tiene entregas registradas; no se toca;
      * 'fill': arriendo vigente desde la política y BO ya informa sus prendas;
      * 'quotation': BO lo informa vigente sin prendas (o vencido): queda en presupuesto con el
        servicio de relleno, sin reservar prendas;
      * 'cancel_gap': anterior a la política, cancelado o terminado: se cancela (gap).
    """
    status = (status or '').lower()
    if delivered:
        return 'keep'
    if legacy or status in CANCELLED_STATES:
        return 'cancel_gap'
    if status in CREATE_STATES and current:
        return 'fill' if has_items else 'quotation'
    if status in ACTIVE_STATES:
        return 'quotation'
    return 'cancel_gap'


def all_links_cancelled(links):
    return bool(links) and all(
        ((info or {}).get('status') or '').lower() in CANCELLED_STATES for info in links.values()
    )


def needs_cancel_review(prev_status, status, delivered, links=None):
    """BO acaba de informar cancelado un arriendo cuya orden real aún no se entrega.

    La orden no se cancela sola (Odoo manda); se deja una actividad para revisarla, solo cuando
    el estado cambia (para no repetir el aviso en cada sincronización diaria) y solo si ningún
    otro arriendo vigente sostiene la orden (un arriendo cancelado y reemplazado por otro es
    normal en BO).
    """
    status = (status or '').lower()
    prev = (prev_status or '').lower()
    if status not in CANCELLED_STATES or prev in CANCELLED_STATES or delivered:
        return False
    return all_links_cancelled(links) if links is not None else True


def missing_skus(bo_skus, product_codes):
    """SKU de BO (sin repetir) que no están en las prendas de la orden de Odoo."""
    seen, out = set(), []
    for sku in bo_skus or []:
        key = (sku or '').strip().upper()
        if key and key not in seen:
            seen.add(key)
            if not sku_matches(key, product_codes):
                out.append(sku.strip())
    return out


def periods_overlap(start_a, end_a, start_b, end_b):
    """True si los períodos [start_a, end_a] y [start_b, end_b] se superponen."""
    if not (start_a and start_b):
        return False
    end_a = end_a or start_a
    end_b = end_b or start_b
    return start_a <= end_b and start_b <= end_a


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


def is_other_delivery(linked, start_dt, window_days):
    """True si la orden ya tiene un arriendo BO vigente de OTRA entrega.

    ``linked``: [(estado, inicio)] de los arriendos BO ya vinculados a la orden (sin el actual).
    Un arriendo cancelado no cuenta (BO lo reemplaza por otro de la misma entrega) y los que
    parten dentro de ``window_days`` son la misma entrega (complemento). Más separados, son
    entregas distintas: p. ej. la Orden Inicial y su swap, aunque compartan las prendas que la
    clienta se quedó. Ese arriendo no se vincula a la Inicial: va a su propia orden (el Swap).
    """
    if not start_dt:
        return False
    for status, when in linked or []:
        if not when or (status or '').lower() in CANCELLED_STATES:
            continue
        if abs((start_dt - when).total_seconds()) / 86400.0 > window_days:
            return True
    return False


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


def merge_codes(existing, new_codes):
    """Une códigos de pedido BO ('A, B') sin duplicar, manteniendo el orden."""
    out = []
    for code in split_list((existing or '').replace(',', ';')) + list(new_codes or []):
        code = (code or '').strip()
        if code and code not in out:
            out.append(code)
    return ', '.join(out)
