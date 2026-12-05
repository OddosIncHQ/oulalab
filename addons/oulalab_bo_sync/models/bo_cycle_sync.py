from datetime import datetime, time, timedelta
from dateutil.relativedelta import relativedelta
from odoo import api, fields, models


class OulalabBoCycleSync(models.AbstractModel):
    _name = 'oulalab.bo.cycle.sync'
    _description = 'Sincronización Continua de Ciclos OULAPLAN (Orden Inicial + Swap)'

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
            swap_window_start = month_start + timedelta(days=4)   # Día 5 del ciclo
            swap_window_end = min(month_start + timedelta(days=19), curr_y)  # Día 20 del ciclo (tope Y_K)

            # Bloque 1: Orden Inicial
            slots.append({
                'month': month_idx,
                'ciclo': 'Orden Inicial',
                'start_date': month_start,
                'end_date': init_end,
                'match_min_date': month_start - timedelta(days=5),
                'match_max_date': month_start + timedelta(days=8),
                'bo_min_date': month_start - timedelta(days=5),
                'bo_max_date': month_start + timedelta(days=8),
                'expired': today > curr_y,  # Solo generar auxiliar cancelada si terminó el Mes K
            })

            # Bloque 2: Swap (término siempre en Y_K)
            slots.append({
                'month': month_idx,
                'ciclo': 'Swap',
                'start_date': swap_nominal_start,
                'end_date': curr_y,
                'match_min_date': swap_window_start,
                'match_max_date': curr_y + timedelta(days=5),
                'bo_min_date': swap_window_start,
                'bo_max_date': swap_window_end,
                'expired': today > swap_window_end,  # Solo generar auxiliar cancelada tras vencer el día 20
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
    def _find_existing_order_for_slot(self, existing_orders, used_ids, slot):
        """Busca una orden ya existente en Odoo dentro de la ventana del bloque."""
        best = self.env['sale.order']
        best_score = (999, 999)

        for order in existing_orders:
            if order.id in used_ids:
                continue
            order_dt = getattr(order, 'rental_start_date', False) or order.date_order
            if not order_dt:
                continue
            order_d = order_dt.date() if isinstance(order_dt, datetime) else order_dt

            if not (slot['match_min_date'] <= order_d <= slot['match_max_date']):
                continue

            ciclo_val = getattr(order, 'x_studio_ciclo', False) or ''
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
            bo_dt = row.get('date_created')
            if not bo_dt:
                continue
            bo_d = bo_dt.date() if isinstance(bo_dt, datetime) else bo_dt

            if slot['bo_min_date'] <= bo_d <= slot['bo_max_date']:
                diff = abs((bo_d - slot['start_date']).days)
                if diff < best_diff:
                    best = row
                    best_diff = diff

        return best

    # -------------------------------------------------------------------------
    # 3. SINCRONIZACIÓN CONTINUA DE UNA SUSCRIPCIÓN OULAPLAN-...
    # -------------------------------------------------------------------------
    @api.model
    def sync_subscription_continuity(self, subscription, first_payment_date, bo_rows=None, up_to_date=None):
        """
        Sincroniza los ciclos de una suscripción:
        - NUNCA sobrescribe fechas de órdenes ya existentes en Odoo con fechas de BO.
        - Vincula bo_order_ref / bo_internal_id a órdenes manuales existentes sin duplicar.
        - Crea órdenes auxiliares canceladas ('BENEFICIO-NO-USADO', sin productos ni stock)
          únicamente cuando la ventana del ciclo ya venció sin uso.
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
        stats = {'linked': 0, 'kept': 0, 'created_unused': 0, 'open_pending': 0}

        for slot in slots:
            start_dt = datetime.combine(slot['start_date'], time(12, 0, 0))
            end_dt = datetime.combine(slot['end_date'], time(12, 0, 0))

            existing = self._find_existing_order_for_slot(existing_orders, used_order_ids, slot)
            bo_match = self._find_bo_order_for_slot(bo_rows, used_bo_ids, slot)

            if existing:
                used_order_ids.add(existing.id)
                upd = {}

                # Vincular BO solo si la orden existente no tiene ID de BO (sin tocar fechas)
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

                # Completar metadatos de ciclo si faltan (sin modificar fechas)
                if not getattr(existing, 'x_studio_ciclo', False):
                    self._set_field_safe(upd, SaleOrder, 'x_studio_ciclo', slot['ciclo'])
                if slot['ciclo'] == 'Swap' and prev_order and not getattr(existing, 'x_studio_orden_anterior', False):
                    self._set_field_safe(upd, SaleOrder, 'x_studio_orden_anterior', prev_order)

                if upd:
                    existing.write(upd)
                prev_order = existing
                continue

            # Si no existe en Odoo ni en BO y la ventana aún está abierta, no crear auxiliar todavía
            if not bo_match and not slot['expired']:
                stats['open_pending'] += 1
                continue

            # Crear orden auxiliar vacía (sin productos -> 0 movimiento de stock) y cancelar
            vals = {
                'partner_id': subscription.partner_id.id,
                'date_order': start_dt,
                'is_rental_order': True,
                'origin': 'BENEFICIO-NO-USADO' if not bo_match else f"BO-{bo_match.get('bo_order_ref')}",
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

            aux_order = SaleOrder.create(vals)
            aux_order.with_context(disable_cancel_warning=True).action_cancel()
            stats['created_unused'] += 1
            prev_order = aux_order

        return stats
