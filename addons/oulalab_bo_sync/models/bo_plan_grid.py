# -*- coding: utf-8 -*-
"""Malla de ciclos por boletas (17-dic-2026).

El mes del plan de cada orden de arriendo sale del período de la boleta de ese mes (glosa
"1 mes 20-10-2026 hasta 19-11-2026"), no de la fecha de inicio del contrato: el día de cobro se
corre de un mes a otro (16-05, 17-06, 18-07...). Con esa malla el motor:

* deja la primera entrega de cada mes como Orden Inicial y las siguientes como Swap, con su
  Orden Anterior y el contrato OULAPLAN del mes (si la Inicial del mes quedó sin usar, la primera
  entrega es un Swap de la entrega real anterior);
* en cada mes pagado (boleta emitida y no anulada por nota de crédito) cubre con una orden "gap"
  cancelada el bloque de la Inicial o del Swap que terminó sin orden. Una orden cancelada que ya
  esté en ese cupo del mes (p. ej. una gap hecha a mano) lo cubre y no se crea otra;
* borra las gaps que creó él mismo cuando después llega la orden real de ese cupo.

No cambia fechas, prendas ni estado de las órdenes reales. Lo corren el cron diario y la carga
del sync según el parámetro ``oulalab_bo_sync.plan_grid_mode``: ``off`` (nada), ``simulate``
(solo el informe en el registro de sincronización) o ``apply``. Con
``oulalab_bo_sync.plan_grid_since`` (AAAA-MM-DD) solo toca los meses que parten desde esa fecha.
"""

import logging
import re
from collections import Counter, defaultdict
from datetime import date, timedelta

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError

from . import bo_sync_rules as rules

_logger = logging.getLogger(__name__)

MODE_PARAM = 'oulalab_bo_sync.plan_grid_mode'
SINCE_PARAM = 'oulalab_bo_sync.plan_grid_since'
MODES = ('off', 'simulate', 'apply')
# Meses estimados hacia adelante en los contratos vigentes (para las entregas que vienen).
HORIZON_DAYS = 45


