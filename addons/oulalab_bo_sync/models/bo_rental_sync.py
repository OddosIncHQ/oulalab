# -*- coding: utf-8 -*-
"""Sincronización de órdenes de alquiler de suscripción desde ``rentals-*.csv`` de BO.

* ``oulalab.bo.order.snapshot``: pedidos BO (``orders-*.csv``) guardados como referencia.
  No crean ni modifican órdenes de alquiler; el importador de arriendos los consulta por
  "Arriendo vinculado" para obtener código de pedido y prendas.
* ``sale.order``: helpers de calce arriendo BO -> orden Odoo (ver ``bo_rental_matching``)
  y la acción de reparación de órdenes creadas con una prenda real como relleno.

Odoo es la fuente de verdad de suscripciones y arriendos: estos helpers vinculan arriendos BO
a órdenes reales sin cambiar sus fechas, prendas ni estado. Solo las órdenes de relleno
(creadas por la sincronización, sin prendas reales) se completan o cancelan.
"""

import json
import logging
from collections import defaultdict
from datetime import timedelta

from markupsafe import Markup

from odoo import api, fields, models

from . import bo_rental_matching as brm
from .bo_sync_rules import (
    CYCLE_INITIAL,
    CYCLE_INITIAL_DAYS,
    CYCLE_SWAP,
    cycle_blocks,
    cycle_of_delivery,
    cycle_owner_window,
    cycle_slot,
    cycle_window_utc,
    local_day,
    local_day_start_utc,
)
from .res_partner import parse_bo_iso_datetime

_logger = logging.getLogger(__name__)

FALLBACK_PRODUCT_NAME = 'Cupo de Prenda Arriendo BO'


def _pick(row, candidates):
    lower_map = {str(k).lstrip('﻿').strip().lower(): v for k, v in (row or {}).items() if k is not None}
    for cand in candidates:
        val = lower_map.get(cand.lower())
        if val is not None and str(val).strip() != '':
            return str(val).strip()
    return ''


def _has_column(row, name):
    target = name.lower()
    return any(str(k).lstrip('﻿').strip().lower() == target for k in (row or {}).keys() if k is not None)


class OulalabBoOrderSnapshot(models.Model):
    _name = 'oulalab.bo.order.snapshot'
    _description = 'Pedido BO (referencia para completar arriendos)'
    _order = 'bo_created_at desc, id desc'
    _rec_name = 'order_code'

    order_code = fields.Char(string='Código del pedido', required=True, index=True, readonly=True)
    internal_id = fields.Char(string='ID interno', index=True, readonly=True)
    email = fields.Char(string='Email del cliente', index=True, readonly=True)
    client_name = fields.Char(string='Nombre del cliente', readonly=True)
    status = fields.Char(string='Estado', readonly=True)
    pay_status = fields.Char(string='Estado de pago', readonly=True)
    fulfill_status = fields.Char(string='Estado de despacho', readonly=True)
    channel = fields.Char(string='Canal', readonly=True)
    bo_created_at = fields.Datetime(string='Fecha de creación', readonly=True)
    rental_id = fields.Char(string='Arriendo vinculado', index=True, readonly=True)
    rental_status = fields.Char(string='Estado del arriendo vinculado', readonly=True)
    link_status = fields.Char(string='Estado vínculo pedido–arriendo', readonly=True)
    skus = fields.Text(string='SKUs de ítems', readonly=True)
    item_names = fields.Text(string='Nombres de ítems', readonly=True)
    item_qtys = fields.Text(string='Cantidades por ítem', readonly=True)
    total_clp = fields.Float(string='Total CLP', readonly=True)
    raw_payload_json = fields.Text(string='Datos crudos BO (JSON)', readonly=True)
    last_seen_at = fields.Datetime(string='Visto por última vez', readonly=True)

    _order_code_uniq = models.Constraint(
        'unique(order_code)',
        'El código de pedido BO debe ser único.',
    )

    @api.model
    def _vals_from_row(self, row):
        created_dt, _ = parse_bo_iso_datetime(_pick(row, ['Fecha de creación']))
        try:
            total = float(_pick(row, ['Total CLP']) or 0.0)
        except ValueError:
            total = 0.0
        return {
            'order_code': _pick(row, ['Código del pedido']),
            'internal_id': _pick(row, ['ID interno']) or False,
            'email': _pick(row, ['Email del cliente']).lower() or False,
            'client_name': _pick(row, ['Nombre del cliente']) or False,
            'status': _pick(row, ['Estado']).lower() or False,
            'pay_status': _pick(row, ['Estado de pago']).lower() or False,
            'fulfill_status': _pick(row, ['Estado de despacho']).lower() or False,
            'channel': _pick(row, ['Canal']) or False,
            'bo_created_at': created_dt or False,
            'rental_id': _pick(row, ['Arriendo vinculado']) or False,
            'rental_status': _pick(row, ['Estado del arriendo vinculado']).lower() or False,
            'link_status': _pick(row, ['Estado vínculo pedido–arriendo', 'Estado vínculo pedido-arriendo']).lower() or False,
            'skus': _pick(row, ['SKUs de ítems']) or False,
            'item_names': _pick(row, ['Nombres de ítems']) or False,
            'item_qtys': _pick(row, ['Cantidades por ítem']) or False,
            'total_clp': total,
            'raw_payload_json': json.dumps(row or {}, ensure_ascii=False, default=str),
        }

    @api.model
    def upsert_from_row(self, row, dry_run=False):
        vals = self._vals_from_row(row)
        code = vals.get('order_code')
        if not code:
            return 'skipped', self.browse(), 'Pedido BO sin código.'
        snap = self.search([('order_code', '=', code)], limit=1)
        has_link_col = _has_column(row, 'Arriendo vinculado')
        if not has_link_col:
            # El archivo viene sin la columna: no borrar un vínculo ya conocido.
            for key in ('rental_id', 'rental_status', 'link_status'):
                vals.pop(key, None)
        link_txt = (
            f"arriendo vinculado {vals.get('rental_id')}" if vals.get('rental_id')
            else ('sin arriendo vinculado' if has_link_col else "archivo sin columna 'Arriendo vinculado'")
        )
        msg = f"Pedido BO {code} guardado como referencia ({link_txt}); no crea órdenes de alquiler."
        if dry_run:
            return ('updated' if snap else 'created'), snap, msg
        vals['last_seen_at'] = fields.Datetime.now()
        if snap:
            snap.write(vals)
            return 'updated', snap, msg
        return 'created', self.create(vals), msg

    @api.model
    def get_for_rental(self, rental_id):
        if not rental_id:
            return self.browse()
        return self.search([('rental_id', '=', rental_id)])

    def _bo_items(self, confident_only=False):
        """Prendas únicas (por SKU) de los pedidos vinculados.

        Se priorizan pedidos despachados y no cancelados. Con ``confident_only`` se omiten
        los vínculos que BO marca en conflicto (sirven para calzar, no para agregar prendas).
        """
        snaps = self
        if confident_only:
            snaps = snaps.filtered(lambda s: (s.link_status or '') != 'conflict')
        ordered = snaps.sorted(lambda s: (
            (s.fulfill_status or '') != 'fulfilled',
            (s.status or '') in brm.CANCELLED_STATES,
            -(s.bo_created_at.timestamp() if s.bo_created_at else 0.0),
        ))
        skus, names = [], []
        for snap in ordered:
            s_skus = brm.split_list(snap.skus)
            s_names = brm.split_list(snap.item_names)
            for idx, sku in enumerate(s_skus):
                skus.append(sku)
                names.append(s_names[idx] if idx < len(s_names) else sku)
        return brm.dedupe_items(skus, names)


