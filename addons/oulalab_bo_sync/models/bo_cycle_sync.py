from datetime import datetime, time, timedelta
from dateutil.relativedelta import relativedelta
from odoo import api, fields, models


class OulalabBoCycleSync(models.AbstractModel):
    _name = 'oulalab.bo.cycle.sync'
    _description = 'Sincronización Continua de Ciclos OULAPLAN (Orden Inicial + Swap)'

    EXCLUDED_CYCLES = ('Cambio', 'Reemplazo')

    # -------------------------------------------------------------------------
    # 1. MALLA CONTRACTUAL DE CICLOS (2 BLOQUES POR MES)
    # -------------------------------------------------------------------------
    @api.model
    def _generate_subscription_slots(self, first_payment_date, up_to_date=None):
        """
        Genera los bloques contractuales (Orden Inicial y Swap) desde Mes 1 hasta up_to_date.
        - Mes 1: inicio = X + 2, fin de mes Y_1 = FECHA(año(X), mes(X)+1, día(X))
        - Mes K >= 2: inicio = Y_{K-1} + 1, fin de mes Y_K = FECHA(año(X), mes(X)+K, día(X))
        - Swap: ventana permitida del día 5 al día 20 del ciclo; término fijo en Y_K.
        """
        if not first_payment_date:
            return []

        x_date = first_payment_date.date() if isinstance(first_payment_date, datetime) else first_payment_date
        today = up_to_date or fields.Date.context_today(self)
        if isinstance(today, datetime):
            today = today.date()

        slots = []
        month_idx = 1
        prev_y = None

        while True:
            month_start = (x_date + timedelta(days=2)) if month_idx == 1 else (prev_y + timedelta(days=1))
            curr_y = x_date + relativedelta(months=month_idx)

            if month_start > today:
                break

            init_end = month_start + timedelta(days=15)
            swap_nominal_start = init_end + timedelta(days=1)
            swap_window_start = month_start + timedelta(days=4)              # Día 5 del ciclo
            swap_window_end = min(month_start + timedelta(days=19), curr_y)  # Día 20 del ciclo (tope Y_K)

            slots.append({
                'month': month_idx,
                'ciclo': 'Orden Inicial',
                'start_date': month_start,
                'end_date': init_end,
                'match_min_date': month_start - timedelta(days=5),
                'match_max_date': month_start + timedelta(days=8),
                'bo_min_date': month_start - timedelta(days=5),
                'bo_max_date': month_start + timedelta(days=8),
                'expired': today > curr_y,
            })

            slots.append({
                'month': month_idx,
                'ciclo': 'Swap',
                'start_date': swap_nominal_start,
                'end_date': curr_y,
                'match_min_date': swap_window_start,
                'match_max_date': curr_y + timedelta(days=5),
                'bo_min_date': swap_window_start,
                'bo_max_date': swap_window_end,
                'expired': today > swap_window_end,
            })

            prev_y = curr_y
            month_idx += 1

        return slots

    # -------------------------------------------------------------------------
    # 2. HELPERS DE ASIGNACIÓN Y CRUCE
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
    def _to_date(self, val):
        if not val:
            return None
        return val.date() if isinstance(val, datetime) else val

    @api.model
    def _find_existing_order_for_slot(self, existing_orders, used_ids, slot):
        """Busca una orden existente en Odoo dentro de la ventana del bloque (excluye Cambios)."""
        best = self.env['sale.order']
        best_score = (999, 999)

        for order in existing_orders:
            if order.id in used_ids:
                continue
            ciclo_val = getattr(order, 'x_studio_ciclo', False) or ''
            if ciclo_val in self.EXCLUDED_CYCLES:
                continue

            order_d = self._to_date(getattr(order, 'rental_start_date', False) or order.date_order)
            if not order_d or not (slot['match_min_date'] <= order_d <= slot['match_max_date']):
                continue

            ciclo_penalty = 0 if ciclo_val == slot['ciclo'] else 1
            diff = abs((order_d - slot['start_date']).days)
            score = (ciclo_penalty, diff)

            if score < best_score:
                best = order
                best_score = score

        return best

    @api.model
    def _find_bo_order_for_slot(self, bo_rows, used_bo_ids, slot):
        """Busca una orden de BO dentro de la ventana del bloque (día 5 al 20 para Swap)."""
        best = None
        best_diff = 999

        for row in bo_rows:
            bo_id = (row.get('bo_internal_id') or '').strip()
            if bo_id and bo_id in used_bo_ids:
                continue
            bo_d = self._to_date(row.get('date_created'))
            if not bo_d:
                continue

            if slot['bo_min_date'] <= bo_d <= slot['bo_max_date']:
                diff = abs((bo_d - slot['start_date']).days)
                if diff < best_diff:
                    best = row
                    best_diff = diff

        return best

    @api.model
    def _is_covered_by_extension(self, prev_order, slot):
        """
        Verifica si la orden activa anterior fue extendida en fecha de término
        (ej. vacaciones hasta 30 días) cubriendo este bloque.
        """
        if not prev_order or prev_order.state == 'cancel':
            return False
        prev_return_d = self._to_date(getattr(prev_order, 'rental_return_date', False))
        if not prev_return_d:
            return False
        # Si la fecha de devolución de la orden anterior supera el inicio de este bloque en > 3 días
        return prev_return_d >= (slot['start_date'] + timedelta(days=3))

    # -------------------------------------------------------------------------
    # 3. SINCRONIZACIÓN CONTINUA DE UNA SUSCRIPCIÓN OULAPLAN-...
    # -------------------------------------------------------------------------
    @api.model
    def sync_subscription_continuity(self, subscription, first_payment_date, bo_rows=None, up_to_date=None):
        """
        Sincroniza los ciclos de una suscripción (Opción A):
        - Ignora órdenes con ciclo 'Cambio' / 'Reemplazo'.
        - Mantiene fechas inmutables en órdenes normales; solo extiende rental_return_date
          si BO reporta explícitamente una extensión ('extended_return_date' > actual).
        - Si la orden anterior cubre el ciclo actual por extensión, crea auxiliar vacía
          y cancelada con origin='EXTENSION-PERIODO' (sin mover stock).
        - Si el ciclo venció sin uso ni extensión, crea auxiliar vacía y cancelada
          con origin='BENEFICIO-NO-USADO'.
        """
        SaleOrder = self.env['sale.order']
        bo_rows = bo_rows or []
        slots = self._generate_subscription_slots(first_payment_date, up_to_date=up_to_date)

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
        last_active_order = self.env['sale.order']
        stats = {
            'linked': 0,
            'kept': 0,
            'extended_orders': 0,
            'created_extension_aux': 0,
            'created_unused_aux': 0,
            'open_pending': 0,
        }

        for slot in slots:
            start_dt = datetime.combine(slot['start_date'], time(12, 0, 0))
            end_dt = datetime.combine(slot['end_date'], time(12, 0, 0))

            existing = self._find_existing_order_for_slot(existing_orders, used_order_ids, slot)
            bo_match = self._find_bo_order_for_slot(bo_rows, used_bo_ids, slot)

            if existing:
                used_order_ids.add(existing.id)
                upd = {}

                # Vincular BO si la orden existente era manual (sin tocar fechas normales)
                if bo_match and not getattr(existing, 'bo_internal_id', False):
                    if 'bo_order_ref' in SaleOrder._fields:
                        upd['bo_order_ref'] = bo_match.get('bo_order_ref')
                    if 'x_studio_bo_order_code' in SaleOrder._fields:
                        upd['x_studio_bo_order_code'] = bo_match.get('bo_order_ref')
                    if 'bo_internal_id' in SaleOrder._fields:
                        upd['bo_internal_id'] = bo_match.get('bo_internal_id')
                    if 'bo_channel' in SaleOrder._fields and bo_match.get('bo_channel'):
                        upd['bo_channel'] = bo_match.get('bo_channel')
                    used_bo_ids.add(bo_match.get('bo_internal_id'))
                    stats['linked'] += 1
                else:
                    stats['kept'] += 1

                # Opción A: solo extender rental_return_date si BO trae una extensión explícita mayor
                ext_dt = bo_match.get('extended_return_date') if bo_match else None
                if ext_dt and 'rental_return_date' in SaleOrder._fields:
                    curr_ret = getattr(existing, 'rental_return_date', False)
                    ext_d = self._to_date(ext_dt)
                    curr_d = self._to_date(curr_ret)
                    if ext_d and (not curr_d or ext_d > curr_d):
                        upd['rental_return_date'] = datetime.combine(ext_d, time(12, 0, 0))
                        stats['extended_orders'] += 1

                if not getattr(existing, 'x_studio_ciclo', False):
                    self._set_field_safe(upd, SaleOrder, 'x_studio_ciclo', slot['ciclo'])
                if slot['ciclo'] == 'Swap' and prev_order and not getattr(existing, 'x_studio_orden_anterior', False):
                    self._set_field_safe(upd, SaleOrder, 'x_studio_orden_anterior', prev_order)

                if upd:
                    existing.write(upd)

                prev_order = existing
                if existing.state != 'cancel':
                    last_active_order = existing
                continue

            # Verificar si el bloque está cubierto por extensión de la orden activa anterior
            is_extension_gap = self._is_covered_by_extension(last_active_order, slot)

            # Si no hay BO, no hay extensión y la ventana sigue abierta -> esperar
            if not bo_match and not is_extension_gap and not slot['expired']:
                stats['open_pending'] += 1
                continue

            # Crear orden auxiliar vacía (sin productos -> 0 movimiento de stock) y cancelar
            if is_extension_gap:
                origin_label = 'EXTENSION-PERIODO'
            elif bo_match:
                origin_label = f"BO-{bo_match.get('bo_order_ref')}"
            else:
                origin_label = 'BENEFICIO-NO-USADO'

            vals = {
                'partner_id': subscription.partner_id.id,
                'date_order': start_dt,
                'is_rental_order': True,
                'origin': origin_label,
            }
            if 'rental_start_date' in SaleOrder._fields:
                vals['rental_start_date'] = start_dt
            if 'rental_return_date' in SaleOrder._fields:
                vals['rental_return_date'] = end_dt

            self._set_field_safe(vals, SaleOrder, 'x_studio_suscripcion_id', subscription)
            self._set_field_safe(vals, SaleOrder, 'x_studio_ciclo', slot['ciclo'])

            ref_prev = last_active_order if is_extension_gap else (prev_order if slot['ciclo'] == 'Swap' else False)
            if ref_prev:
                self._set_field_safe(vals, SaleOrder, 'x_studio_orden_anterior', ref_prev)

            if bo_match:
                if 'bo_order_ref' in SaleOrder._fields:
                    vals['bo_order_ref'] = bo_match.get('bo_order_ref')
                if 'x_studio_bo_order_code' in SaleOrder._fields:
                    vals['x_studio_bo_order_code'] = bo_match.get('bo_order_ref')
                if 'bo_internal_id' in SaleOrder._fields:
                    vals['bo_internal_id'] = bo_match.get('bo_internal_id')
                used_bo_ids.add(bo_match.get('bo_internal_id'))

            aux_order = SaleOrder.create(vals)
            aux_order.with_context(disable_cancel_warning=True).action_cancel()

            if is_extension_gap:
                stats['created_extension_aux'] += 1
            else:
                stats['created_unused_aux'] += 1

            prev_order = aux_order

        return stats
