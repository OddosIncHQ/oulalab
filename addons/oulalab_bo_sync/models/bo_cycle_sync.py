from datetime import datetime, time, timedelta
from dateutil.relativedelta import relativedelta
from odoo import api, fields, models


class OulalabBoCycleSync(models.AbstractModel):
    _name = 'oulalab.bo.cycle.sync'
    _description = 'Sincronización Continua de Ciclos OULAPLAN (Orden Inicial + Swap)'

    # -------------------------------------------------------------------------
    # 1. CÁLCULO DE MALLA DE CICLOS (2 ÓRDENES POR MES)
    # -------------------------------------------------------------------------
    @api.model
    def _generate_subscription_slots(self, first_payment_date, up_to_date=None):
        """
        Genera la lista continua de bloques (Orden Inicial y Swap) desde Mes 1 hasta up_to_date.
        first_payment_date: date o datetime (X = Fecha del primer pago).
        """
        if not first_payment_date:
            return []

        x_date = first_payment_date.date() if isinstance(first_payment_date, datetime) else first_payment_date
        limit_date = up_to_date or fields.Date.context_today(self)
        if isinstance(limit_date, datetime):
            limit_date = limit_date.date()

        slots = []
        month_idx = 1
        prev_y = None

        while True:
            if month_idx == 1:
                init_start = x_date + timedelta(days=2)
                init_end = init_start + timedelta(days=15)
                swap_start = init_end + timedelta(days=1)
                curr_y = x_date + relativedelta(months=1)
                swap_end = curr_y
            else:
                init_start = prev_y + timedelta(days=1)
                init_end = init_start + timedelta(days=15)
                swap_start = init_end + timedelta(days=1)
                curr_y = x_date + relativedelta(months=month_idx)
                swap_end = curr_y

            if init_start > limit_date:
                break

            slots.append({
                'month': month_idx,
                'ciclo': 'Orden Inicial',
                'start_date': init_start,
                'end_date': init_end,
            })

            if swap_start <= limit_date:
                slots.append({
                    'month': month_idx,
                    'ciclo': 'Swap',
                    'start_date': swap_start,
                    'end_date': swap_end,
                })

            prev_y = curr_y
            month_idx += 1

        return slots

    # -------------------------------------------------------------------------
    # 2. HELPERS SEGUROS PARA CAMPOS STUDIO (Many2one o Char)
    # -------------------------------------------------------------------------
    @api.model
    def _set_field_safe(self, vals, model_obj, field_name, record_or_value):
        if field_name not in model_obj._fields or not record_or_value:
            return
        field = model_obj._fields[field_name]
        if field.type == 'many2one':
            vals[field_name] = record_or_value.id if hasattr(record_or_value, 'id') else int(record_or_value)
        else:
            vals[field_name] = record_or_value.name if hasattr(record_or_value, 'name') else str(record_or_value)

    @api.model
    def _find_existing_order_for_slot(self, existing_orders, used_ids, slot):
        """Busca una orden ya existente en Odoo que caiga en la ventana del bloque."""
        best = self.env['sale.order']
        best_diff = 999
        for order in existing_orders:
            if order.id in used_ids:
                continue
            ciclo_val = getattr(order, 'x_studio_ciclo', False) or ''
            order_dt = (
                getattr(order, 'rental_start_date', False)
                or order.date_order
            )
            if not order_dt:
                continue
            order_d = order_dt.date() if isinstance(order_dt, datetime) else order_dt
            diff = abs((order_d - slot['start_date']).days)

            # Ventana de tolerancia: ±7 días (o ±10 si el ciclo coincide exactamente)
            max_days = 10 if ciclo_val == slot['ciclo'] else 7
            if diff <= max_days and diff < best_diff:
                best = order
                best_diff = diff
        return best

    @api.model
    def _find_bo_order_for_slot(self, bo_rows, used_bo_ids, slot):
        """Busca si alguna orden de BO (del mismo cliente) cae en la ventana del bloque."""
        best = None
        best_diff = 999
        for row in bo_rows:
            bo_id = (row.get('bo_internal_id') or '').strip()
            if bo_id and bo_id in used_bo_ids:
                continue
            bo_dt = row.get('date_created')
            if not bo_dt:
                continue
            bo_d = bo_dt.date() if isinstance(bo_dt, datetime) else bo_dt
            diff = abs((bo_d - slot['start_date']).days)
            if diff <= 10 and diff < best_diff:
                best = row
                best_diff = diff
        return best

    # -------------------------------------------------------------------------
    # 3. SINCRONIZACIÓN DE UNA SUSCRIPCIÓN OULAPLAN-...
    # -------------------------------------------------------------------------
    @api.model
    def sync_subscription_continuity(self, subscription, first_payment_date, bo_rows=None, up_to_date=None):
        """
        Sincroniza una suscripción completa (ej. OULAPLAN-202605-00058):
        - Vincula bo_order_ref / bo_internal_id a órdenes existentes en Odoo sin duplicar.
        - Aplica fechas de inicio y término del ciclo (independiente de las fechas de BO).
        - Crea y cancela órdenes sin productos en los ciclos faltantes para mantener 2 órdenes/mes.
        """
        SaleOrder = self.env['sale.order']
        bo_rows = bo_rows or []
        slots = self._generate_subscription_slots(first_payment_date, up_to_date=up_to_date)

        # Buscar órdenes existentes de esta suscripción en Odoo
        domain = [('partner_id', '=', subscription.partner_id.id)]
        if 'x_studio_suscripcion_id' in SaleOrder._fields:
            f_sub = SaleOrder._fields['x_studio_suscripcion_id']
            sub_val = subscription.id if f_sub.type == 'many2one' else subscription.name
            domain.append(('x_studio_suscripcion_id', '=', sub_val))

        existing_orders = SaleOrder.search(domain, order='date_order asc, id asc')
        used_order_ids = set()
        used_bo_ids = {
            (o.bo_internal_id or '').strip()
            for o in existing_orders
            if getattr(o, 'bo_internal_id', False)
        }

        prev_order = self.env['sale.order']
        stats = {'linked': 0, 'created_cancelled': 0, 'kept': 0}

        for slot in slots:
            start_dt = datetime.combine(slot['start_date'], time(12, 0, 0))
            end_dt = datetime.combine(slot['end_date'], time(12, 0, 0))

            existing = self._find_existing_order_for_slot(existing_orders, used_order_ids, slot)
            bo_match = self._find_bo_order_for_slot(bo_rows, used_bo_ids, slot)

            if existing:
                used_order_ids.add(existing.id)
                upd = {}
                # Vincular BO si la orden existente en Odoo era manual (sin código/ID de BO)
                if bo_match and not getattr(existing, 'bo_internal_id', False):
                    if 'bo_order_ref' in SaleOrder._fields:
                        upd['bo_order_ref'] = bo_match.get('bo_order_ref')
                    if 'x_studio_bo_order_code' in SaleOrder._fields:
                        upd['x_studio_bo_order_code'] = bo_match.get('bo_order_ref')
                    if 'bo_internal_id' in SaleOrder._fields:
                        upd['bo_internal_id'] = bo_match.get('bo_internal_id')
                    used_bo_ids.add(bo_match.get('bo_internal_id'))
                    stats['linked'] += 1
                else:
                    stats['kept'] += 1

                # Normalizar ciclo y orden anterior si faltan
                if not getattr(existing, 'x_studio_ciclo', False):
                    self._set_field_safe(upd, SaleOrder, 'x_studio_ciclo', slot['ciclo'])
                if slot['ciclo'] == 'Swap' and prev_order and not getattr(existing, 'x_studio_orden_anterior', False):
                    self._set_field_safe(upd, SaleOrder, 'x_studio_orden_anterior', prev_order)

                if upd:
                    existing.write(upd)
                prev_order = existing
                continue

            # No existe en Odoo: crear orden (sin productos -> sin movimiento de stock) y cancelar
            vals = {
                'partner_id': subscription.partner_id.id,
                'date_order': start_dt,
                'is_rental_order': True,
            }
            if 'rental_start_date' in SaleOrder._fields:
                vals['rental_start_date'] = start_dt
            if 'rental_return_date' in SaleOrder._fields:
                vals['rental_return_date'] = end_dt

            self._set_field_safe(vals, SaleOrder, 'x_studio_suscripcion_id', subscription)
            self._set_field_safe(vals, SaleOrder, 'x_studio_ciclo', slot['ciclo'])
            if slot['ciclo'] == 'Swap' and prev_order:
                self._set_field_safe(vals, SaleOrder, 'x_studio_orden_anterior', prev_order)

            if bo_match:
                if 'bo_order_ref' in SaleOrder._fields:
                    vals['bo_order_ref'] = bo_match.get('bo_order_ref')
                if 'x_studio_bo_order_code' in SaleOrder._fields:
                    vals['x_studio_bo_order_code'] = bo_match.get('bo_order_ref')
                if 'bo_internal_id' in SaleOrder._fields:
                    vals['bo_internal_id'] = bo_match.get('bo_internal_id')
                used_bo_ids.add(bo_match.get('bo_internal_id'))

            placeholder = SaleOrder.create(vals)
            # Cancelar inmediatamente: queda registro histórico continuo sin mover stock
            placeholder.with_context(disable_cancel_warning=True).action_cancel()
            stats['created_cancelled'] += 1
            prev_order = placeholder

        return stats