class SaleOrderBoRentals(models.Model):
    _inherit = 'sale.order'

    x_bo_rental_links = fields.Text(
        string='Arriendos BO vinculados',
        copy=False,
        readonly=True,
        help='Arriendos (rentals) de BO calzados con esta orden, con su estado, prendas y fechas. '
             'Una orden puede tener varios arriendos del mismo ciclo: complemento de prendas o '
             'reemplazo de un arriendo cancelado.',
    )
    x_bo_order_codes = fields.Char(string='Pedidos BO vinculados', copy=False, readonly=True)

    # ------------------------------------------------------------------
    # Lectura
    # ------------------------------------------------------------------
    def _bo_links(self):
        self.ensure_one()
        return brm.load_links(self.x_bo_rental_links)

    @api.model
    def _bo_rental_base_domain(self):
        return self.env['oulalab.bo.rental.sequence'].build_rental_order_domain() + [
            ('is_subscription', '=', False),
        ]

    @api.model
    def _bo_fallback_product(self, create=False):
        """Servicio de relleno para arriendos sin prendas. Nunca una prenda real."""
        Product = self.env['product.product'].with_context(active_test=False)
        prod = Product.search([('name', '=ilike', FALLBACK_PRODUCT_NAME)], limit=1)
        if prod and create:
            vals = {}
            if not prod.active:
                vals['active'] = True
            if prod.type != 'service':
                vals['type'] = 'service'
            if 'rent_ok' in prod._fields and not prod.rent_ok:
                vals['rent_ok'] = True
            if vals:
                try:
                    with self.env.cr.savepoint():
                        prod.write(vals)
                except Exception:  # p. ej. no se puede cambiar el tipo si tiene movimientos
                    pass
        elif not prod and create:
            vals = {
                'name': FALLBACK_PRODUCT_NAME,
                'type': 'service',
                'sale_ok': True,
                'list_price': 0.0,
            }
            if 'rent_ok' in Product._fields:
                vals['rent_ok'] = True
            prod = Product.create(vals)
        return prod

    @api.model
    def _bo_is_btl_order(self, order):
        name = (order.name or '').upper()
        if name.startswith(('BTL', 'BLT')):
            return True
        ciclo = (getattr(order, 'x_bo_cycle', False) or getattr(order, 'x_studio_ciclo', False) or '')
        if str(ciclo).upper() in ('BTL', 'BLT'):
            return True
        return (getattr(order, 'x_bo_channel', False) or '').lower() == 'btl'

    @api.model
    def _bo_is_placeholder_line(self, line, fallback=None):
        if fallback is None:
            fallback = self._bo_fallback_product()
        if fallback and line.product_id == fallback:
            return True
        return (line.name or '').startswith(brm.PLACEHOLDER_LINE_PREFIX)

    @api.model
    def _bo_rental_lines(self, order):
        has_rental = 'is_rental' in self.env['sale.order.line']._fields
        return order.order_line.filtered(
            lambda l: l.product_id and not l.display_type and (l.is_rental if has_rental else True)
        )

    @api.model
    def _bo_garment_lines(self, order):
        """Líneas de prendas reales (excluye relleno y líneas en cero)."""
        fallback = self._bo_fallback_product()
        return self._bo_rental_lines(order).filtered(
            lambda l: l.product_uom_qty > 0 and not self._bo_is_placeholder_line(l, fallback)
        )

    @api.model
    def _bo_placeholder_lines(self, order):
        fallback = self._bo_fallback_product()
        return order.order_line.filtered(
            lambda l: l.product_id and l.product_uom_qty > 0 and self._bo_is_placeholder_line(l, fallback)
        )

    @api.model
    def _bo_product_codes(self, lines):
        codes = []
        for line in lines:
            prod = line.product_id
            if prod.default_code:
                codes.append(prod.default_code)
            bo_sku = getattr(prod, 'x_bo_sku', False)
            if bo_sku:
                codes.append(bo_sku)
        return codes

    @api.model
    def _bo_order_delivered(self, order):
        return any(line.qty_delivered > 0 for line in self._bo_rental_lines(order))

    @api.model
    def _bo_plan_cfg(self, contract):
        """Ventanas de calce según el plan del contrato OULAPLAN (oulalab.bo.plan.map)."""
        cfg = dict(brm.DEFAULT_CFG)
        prod = contract.order_line[:1].product_id if contract and contract.order_line else False
        pmap = self.env['oulalab.bo.plan.map'].search([('product_id', '=', prod.id)], limit=1) if prod else False
        if pmap:
            if pmap.items_per_rental:
                cfg['items_per_rental'] = pmap.items_per_rental
            if pmap.swaps_allowed and pmap.swap_window_start_day:
                cfg['complement_window_days'] = pmap.swap_window_start_day
            elif not pmap.swaps_allowed and pmap.duration_days:
                cfg['complement_window_days'] = max(pmap.duration_days - 2, 2)
            if pmap.swap_window_end_day:
                cfg['sku_window_days'] = max(pmap.swap_window_end_day, 15)
        return cfg

    @api.model
    def _bo_policy_start(self):
        """Desde cuándo BO aplica las reglas de los planes (parámetro del sistema)."""
        raw = self.env['ir.config_parameter'].sudo().get_param(brm.POLICY_PARAM)
        return brm.parse_policy_date(raw)

    @api.model
    def _bo_is_legacy_rental(self, start_dt):
        return brm.is_legacy(start_dt, self._bo_policy_start())

    @api.model
    def _bo_matching_cfg(self, contract, legacy):
        """Ventanas de calce: las del plan solo para arriendos desde la fecha de la política."""
        return brm.matching_cfg(None if legacy else self._bo_plan_cfg(contract), legacy)

    @api.model
    def _bo_orders_linked_to_rental(self, rental_id):
        """Órdenes (incluidas canceladas) que ya tienen este arriendo BO."""
        if not rental_id:
            return self.browse()
        or_terms = []
        for fname in ('x_bo_rental_id', 'x_studio_bo_rental_id', 'bo_rental_id'):
            if fname in self._fields:
                or_terms.append((fname, '=', rental_id))
        if 'x_bo_rental_links' in self._fields:
            or_terms.append(('x_bo_rental_links', 'ilike', rental_id))
        domain = self._bo_rental_base_domain() + ['|'] * (len(or_terms) - 1) + or_terms
        return self.search(domain, order='id asc')

    @api.model
    def _bo_find_order_for_rental(self, partner, start_dt, skus, qty, cfg, exclude_ids=()):
        """Orden real del cliente que corresponde al arriendo (o vacío), con el motivo del calce."""
        if not partner or not start_dt:
            return self.browse(), ''
        window = cfg.get('sku_window_days') or brm.DEFAULT_CFG['sku_window_days']
        domain = self._bo_rental_base_domain() + [
            ('partner_id', '=', partner.id),
            ('state', '!=', 'cancel'),
            ('rental_start_date', '>=', start_dt - timedelta(days=window)),
            ('rental_start_date', '<=', start_dt + timedelta(days=window)),
        ]
        if exclude_ids:
            domain.append(('id', 'not in', list(exclude_ids)))
        other_window = cfg.get('complement_window_days') or brm.DEFAULT_CFG['complement_window_days']
        scored = []
        for cand in self.search(domain, order='rental_start_date asc, id asc'):
            if self._bo_is_btl_order(cand):
                continue
            g_lines = self._bo_garment_lines(cand)
            if not g_lines:
                continue
            # Una orden que ya tiene el arriendo de otra entrega (p. ej. la Orden Inicial) no
            # recibe el swap aunque compartan las prendas que la clienta se quedó.
            if brm.is_other_delivery(self._bo_linked_rentals(cand), start_dt, other_window):
                continue
            days = abs((cand.rental_start_date - start_dt).total_seconds()) / 86400.0
            key = brm.score_candidate(
                skus,
                self._bo_product_codes(g_lines),
                days,
                int(sum(g_lines.mapped('product_uom_qty'))),
                int(qty or 0),
                cfg,
            )
            scored.append((key, cand))
        best, best_key = brm.pick_best(scored)
        if not best:
            return self.browse(), ''
        reason = brm.MATCH_REASONS.get(best_key[0], '')
        if best_key[0] == 0:
            reason = f"{reason} ({-best_key[1]} SKU)"
        return best, reason

    @api.model
    def _bo_has_bo_link(self, order):
        if order.x_bo_rental_links and order._bo_links():
            return True
        return any(
            getattr(order, fname, False)
            for fname in ('x_bo_rental_id', 'x_studio_bo_rental_id', 'bo_rental_id')
            if fname in order._fields
        )

    @api.model
    def _bo_linked_rentals(self, order):
        """[(estado, inicio)] de los arriendos BO ya vinculados a la orden.

        Sale de ``x_bo_rental_links``; una orden vinculada solo por el campo de ID (p. ej. a mano)
        usa su estado BO y, como fecha, la del arriendo en BO o el inicio de la orden.
        """
        out = []
        for info in (order._bo_links() or {}).values():
            when = (info or {}).get('start')
            try:
                when = fields.Datetime.to_datetime(when) if when else None
            except (TypeError, ValueError):
                when = None
            out.append(((info or {}).get('status') or '', when))
        if out:
            return out
        if any(getattr(order, fname, False) for fname in ('x_bo_rental_id', 'x_studio_bo_rental_id', 'bo_rental_id')
               if fname in order._fields):
            status = (getattr(order, 'x_bo_sync_status', False) or getattr(order, 'bo_rental_state', False) or '')
            bo_day = getattr(order, 'x_studio_bo_rental_order_date', False)
            when = fields.Datetime.to_datetime(bo_day) if bo_day else order.rental_start_date
            out.append((status, when))
        return out

    @api.model
    def _bo_find_odoo_only_order(self, partner, start_dt, return_dt, exclude_ids=()):
        """Orden real del cliente, sin ningún arriendo BO, cuyo período se superpone al arriendo.

        Se busca antes de crear una orden nueva o de completar o cancelar una de relleno: si Odoo ya
        registra un arriendo del cliente en esas fechas (cargado o cambiado en Odoo, p. ej. una
        influencer), se vincula en vez de duplicarlo. Las órdenes que ya tienen otro arriendo BO no cuentan (así un swap no se
        confunde con la orden anterior).
        """
        if not partner or not start_dt:
            return self.browse()
        domain = self._bo_rental_base_domain() + [
            ('partner_id', '=', partner.id),
            ('state', '!=', 'cancel'),
            ('rental_start_date', '<=', return_dt or start_dt),
            ('rental_return_date', '>=', start_dt),
        ]
        if exclude_ids:
            domain.append(('id', 'not in', list(exclude_ids)))
        cands = self.search(domain, order='rental_start_date asc, id asc').filtered(
            lambda o: not self._bo_is_btl_order(o)
            and not self._bo_has_bo_link(o)
            and self._bo_garment_lines(o)
        )
        if not cands:
            return self.browse()
        return min(cands, key=lambda o: abs((o.rental_start_date - start_dt).total_seconds()))

    @api.model
    def _bo_prev_rental_order(self, partner, before_dt, exclude_id=0):
        """Orden de arriendo anterior del cliente a la fecha del arriendo (sin BTL)."""
        if not partner:
            return self.browse()
        domain = self._bo_rental_base_domain() + [
            ('partner_id', '=', partner.id),
            ('state', '!=', 'cancel'),
            ('id', '!=', exclude_id or 0),
        ]
        if before_dt:
            domain.append(('rental_start_date', '<', before_dt))
        cands = self.search(domain, order='rental_start_date desc, id desc', limit=20)
        return cands.filtered(lambda o: not self._bo_is_btl_order(o))[:1]

    @api.model
    def _bo_order_cycle_value(self, order):
        return getattr(order, 'x_bo_cycle', False) or getattr(order, 'x_studio_ciclo', False) or ''

    @api.model
    def _bo_cycle_slot_for(self, contract, partner, start_dt, exclude_ids=()):
        """Bloque de la malla para la orden de un arriendo que parte en ``start_dt`` (UTC).

        Sale de la malla por boletas del cliente (oulalab.bo.plan.grid): el mes es el período de
        la boleta, la primera entrega del mes es la Orden Inicial y las siguientes, Swap de esa
        Inicial; el contrato es el del mes (``contract`` decide si dos contratos se traslapan).
        Si la entrega cae fuera de la malla, la regla anterior: el día del ciclo es la fecha de
        inicio del contrato OULAPLAN. Sin contrato con fecha de inicio, o sin fecha del arriendo,
        devuelve None y la orden se crea como antes (fechas de BO).
        """
        rental_day = local_day(start_dt)
        if not rental_day or not partner:
            return None
        slot = self.env['oulalab.bo.plan.grid']._slot_for_new_order(partner, rental_day, contract, exclude_ids)
        if slot:
            return slot
        anchor = getattr(contract, 'start_date', False) if contract else False
        if not anchor:
            return None
        k = cycle_of_delivery(anchor, rental_day)
        blocks = cycle_blocks(anchor, k)
        own_from, own_to = cycle_owner_window(anchor, k)
        domain = self._bo_rental_base_domain() + [
            ('partner_id', '=', partner.id),
            ('state', '!=', 'cancel'),
            ('rental_start_date', '>=', local_day_start_utc(own_from)),
            ('rental_start_date', '<', local_day_start_utc(own_to)),
        ]
        if exclude_ids:
            domain.append(('id', 'not in', list(exclude_ids)))
        if 'x_studio_suscripcion_id' in self._fields:
            f_sub = self._fields['x_studio_suscripcion_id']
            sub_val = contract.id if f_sub.type == 'many2one' else contract.name
            domain += ['|', ('x_studio_suscripcion_id', '=', False), ('x_studio_suscripcion_id', '=', sub_val)]
        in_cycle = self.search(domain, order='rental_start_date asc, id asc').filtered(
            lambda o: not self._bo_is_btl_order(o)
        )
        ciclo, start_d, end_d, _blocks = cycle_slot(anchor, rental_day, len(in_cycle))
        prev = self.browse()
        if ciclo == CYCLE_SWAP:
            prev = in_cycle.filtered(lambda o: self._bo_order_cycle_value(o) == CYCLE_INITIAL)[:1] or in_cycle[:1]
        start_utc, end_utc = cycle_window_utc(start_d, end_d)
        return {
            'ciclo': ciclo,
            'prev': prev,
            'start': start_utc,
            'end': end_utc,
            'cycle': blocks['cycle'],
            'extra': len(in_cycle) >= 2,
        }

    @api.model
    def _bo_cycle_slot_text(self, slot):
        """' como Swap (21-12-2026 a 04-01-2027), Orden Anterior RO-...' para la bandeja de revisión."""
        if not slot:
            return ''
        start_d, end_d = local_day(slot['start']), local_day(slot['end'])
        txt = f" como {slot['ciclo']} ({start_d:%d-%m-%Y} a {end_d:%d-%m-%Y}"
        if slot['prev']:
            txt += f", Orden Anterior {slot['prev'].name}"
        txt += ')'
        if slot['extra']:
            txt += '; ya hay Swap en este ciclo: revisar si es una entrega extra'
        return txt

    @api.model
    def _bo_cycle_vals(self, slot):
        """Campos de ciclo, orden anterior y malla de una orden según su bloque."""
        vals = {
            'x_studio_ciclo': slot['ciclo'],
            'x_bo_cycle': slot['ciclo'],
            'x_bo_malla_start': slot['start'],
            'x_bo_malla_end': slot['end'],
            'rental_start_date': slot['start'],
            'rental_return_date': slot['end'],
        }
        if slot['prev']:
            vals['x_studio_orden_anterior'] = slot['prev'].id
            vals['x_bo_prev_order_id'] = slot['prev'].id
        if slot.get('contract'):
            vals['x_studio_suscripcion_id'] = slot['contract'].id
        return {k: v for k, v in vals.items() if k in self._fields}

    # ------------------------------------------------------------------
    # Escritura
    # ------------------------------------------------------------------
    def _bo_link_rental(self, rental_id, info):
        """Agrega o actualiza un arriendo BO en la orden (y lo deja como principal si no hay)."""
        self.ensure_one()
        if not rental_id:
            return
        links = self._bo_links()
        entry = dict(links.get(rental_id) or {})
        for key, val in (info or {}).items():
            if val not in (None, '', []):
                entry[key] = val
        links[rental_id] = entry
        vals = {
            'x_bo_rental_links': brm.dump_links(links),
            'x_bo_order_codes': brm.merge_codes(self.x_bo_order_codes, entry.get('orders') or []) or False,
        }
        if not self.x_bo_rental_id:
            vals['x_bo_rental_id'] = rental_id
            for fname in ('x_studio_bo_rental_id', 'bo_rental_id'):
                if fname in self._fields:
                    vals[fname] = rental_id
        if 'bo_rental_state' in self._fields and self.x_bo_rental_id in (False, rental_id) and entry.get('status'):
            vals['bo_rental_state'] = entry['status']
        self.write(vals)

    def _bo_unlink_rental(self, rental_id):
        self.ensure_one()
        links = self._bo_links()
        links.pop(rental_id, None)
        vals = {'x_bo_rental_links': brm.dump_links(links) if links else False}
        if self.x_bo_rental_id == rental_id:
            new_primary = sorted(links)[0] if links else False
            vals['x_bo_rental_id'] = new_primary
            for fname in ('x_studio_bo_rental_id', 'bo_rental_id'):
                if fname in self._fields:
                    vals[fname] = new_primary
        self.write(vals)

    @api.model
    def _bo_garment_line_commands(self, items, exclude_product_ids=()):
        """Comandos (0, 0, vals) con la unidad física disponible de cada SKU BO."""
        ProductTmpl = self.env['product.template']
        has_rental = 'is_rental' in self.env['sale.order.line']._fields
        used = set(exclude_product_ids or ())
        cmds, notes = [], []
        for item in items or []:
            prod, _is_avail, sel_msg = ProductTmpl._select_available_unit_for_bo_sku(
                bo_sku=item['sku'],
                garment_name=item.get('name') or item['sku'],
                qty_needed=1.0,
                preferred_product_ids=None,
            )
            if not prod or prod.id in used:
                notes.append(sel_msg or f"Sin unidad libre para SKU {item['sku']}.")
                continue
            used.add(prod.id)
            vals = {
                'product_id': prod.id,
                'name': f"[{prod.default_code}] {item.get('name') or item['sku']}" if prod.default_code
                        else (item.get('name') or prod.display_name),
                'product_uom_qty': 1.0,
                # Órdenes de plan: valor 0 vía descuento global 100% sobre el precio
                # de lista (preserva el valor que la suscripción está cubriendo).
                'price_unit': prod.lst_price,
                'discount': 100.0,
            }
            if has_rental:
                vals['is_rental'] = True
            cmds.append((0, 0, vals))
        return cmds, notes

    def _bo_add_garments(self, items):
        """Agrega a la orden (no entregada) las prendas BO que falten y anula el relleno."""
        self.ensure_one()
        g_lines = self._bo_garment_lines(self)
        codes = self._bo_product_codes(g_lines)
        missing = [it for it in items or [] if not brm.sku_matches(it['sku'], codes)]
        cmds, notes = self._bo_garment_line_commands(missing, exclude_product_ids=g_lines.mapped('product_id').ids)
        placeholders = self._bo_placeholder_lines(self)
        if not cmds:
            return notes
        if placeholders:
            if self.state in ('draft', 'sent'):
                cmds += [(2, line.id) for line in placeholders]
            else:
                cmds += [(1, line.id, {'product_uom_qty': 0.0}) for line in placeholders]
        self.write({'order_line': cmds})
        if self.state == 'sale':
            self._trigger_physical_stock_reservation()
        return notes

    @api.model
    def _bo_cancel_order(self, order, reason):
        if not order or order.state == 'cancel':
            return
        order.with_context(disable_cancel_warning=True)._action_cancel()
        order.message_post(body=Markup('<b>Sync BO (arriendos):</b> ') + reason)

    @api.model
    def _bo_has_real_placeholder(self, order):
        """Relleno antiguo: línea 'Arriendo BO (N prendas)' con una prenda real (no el servicio)."""
        return any(line.product_id.type != 'service' for line in self._bo_placeholder_lines(order))

    @api.model
    def _bo_reset_placeholder_to_service(self, order, qty, reason):
        """Libera la prenda real usada como relleno: cancela, vuelve a presupuesto y deja el servicio."""
        ph_lines = self._bo_placeholder_lines(order)
        qty = qty or int(sum(ph_lines.mapped('product_uom_qty'))) or 1
        self._bo_cancel_order(order, reason)
        order.action_draft()
        service = self._bo_fallback_product(create=True)
        line_vals = {
            'product_id': service.id,
            'name': f"{brm.PLACEHOLDER_LINE_PREFIX}{int(qty)} prendas)",
            'product_uom_qty': qty,
            # Órdenes de plan: valor 0 vía descuento global 100% sobre el precio de lista.
            'price_unit': service.lst_price,
            'discount': 100.0,
        }
        if 'is_rental' in self.env['sale.order.line']._fields:
            line_vals['is_rental'] = True
        order.write({'order_line': [(2, line.id) for line in ph_lines] + [(0, 0, line_vals)]})

    def _bo_post_note(self, body, activity_summary=False):
        """Nota interna de la sincronización y, si se indica, una actividad para revisar la orden."""
        self.ensure_one()
        note = Markup('<b>Sync BO (arriendos):</b> ') + body
        self.message_post(body=note, message_type='comment', subtype_xmlid='mail.mt_note')
        if activity_summary:
            try:
                with self.env.cr.savepoint():
                    self.activity_schedule(
                        'mail.mail_activity_data_todo',
                        summary=activity_summary,
                        note=note,
                        user_id=self.user_id.id or self.env.uid,
                    )
            except Exception as err:  # la actividad es un aviso: nunca debe frenar la sincronización
                _logger.warning("No se pudo crear la actividad en %s: %s", self.name, err)

    def _bo_report_real_order(self, rental_id, status, legacy, how, new_link, prev_status, delivered,
                              skus, start_dt):
        """Orden real: Odoo manda. No se cambia nada; solo se informan las diferencias con BO."""
        self.ensure_one()
        notes = []
        missing = brm.missing_skus(skus, self._bo_product_codes(self._bo_garment_lines(self)))
        if missing:
            notes.append(f"prendas BO que no están en la orden: {', '.join(missing)}")
        if start_dt and self.rental_start_date:
            # Las órdenes van en la malla del ciclo: el arriendo BO puede partir antes del bloque
            # (un swap anticipado o la Inicial el día de cobro). Solo se informa si cae fuera.
            earliest = self.rental_start_date - timedelta(days=CYCLE_INITIAL_DAYS + 2)
            latest = self.rental_return_date or self.rental_start_date
            if start_dt < earliest or start_dt > latest:
                notes.append(f"BO informa inicio {start_dt:%d-%m-%Y}; la orden {self.rental_start_date:%d-%m-%Y}")
        if status in brm.CANCELLED_STATES:
            notes.append('BO lo informa cancelado; la orden se mantiene (Odoo manda)')
        if legacy:
            return notes
        if brm.needs_cancel_review(prev_status, status, delivered, self._bo_links()):
            self._bo_post_note(
                f"BO informa cancelado el arriendo {rental_id} (calce por {how}). La orden no se ha "
                "entregado y no se canceló automáticamente porque Odoo es la fuente de verdad: revisar "
                "si corresponde cancelarla.",
                activity_summary=f"Revisar: arriendo BO {rental_id} cancelado",
            )
            notes.append('se dejó una actividad para revisarla')
        elif new_link:
            body = f"Arriendo BO {rental_id} vinculado a esta orden (calce por {how}); estado en BO: {status}."
            if missing:
                body += f" Prendas BO que no están en la orden: {', '.join(missing)}."
            body += " La orden no se modificó."
            self._bo_post_note(body)
        return notes

    def _bo_apply_placeholder_action(self, rental_id, status, legacy, line_items, current, delivered, qty):
        """Orden de relleno (sin prendas reales): se completa, queda en presupuesto o se cancela.

        Devuelve (acción, notas); la acción es la de ``brm.decide_for_placeholder``.
        """
        self.ensure_one()
        action = brm.decide_for_placeholder(status, legacy, bool(line_items), current, delivered)
        notes = []
        if action == 'fill':
            notes = self._bo_add_garments(line_items)
            if self._bo_garment_lines(self):
                if self.state in ('draft', 'sent'):
                    self.with_context(default_plan_id=False).action_confirm()
                return action, notes + ['orden de relleno completada con las prendas BO']
            # Sin unidad libre para las prendas: queda como relleno, sin reservar una prenda real.
            action = 'quotation'
        if action == 'quotation':
            if self._bo_has_real_placeholder(self):
                self._bo_reset_placeholder_to_service(
                    self, qty,
                    'Se libera la prenda usada como relleno; la orden queda en presupuesto hasta que '
                    'BO informe las prendas del arriendo.',
                )
                return action, notes + ['prenda de relleno liberada; queda en presupuesto']
            return 'wait', notes + ['orden de relleno en espera de las prendas BO']
        if action == 'cancel_gap':
            why = 'anterior a la fecha de la política de BO' if legacy else f"arriendo en estado {status or '?'}"
            self._bo_cancel_order(self, (
                f"Orden de relleno (gap) del arriendo BO {rental_id or ''}: {why} y no se encontró su orden "
                "real en Odoo; queda cancelada para trazabilidad."
            ))
            return action, ['orden de relleno cancelada (gap)']
        return action, []

    @api.model
    def _bo_complete_orders_from_snapshot(self, snap):
        """Cuando llega (o cambia) un pedido BO vinculado a un arriendo, lo anota en su orden.

        Solo agrega la referencia del pedido. Las prendas de una orden de relleno las completa el
        importador de arriendos (que corre después de los pedidos y antes busca la orden real del
        arriendo, para no duplicarla). Las órdenes reales no se tocan: Odoo es la fuente de verdad.
        """
        if not snap or not snap.rental_id:
            return
        orders = self._bo_orders_linked_to_rental(snap.rental_id).filtered(lambda o: o.state != 'cancel')
        for order in orders:
            order._bo_link_rental(snap.rental_id, {'orders': [snap.order_code]})
            if not order.x_bo_order_code:
                vals = {'x_bo_order_code': snap.order_code}
                if 'bo_order_ref' in order._fields:
                    vals['bo_order_ref'] = snap.order_code
                order.write(vals)

    # ------------------------------------------------------------------
    # Reparación de órdenes con prenda real usada como relleno
    # ------------------------------------------------------------------
    def action_bo_repair_placeholder_rentals(self):
        """Re-vincula los arriendos a su orden real y cancela las órdenes de relleno.

        Aplica a las órdenes seleccionadas (o, si no hay selección, a todas) que solo tienen
        líneas de relleno ("Arriendo BO (N prendas)" o el servicio de relleno). Las órdenes con
        prendas reales nunca se tocan (Odoo es la fuente de verdad):
          * si existe la orden real del arriendo -> se le vincula el arriendo (sin cambiarla) y la
            de relleno se cancela;
          * si el arriendo es anterior a la política de BO, está cancelado o terminado -> se
            cancela (orden gap);
          * si el arriendo está vigente y BO ya trae sus prendas -> se completa con las prendas;
          * si está vigente sin prendas (o vencido) -> se cancela, vuelve a presupuesto y se
            reemplaza la prenda usada como relleno por el servicio de relleno.
        """
        SaleOrder = self.env['sale.order']
        Snapshot = self.env['oulalab.bo.order.snapshot']
        fallback = SaleOrder._bo_fallback_product()
        if self:
            orders = self
        else:
            line_domain = [('name', '=like', brm.PLACEHOLDER_LINE_PREFIX + '%')]
            if fallback:
                line_domain = ['|', ('product_id', '=', fallback.id)] + line_domain
            orders = self.env['sale.order.line'].search(line_domain).order_id
        orders = orders.filtered(
            lambda o: o.state != 'cancel' and SaleOrder._bo_placeholder_lines(o) and not SaleOrder._bo_garment_lines(o)
        )
        stats = defaultdict(int)
        details = []
        now = fields.Datetime.now()
        for order in orders:
            rid = order.x_bo_rental_id
            entry = order._bo_links().get(rid) or {}
            status = (entry.get('status') or (order.x_bo_sync_status or '').split('|')[0] or '').lower()
            start_dt = fields.Datetime.to_datetime(entry.get('start')) or order.rental_start_date
            return_dt = fields.Datetime.to_datetime(entry.get('return')) or order.rental_return_date
            legacy = SaleOrder._bo_is_legacy_rental(start_dt)
            snaps = Snapshot.get_for_rental(rid)
            match_items = snaps._bo_items()
            line_items = snaps._bo_items(confident_only=True)
            ph_lines = SaleOrder._bo_placeholder_lines(order)
            qty = int(sum(ph_lines.mapped('product_uom_qty'))) or 1
            contract = getattr(order, 'x_studio_suscripcion_id', False) \
                or SaleOrder._find_oulaplan_contract(partner=order.partner_id)
            cfg = SaleOrder._bo_matching_cfg(contract, legacy)
            real, why = SaleOrder._bo_find_order_for_rental(
                order.partner_id, start_dt,
                [i['sku'] for i in match_items], qty, cfg, exclude_ids=[order.id],
            )
            by_period = False
            if not real and not legacy:
                real = SaleOrder._bo_find_odoo_only_order(order.partner_id, start_dt, return_dt, exclude_ids=[order.id])
                why, by_period = (brm.MATCH_REASONS[3], True) if real else ('', False)
            if real:
                if by_period:
                    real._bo_post_note(
                        f"Arriendo BO {rid or ''} vinculado a esta orden desde la orden de relleno {order.name} "
                        f"({why}): revisar que corresponda. La orden no se modificó."
                    )
                if rid:
                    real._bo_link_rental(rid, {
                        'status': status, 'prendas': qty, 'orders': snaps.mapped('order_code'),
                        'start': fields.Datetime.to_string(start_dt) if start_dt else '',
                        'return': fields.Datetime.to_string(return_dt) if return_dt else '',
                    })
                    order._bo_unlink_rental(rid)
                SaleOrder._bo_cancel_order(order, f"Duplicado: el arriendo BO {rid or ''} corresponde a {real.name} ({why}).")
                stats['merged'] += 1
                details.append(f"{order.name} -> {real.name}")
                continue
            action, _notes = order._bo_apply_placeholder_action(
                rid, status, legacy, line_items, brm.is_current(return_dt, now),
                SaleOrder._bo_order_delivered(order), qty,
            )
            if action == 'fill':
                stats['completed'] += 1
                details.append(f"{order.name}: completada con prendas BO")
            elif action == 'quotation':
                stats['draft'] += 1
                details.append(f"{order.name}: a presupuesto (arriendo vigente sin prendas)")
            elif action == 'cancel_gap':
                stats['gap'] += 1
                details.append(f"{order.name}: cancelada (gap{', anterior a la política' if legacy else ''})")
            else:
                stats['kept'] += 1
                details.append(f"{order.name}: sin cambios")

        summary = (
            f"Revisadas: {len(orders)} | Duplicadas canceladas: {stats['merged']} | "
            f"Completadas: {stats['completed']} | A presupuesto: {stats['draft']} | Gap canceladas: {stats['gap']} | "
            f"Sin cambios: {stats['kept']}"
        )
        if details:
            summary += "\n" + "\n".join(details[:40])
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Reparación de órdenes de arriendo BO',
                'message': summary,
                'sticky': True,
                'type': 'success' if orders else 'info',
            },
        }