class OulalabBoPlanGrid(models.AbstractModel):
    _name = 'oulalab.bo.plan.grid'
    _description = 'Malla de ciclos OULAPLAN por boletas'

    # ------------------------------------------------------------------
    # Datos
    # ------------------------------------------------------------------
    @api.model
    def _today(self):
        return rules.local_day(fields.Datetime.now())

    @api.model
    def _contracts_of(self, partner_ids):
        if not partner_ids:
            return self.env['sale.order']
        return self.env['sale.order'].sudo().search([
            ('partner_id', 'in', list(partner_ids)),
            ('is_subscription', '=', True),
            ('name', '=ilike', 'OULAPLAN-%'),
            ('state', '!=', 'cancel'),
        ], order='start_date asc, id asc')

    @api.model
    def _billed_of(self, contracts, partner_ids):
        """{cliente: [(id del contrato o None, inicio, fin, pagado)]}: un mes por línea de boleta
        (o borrador) del plan. Las líneas sin vínculo al contrato cuentan si son del cliente y
        traen la glosa del período; una boleta del plan sin glosa cuenta para el mes de su fecha."""
        if not contracts and not partner_ids:
            return {}
        domain = [
            ('display_type', '=', 'product'),
            ('move_id.move_type', '=', 'out_invoice'),
            ('parent_state', 'in', ('posted', 'draft')),
        ]
        linked = [('sale_line_ids.order_id', 'in', contracts.ids)]
        loose = ['&', ('sale_line_ids', '=', False), ('move_id.partner_id', 'in', list(partner_ids))]
        if contracts and partner_ids:
            domain += ['|'] + linked + loose
        else:
            domain += linked if contracts else loose
        lines = self.env['account.move.line'].sudo().search(domain)
        refunded = defaultdict(float)
        if lines:
            for credit in self.env['account.move'].sudo().search([
                ('move_type', '=', 'out_refund'),
                ('state', '=', 'posted'),
                ('reversed_entry_id', 'in', lines.move_id.ids),
            ]):
                refunded[credit.reversed_entry_id.id] += credit.amount_total
        out = defaultdict(list)
        for line in lines:
            move = line.move_id
            contract = line.sale_line_ids.order_id.filtered(lambda o: o in contracts)[:1]
            period = rules.plan_glosa_period(line.name)
            if not period:
                day = move.invoice_date or line.date
                product = line.product_id.product_tmpl_id
                if not contract or not contract.start_date or not day \
                        or not getattr(product, 'recurring_invoice', False):
                    continue
                k = rules.cycle_index(contract.start_date, day)
                period = (rules.cycle_add_months(contract.start_date, k),
                          rules.cycle_add_months(contract.start_date, k + 1) - timedelta(days=1))
            # Pagado: boleta emitida y no anulada entera por notas de crédito (un canje en $0 cuenta).
            paid = move.state == 'posted' and (
                not move.amount_total or refunded[move.id] < move.amount_total - 0.5)
            partner_id = contract.partner_id.id if contract else move.partner_id.id
            out[partner_id].append((contract.id if contract else None, period[0], period[1], paid))
        return out

    @api.model
    def _timelines(self, partner_ids, today=None):
        """{cliente: [(contrato, mes)]}: los meses de todos sus contratos OULAPLAN, en orden."""
        partner_ids = {pid for pid in (partner_ids or ()) if pid}
        if not partner_ids:
            return {}
        until = (today or self._today()) + timedelta(days=HORIZON_DAYS)
        contracts = self._contracts_of(partner_ids)
        billed = self._billed_of(contracts, partner_ids)
        out = {}
        for pid in partner_ids:
            own = contracts.filtered(lambda c, pid=pid: c.partner_id.id == pid)
            if not own:
                continue
            spans = [(c.id, c.start_date or None, c.end_date or None) for c in own]
            assigned = rules.plan_assign_billed(spans, billed.get(pid, []))
            timeline = []
            for contract in own:
                for period in rules.plan_periods(contract.start_date or None, contract.end_date or None,
                                                 assigned.get(contract.id, []), until):
                    timeline.append((contract, period))
            timeline.sort(key=lambda cp: (cp[1]['start'], cp[0].id))
            out[pid] = timeline
        return out

    @api.model
    def _grid_orders(self, partner_ids):
        """Órdenes de arriendo TCN de los clientes que cuentan en la malla: confirmadas y
        canceladas (los presupuestos no ocupan cupos)."""
        SO = self.env['sale.order'].sudo()
        if not partner_ids:
            return SO
        orders = SO.search(SO._bo_rental_base_domain() + [
            ('partner_id', 'in', list(partner_ids)),
            ('state', 'in', ('sale', 'done', 'cancel')),
            ('rental_start_date', '!=', False),
        ], order='rental_start_date asc, id asc')
        return orders.filtered(lambda o: not SO._bo_is_btl_order(o))

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @api.model
    def _plan_code(self, contract, month):
        found = re.search(r'(\d+)\s*$', contract.name or '')
        number = found.group(1) if found else str(contract.id)
        return f"SOP{number}-M{month:03d}"

    @api.model
    def _order_contract(self, order):
        if 'x_studio_suscripcion_id' not in order._fields:
            return self.env['sale.order']
        value = order.x_studio_suscripcion_id
        return value if isinstance(value, models.BaseModel) else self.env['sale.order']

    @api.model
    def _order_cycle(self, order):
        return (getattr(order, 'x_studio_ciclo', False) or getattr(order, 'x_bo_cycle', False) or '')

    @api.model
    def _order_prev(self, order):
        prev = getattr(order, 'x_studio_orden_anterior', False) if 'x_studio_orden_anterior' in order._fields \
            else False
        return prev or getattr(order, 'x_bo_prev_order_id', False) or self.env['sale.order']

    @api.model
    def _keys(self, timeline):
        return [(contract.id, period) for contract, period in timeline]

    @api.model
    def _plan_month_of(self, order, day, timeline):
        """(contrato, n.º de mes) de una orden: el mes de la malla por boletas que recibe su
        entrega; fuera de los contratos, la regla anterior (mes desde el inicio del contrato)."""
        linked = self._order_contract(order)
        if timeline and day:
            i = rules.plan_find_period(self._keys(timeline), day, prefer_key=linked.id or None)
            if i is not None:
                contract, period = timeline[i]
                return contract, period['month']
        contract = order._bo_plan_contract(day) if day else linked
        if contract and contract.start_date and day:
            return contract, rules.cycle_of_delivery(contract.start_date, day) + 1
        return self.env['sale.order'], 0

    # ------------------------------------------------------------------
    # Orden nueva del sync
    # ------------------------------------------------------------------
    @api.model
    def _slot_for_new_order(self, partner, day, prefer_contract=None, exclude_ids=()):
        """Ciclo, orden anterior, bloque y contrato de una orden nueva para una entrega del día
        local `day`, según la malla por boletas del cliente (None si la entrega cae fuera)."""
        if not partner or not day:
            return None
        timeline = self._timelines({partner.id}).get(partner.id)
        if not timeline:
            return None
        keys = self._keys(timeline)
        i = rules.plan_find_period(keys, day, prefer_key=prefer_contract.id if prefer_contract else None)
        if i is None:
            return None
        contract, period = timeline[i]
        skip = set(exclude_ids or ())
        month, reals = [], []
        for order in self._grid_orders({partner.id}):
            if order.id in skip:
                continue
            o_day = rules.local_day(order.rental_start_date)
            if order.state != 'cancel':
                reals.append((o_day, order.id))
            if rules.plan_find_period(keys, o_day, prefer_key=self._order_contract(order).id or None) == i:
                month.append({'id': order.id, 'day': o_day, 'cancelled': order.state == 'cancel',
                              'cycle': self._order_cycle(order), 'gap': bool(order.x_bo_plan_gap)})
        new = {'id': 0, 'day': day, 'cancelled': False, 'cycle': '', 'gap': False}
        blocks = rules.plan_period_blocks(period)
        slots = rules.plan_month_slots(blocks, month + [new], period['paid'], self._today())
        days = {item['id']: item['day'] for item in month + [new] if not item['cancelled']}
        targets, _gap_prev = rules.plan_month_targets(slots, days, reals + [(day, 0)])
        cycle, prev = targets.get(0, (rules.CYCLE_INITIAL, None))
        SO = self.env['sale.order']
        prev_rec = SO.browse(prev) if isinstance(prev, int) and prev else SO
        # Fechas del bloque de la mitad en que retira (una Inicial tardía no queda con fechas pasadas).
        if cycle == rules.CYCLE_INITIAL and day < blocks['swap'][0]:
            start_d, end_d = blocks['initial']
        else:
            start_d, end_d = blocks['swap']
        start_utc, end_utc = rules.cycle_window_utc(start_d, end_d)
        return {
            'ciclo': cycle,
            'prev': prev_rec,
            'start': start_utc,
            'end': end_utc,
            'cycle': period['month'] - 1,
            'extra': sum(1 for item in month if not item['cancelled']) >= 2,
            'contract': contract,
            'code': self._plan_code(contract, period['month']),
        }

    # ------------------------------------------------------------------
    # Motor
    # ------------------------------------------------------------------
    @api.model
    def _fix_vals(self, order, contract, cycle, prev):
        """(vals, cambios visibles) para dejar la orden con su ciclo, orden anterior y contrato.
        prev: id, 'new' (la gap Inicial que se crea en el mes) o None."""
        vals, changes = {}, []
        visible_cycle = getattr(order, 'x_studio_ciclo', False) if 'x_studio_ciclo' in order._fields \
            else getattr(order, 'x_bo_cycle', False)
        if (visible_cycle or '') != cycle:
            changes.append(('ciclo', visible_cycle or '—', cycle))
        for fname in ('x_studio_ciclo', 'x_bo_cycle'):
            if fname in order._fields and (getattr(order, fname) or '') != cycle:
                vals[fname] = cycle
        if prev != 'new':
            want = prev or False
            visible_prev = self._order_prev(order)
            if (visible_prev.id or False) != want:
                target = self.env['sale.order'].browse(want) if want else False
                changes.append(('anterior', visible_prev.name or '—', target.name if target else '—'))
            for fname in ('x_studio_orden_anterior', 'x_bo_prev_order_id'):
                if fname in order._fields and (getattr(order, fname).id or False) != want:
                    vals[fname] = want
        else:
            changes.append(('anterior', self._order_prev(order).name or '—', 'gap Inicial nueva'))
        if 'x_studio_suscripcion_id' in order._fields and self._order_contract(order) != contract:
            changes.append(('contrato', self._order_contract(order).name or '—', contract.name))
            vals['x_studio_suscripcion_id'] = contract.id
        return vals, changes

    @api.model
    def _plan_partner(self, timeline, orders, today, since=None):
        """Acciones de la malla de un cliente, en el orden en que se aplican:
        {'kind': 'gap' | 'fix' | 'drop', 'month': i, 'code': ..., ...}."""
        actions = []
        if not timeline:
            return actions
        keys = self._keys(timeline)
        contract_ids = {contract.id for contract, _period in timeline}
        by_month = defaultdict(list)
        reals = []
        orphans = []
        for order in orders:
            day = rules.local_day(order.rental_start_date)
            if order.state != 'cancel':
                reals.append((day, order.id))
            i = rules.plan_find_period(keys, day, prefer_key=self._order_contract(order).id or None)
            if i is not None:
                by_month[i].append((order, day))
            elif (order.state == 'cancel' and order.x_bo_plan_gap
                    and self._order_contract(order).id in contract_ids and not (since and day < since)):
                # Gap del motor que no cae en ningún mes de sus contratos (p. ej. la de un Swap sin
                # cupo en el último mes de un contrato que terminó): no cubre ningún bloque.
                orphans.append(order)
        for i, (contract, period) in enumerate(timeline):
            if since and period['start'] < since:
                continue
            month = by_month.get(i, [])
            items = [{'id': o.id, 'day': day, 'cancelled': o.state == 'cancel',
                      'cycle': self._order_cycle(o), 'gap': bool(o.x_bo_plan_gap)} for o, day in month]
            blocks = rules.plan_period_blocks(period)
            slots = rules.plan_month_slots(blocks, items, period['paid'], today)
            days = {o.id: day for o, day in month if o.state != 'cancel'}
            targets, gap_swap_prev = rules.plan_month_targets(slots, days, reals)
            recs = {o.id: o for o, _day in month}
            code = self._plan_code(contract, period['month'])
            for cycle, start_d, end_d in slots['new_gaps']:
                actions.append({
                    'kind': 'gap', 'month': i, 'code': code, 'contract': contract, 'cycle': cycle,
                    'start': start_d, 'end': end_d,
                    'prev': gap_swap_prev if cycle == rules.CYCLE_SWAP else None,
                })
            for oid, (cycle, prev) in targets.items():
                vals, changes = self._fix_vals(recs[oid], contract, cycle, prev)
                if vals or prev == 'new':
                    actions.append({'kind': 'fix', 'month': i, 'code': code, 'order': recs[oid],
                                    'vals': vals, 'prev_new': prev == 'new', 'changes': changes,
                                    'kept_gap': oid in slots['kept_gaps']})
            for gid in slots['obsolete_gaps']:
                actions.append({'kind': 'drop', 'month': i, 'code': code, 'order': recs[gid]})
        for order in orphans:
            actions.append({'kind': 'drop', 'month': None, 'order': order,
                            'code': order.x_bo_plan_month_code or 'fuera de la malla'})
        return actions

    @api.model
    def _gap_vals(self, contract, cycle, start_d, end_d, prev):
        SO = self.env['sale.order']
        start_utc, end_utc = rules.cycle_window_utc(start_d, end_d)
        vals = {
            'partner_id': contract.partner_id.id,
            'is_rental_order': True,
            'is_subscription': False,
            'plan_id': False,
            'date_order': start_utc,
            'rental_start_date': start_utc,
            'rental_return_date': end_utc,
            'origin': rules.PLAN_GAP_ORIGIN,
            'x_bo_plan_gap': True,
            'x_studio_suscripcion_id': contract.id,
            'x_studio_ciclo': cycle,
            'x_bo_cycle': cycle,
            'x_bo_malla_start': start_utc,
            'x_bo_malla_end': end_utc,
        }
        if prev:
            vals['x_studio_orden_anterior'] = prev.id
            vals['x_bo_prev_order_id'] = prev.id
        return {k: v for k, v in vals.items() if k in SO._fields}

    @api.model
    def _apply_actions(self, actions):
        """Aplica las acciones de un cliente. Devuelve las órdenes gap creadas."""
        SO = self.env['sale.order'].sudo()
        new_initial = {}
        created = SO
        for act in actions:
            if act['kind'] == 'gap':
                prev = act['prev']
                if prev == 'new':
                    prev = new_initial.get(act['month'])
                elif prev:
                    prev = SO.browse(prev)
                order = SO.create(self._gap_vals(act['contract'], act['cycle'], act['start'], act['end'], prev))
                order.with_context(disable_cancel_warning=True)._action_cancel()
                order.message_post(body=Markup(
                    '<b>Malla del plan:</b> orden gap cancelada. El bloque {} del {} al {} de {} '
                    'terminó sin orden.').format(act['cycle'], act['start'].strftime('%d-%m-%Y'),
                                                 act['end'].strftime('%d-%m-%Y'), act['code']))
                if act['cycle'] == rules.CYCLE_INITIAL:
                    new_initial[act['month']] = order
                created |= order
            elif act['kind'] == 'fix':
                vals = dict(act['vals'])
                if act['prev_new'] and new_initial.get(act['month']):
                    for fname in ('x_studio_orden_anterior', 'x_bo_prev_order_id'):
                        if fname in act['order']._fields:
                            vals[fname] = new_initial[act['month']].id
                if vals:
                    act['order'].write(vals)
            elif act['kind'] == 'drop':
                order = act['order']
                if order.exists() and order.state == 'cancel' and order.x_bo_plan_gap:
                    order.unlink()
        return created

    @api.model
    def _plan_month_changes(self, partner_ids, timelines):
        """[(orden, código actual, código nuevo)] del Mes del Plan de las órdenes de arriendo."""
        SO = self.env['sale.order'].sudo()
        out = []
        if not partner_ids:
            return out
        for order in SO.search(SO._bo_rental_base_domain() + [('partner_id', 'in', list(partner_ids))]):
            day = rules.local_day(order.rental_start_date)
            if not day or SO._bo_is_btl_order(order):
                continue
            contract, month = self._plan_month_of(order, day, timelines.get(order.partner_id.id))
            code = self._plan_code(contract, month) if contract and month else False
            if (code or False) != (order.x_bo_plan_month_code or False):
                out.append((order, order.x_bo_plan_month_code or '', code or ''))
        return out

    @api.model
    def _report_lines(self, partner, actions, mes_changes):
        lines = []
        gaps = [a for a in actions if a['kind'] == 'gap']
        fixes = [a for a in actions if a['kind'] == 'fix' and a['changes']]
        drops = [a for a in actions if a['kind'] == 'drop']
        if not (gaps or fixes or drops or mes_changes):
            return lines
        lines.append(f"{partner.display_name}: {len(gaps)} gap(s), {len(fixes)} orden(es) a corregir"
                     + (f", {len(drops)} gap(s) sobrantes" if drops else '')
                     + (f", {len(mes_changes)} cambio(s) de Mes del Plan" if mes_changes else ''))
        for act in gaps:
            lines.append(f"  + gap {act['cycle']} {act['start']:%d-%m-%Y} a {act['end']:%d-%m-%Y} "
                         f"({act['code']})")
        for act in fixes:
            txt = '; '.join(f"{k} {a} -> {b}" for k, a, b in act['changes'])
            lines.append(f"  ~ {act['order'].name} ({act['code']}): {txt}")
        for act in drops:
            lines.append(f"  - {act['order'].name} ({act['code']}): gap sobrante, se borra")
        for order, old, new in mes_changes:
            lines.append(f"  · {order.name}: Mes del Plan {old or '—'} -> {new or '—'}")
        return lines

    @api.model
    def _mode(self):
        raw = (self.env['ir.config_parameter'].sudo().get_param(MODE_PARAM) or 'off').strip().lower()
        return raw if raw in MODES else 'off'

    @api.model
    def _since(self, value=None):
        raw = value if value is not None else self.env['ir.config_parameter'].sudo().get_param(SINCE_PARAM)
        raw = (raw or '').strip()
        try:
            return date.fromisoformat(raw) if raw else None
        except ValueError:
            return None

    @api.model
    def run_plan_grid(self, mode='simulate', since=None, partner_ids=None):
        """Corre la malla por boletas. mode 'simulate' no cambia nada; 'apply' crea las gaps,
        corrige ciclo, orden anterior y contrato, borra las gaps sobrantes y recalcula el Mes del
        Plan. since: 'AAAA-MM-DD' (por defecto, el parámetro). Deja el informe en el registro de
        sincronización y devuelve el resumen."""
        if mode not in ('simulate', 'apply'):
            raise UserError(f"Modo de la malla no válido: {mode!r} (simulate o apply).")
        SO = self.env['sale.order'].sudo()
        since_d = self._since(since)
        today = self._today()
        if partner_ids:
            pids = {int(p) for p in partner_ids}
        else:
            pids = set(SO.search([
                ('is_subscription', '=', True), ('name', '=ilike', 'OULAPLAN-%'), ('state', '!=', 'cancel'),
            ]).mapped('partner_id').ids)
        timelines = self._timelines(pids, today)
        orders = self._grid_orders(pids)
        by_partner = defaultdict(lambda: SO)
        for order in orders:
            by_partner[order.partner_id.id] |= order
        totals = Counter()
        report = []
        if mode == 'apply':
            all_orders = SO.search(SO._bo_rental_base_domain() + [('partner_id', 'in', list(pids))])
            mes_before = {o.id: o.x_bo_plan_month_code for o in all_orders}
        for pid in sorted(pids):
            timeline = timelines.get(pid)
            if not timeline:
                continue
            actions = self._plan_partner(timeline, by_partner[pid], today, since_d)
            mes = self._plan_month_changes({pid}, timelines) if mode == 'simulate' else []
            fixes = [a for a in actions if a['kind'] == 'fix' and a['changes']]
            totals['gaps'] += sum(1 for a in actions if a['kind'] == 'gap')
            totals['fixed'] += len(fixes)
            totals['dropped'] += sum(1 for a in actions if a['kind'] == 'drop')
            totals['kept'] += sum(1 for a in actions if a['kind'] == 'fix' and a['kept_gap'])
            totals['plan_month'] += len(mes)
            lines = self._report_lines(self.env['res.partner'].browse(pid), actions, mes)
            if lines:
                totals['customers'] += 1
                report += lines
            if mode == 'apply' and actions:
                self._apply_actions(actions)
        if mode == 'apply':
            # Las gaps nuevas ya calcularon su Mes del Plan al crearse; el resto se recalcula.
            all_orders = all_orders.exists()
            for fname in ('x_bo_plan_month', 'x_bo_plan_month_code'):
                self.env.add_to_compute(SO._fields[fname], all_orders)
            all_orders.flush_recordset(['x_bo_plan_month', 'x_bo_plan_month_code'])
            totals['plan_month'] = sum(1 for o in all_orders if o.x_bo_plan_month_code != mes_before.get(o.id))
        head = (f"Malla por boletas ({'simulación' if mode == 'simulate' else 'aplicada'}"
                f"{', desde ' + since_d.strftime('%d-%m-%Y') if since_d else ''}): "
                f"{totals['gaps']} gaps nuevas, {totals['fixed']} órdenes corregidas, "
                f"{totals['kept']} canceladas que ya cubren su cupo, {totals['dropped']} gaps sobrantes, "
                f"{totals['plan_month']} cambios de Mes del Plan, en {totals['customers']} clientes.")
        log = self.env['oulalab.bo.sync.log'].sudo().create({
            'file_name': 'Malla por boletas',
            'entity_type': 'plan_grid',
            'is_dry_run': mode == 'simulate',
            'state': 'done',
            'total_rows': totals['customers'],
            'created_count': totals['gaps'] if mode == 'apply' else 0,
            'updated_count': totals['fixed'] if mode == 'apply' else 0,
            'notes': '\n'.join([head, ''] + report),
        })
        _logger.info(head)
        return {
            'mode': mode,
            'since': since_d.isoformat() if since_d else False,
            'gaps': totals['gaps'],
            'fixed': totals['fixed'],
            'kept': totals['kept'],
            'dropped': totals['dropped'],
            'plan_month': totals['plan_month'],
            'customers': totals['customers'],
            'log_id': log.id,
        }

    @api.model
    def cron_plan_grid(self):
        """Cron diario (y fin de la carga del sync): corre la malla según el parámetro de modo."""
        mode = self._mode()
        if mode == 'off':
            return {'mode': 'off'}
        return self.run_plan_grid(mode=mode)

    @api.model
    def action_simulate_plan_grid(self):
        """Acción del menú: simula la malla y abre el informe."""
        result = self.run_plan_grid(mode='simulate')
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'oulalab.bo.sync.log',
            'res_id': result['log_id'],
            'view_mode': 'form',
            'target': 'current',
        }
