from collections import defaultdict
from datetime import datetime, time, timedelta
from dateutil.relativedelta import relativedelta
import re
import unicodedata
from odoo import api, fields, models


class OulalabBoCycleSync(models.AbstractModel):
    _name = 'oulalab.bo.cycle.sync'
    _description = 'Sincronización Continua de Ciclos OULAPLAN (TCN) y Órdenes BTL'

    EXCLUDED_CYCLES = ('Cambio', 'Reemplazo', 'BLT', 'BTL')
    TEST_EMAIL_MARKERS = ('@oulalab.com', 'test', 'prueba', 'demo', 'noreply')

    # -------------------------------------------------------------------------
    # 1. CLASIFICACIÓN DE ÓRDENES BO (PRUEBAS / BTL SIN PLAN / TCN CON OULAPLAN)
    # -------------------------------------------------------------------------
    @api.model
    def _is_test_email(self, email):
        em = (email or '').strip().lower()
        return (not em) or any(m in em for m in self.TEST_EMAIL_MARKERS)

    @api.model
    def _is_btl_bo_order(self, bo_row):
        channel = (bo_row.get('bo_channel') or '').lower()
        if 'btl' in channel or 'blt' in channel:
            return True

        skus = [s.strip() for s in (bo_row.get('skus') or []) if s and s.strip()]
        if not skus:
            return False

        products = self.env['product.product'].with_context(active_test=False).search([
            '|', ('default_code', 'in', skus), ('barcode', 'in', skus),
        ])
        for prod in products:
            code = (prod.default_code or '').upper()
            categ = (prod.categ_id.complete_name or '').upper() if prod.categ_id else ''
            routes = ' '.join(prod.route_ids.mapped('name')).upper()
            if 'BTL' in code or 'BLT' in code or 'BTL' in categ or 'BTL' in routes:
                return True
        return False

    @api.model
    def _classify_bo_order_for_sync(self, bo_row):
        email = (bo_row.get('email') or '').strip().lower()
        if self._is_test_email(email):
            return 'skip_test', False

        if self._is_btl_bo_order(bo_row):
            return 'btl', False

        partner = self.env['res.partner'].search([('email_normalized', '=', email)], limit=1)
        if not partner:
            return 'skip_no_plan', False

        sub = self.env['sale.order'].search([
            ('partner_id', '=', partner.id),
            ('is_subscription', '=', True),
            ('name', 'ilike', 'OULAPLAN'),
        ], order='date_order desc, id desc', limit=1)

        if sub:
            return 'tcn', sub
        return 'skip_no_plan', False

    # -------------------------------------------------------------------------
    # 2. RESOLUCIÓN DE PLANTILLA DE COTIZACIÓN (sale.order.template)
    # -------------------------------------------------------------------------
    @api.model
    def _resolve_order_template(self, subscription=False, partner=False, is_btl=False):
        """
        Resuelve la plantilla exacta de sale.order.template en OulaLab:
        - BTL Empresa  -> 'Pedidos BLT Empresas'
        - BTL Persona  -> 'Pedidos BLT'
        - TCN Basico   -> 'Pedidos Basico'
        - TCN Premium  -> 'Pedidos Premium'
        """
        Template = self.env['sale.order.template']

        if is_btl:
            is_company = bool(partner and (partner.is_company or partner.commercial_partner_id.is_company))
            if is_company:
                tmpl = Template.search([('name', '=ilike', 'Pedidos BLT Empresas')], limit=1)
                if tmpl:
                    return tmpl
            return Template.search([('name', '=ilike', 'Pedidos BLT')], limit=1)

        plan_text = ''
        if subscription:
            parts = [
                subscription.name or '',
                subscription.sale_order_template_id.name if getattr(subscription, 'sale_order_template_id', False) else '',
                ' '.join(subscription.order_line.mapped('product_id.name')),
            ]
            plan_text = ' '.join(parts).lower()

        if 'basico' in plan_text or 'básico' in plan_text:
            tmpl = Template.search([('name', '=ilike', 'Pedidos Basico')], limit=1)
            if tmpl:
                return tmpl

        if 'premium' in plan_text:
            tmpl = Template.search([('name', '=ilike', 'Pedidos Premium')], limit=1)
            if tmpl:
                return tmpl

        return Template.search([('name', '=ilike', 'Pedidos Premium')], limit=1)

    # -------------------------------------------------------------------------
    # 3. SINCRONIZACIÓN DIRECTA DE ÓRDENES BTL (SIN EXIGIR OULAPLAN)
    # -------------------------------------------------------------------------
    @api.model
    def _norm_tokens(self, text_list):
        stopwords = {'de', 'la', 'el', 'en', 'con', 'y', 'a', 'para', 'del', 'los', 'las'}
        tokens = set()
        for t in text_list or []:
            s = ''.join(
                c for c in unicodedata.normalize('NFD', str(t).lower())
                if unicodedata.category(c) != 'Mn'
            )
            for w in re.findall(r'[a-z0-9]+', s):
                if len(w) >= 3 and w not in stopwords:
                    tokens.add(w)
        return tokens

    @api.model
    def sync_btl_bo_order(self, bo_row):
        """
        Sincroniza una orden BTL de BO sin exigir suscripción OULAPLAN:
        1. Si ya existe por bo_internal_id / bo_order_ref -> la mantiene.
        2. Si existe una orden manual en Odoo del mismo cliente (±14 días) -> vincula IDs BO.
        3. Si no existe -> crea la orden BTL con plantilla 'Pedidos BLT' / 'Pedidos BLT Empresas'
           y luego agrega las prendas encontradas.
        """
        SaleOrder = self.env['sale.order']
        bo_id = (bo_row.get('bo_internal_id') or '').strip()
        bo_ref = (bo_row.get('bo_order_ref') or '').strip()
        email = (bo_row.get('email') or '').strip().lower()
        bo_dt = bo_row.get('date_created') or fields.Datetime.now()
        bo_d = self._to_date(bo_dt)

        # 1. Ya vinculada por ID o código BO
        domain_linked = []
        if bo_id and 'bo_internal_id' in SaleOrder._fields:
            domain_linked = [('bo_internal_id', '=', bo_id)]
        elif bo_ref and 'bo_order_ref' in SaleOrder._fields:
            domain_linked = [('bo_order_ref', '=', bo_ref)]

        if domain_linked and SaleOrder.search(domain_linked, limit=1):
            return 'btl_kept'

        # Buscar o crear contacto
        partner = self.env['res.partner'].search([('email_normalized', '=', email)], limit=1)
        if not partner:
            partner = self.env['res.partner'].create({
                'name': (bo_row.get('customer_name') or email).strip(),
                'email': email,
            })

        # 2. Detectar orden manual existente en Odoo (±14 días, sin bo_internal_id)
        manual_domain = [('partner_id', '=', partner.id)]
        if 'bo_internal_id' in SaleOrder._fields:
            manual_domain.append(('bo_internal_id', '=', False))
        candidates = SaleOrder.search(manual_domain, order='date_order desc', limit=20)

        bo_tokens = self._norm_tokens(bo_row.get('item_names'))
        best_order = SaleOrder.browse()
        best_score = -1

        for cand in candidates:
            cand_d = self._to_date(getattr(cand, 'rental_start_date', False) or cand.date_order)
            if not cand_d or not bo_d:
                continue
            days_diff = abs((bo_d - cand_d).days)
            if days_diff > 14:
                continue
            cand_tokens = self._norm_tokens(cand.order_line.mapped('product_id.name'))
            overlap = len(bo_tokens & cand_tokens)
            score = overlap * 10 - days_diff if overlap >= 1 else (5 - days_diff if days_diff <= 3 else -1)
            if score > best_score:
                best_score = score
                best_order = cand

        if best_order and best_score > 0:
            upd = {}
            if 'bo_order_ref' in SaleOrder._fields:
                upd['bo_order_ref'] = bo_ref
            if 'x_studio_bo_order_code' in SaleOrder._fields:
                upd['x_studio_bo_order_code'] = bo_ref
            if 'bo_internal_id' in SaleOrder._fields:
                upd['bo_internal_id'] = bo_id
            if 'bo_channel' in SaleOrder._fields and bo_row.get('bo_channel'):
                upd['bo_channel'] = bo_row.get('bo_channel')
            if not getattr(best_order, 'x_studio_ciclo', False):
                self._set_field_safe(upd, SaleOrder, 'x_studio_ciclo', 'BLT')
            if upd:
                best_order.write(upd)
            return 'btl_linked'

        # 3. Crear nueva orden BTL en Odoo con plantilla aplicada antes de las líneas
        vals = {
            'partner_id': partner.id,
            'date_order': bo_dt,
            'is_rental_order': True,
            'origin': f"BO-BTL-{bo_ref}" if bo_ref else 'BO-BTL',
        }
        if 'bo_order_ref' in SaleOrder._fields:
            vals['bo_order_ref'] = bo_ref
        if 'x_studio_bo_order_code' in SaleOrder._fields:
            vals['x_studio_bo_order_code'] = bo_ref
        if 'bo_internal_id' in SaleOrder._fields:
            vals['bo_internal_id'] = bo_id
        if 'bo_channel' in SaleOrder._fields and bo_row.get('bo_channel'):
            vals['bo_channel'] = bo_row.get('bo_channel')
        self._set_field_safe(vals, SaleOrder, 'x_studio_ciclo', 'BLT')

        tmpl = self._resolve_order_template(partner=partner, is_btl=True)
        if tmpl and 'sale_order_template_id' in SaleOrder._fields:
            vals['sale_order_template_id'] = tmpl.id

        line_cmds = []
        skus = bo_row.get('skus') or []
        qtys = bo_row.get('qtys') or []
        prices = bo_row.get('prices') or []
        Product = self.env['product.product'].with_context(active_test=False)

        for idx, sku in enumerate(skus):
            sku_clean = (sku or '').strip()
            if not sku_clean:
                continue
            prod = Product.search(['|', ('default_code', '=', sku_clean), ('barcode', '=', sku_clean)], limit=1)
            if not prod:
                continue
            qty = qtys[idx] if idx < len(qtys) else 1.0
            price = prices[idx] if idx < len(prices) else prod.lst_price
            line_cmds.append((0, 0, {
                'product_id': prod.id,
                'product_uom_qty': qty,
                'price_unit': price,
            }))

        order = SaleOrder.create(vals)
        if tmpl and hasattr(order, '_onchange_sale_order_template_id'):
            order._onchange_sale_order_template_id()
        if line_cmds:
            order.write({'order_line': line_cmds})

        return 'btl_created'

    # -------------------------------------------------------------------------
    # 4. MALLA CONTRACTUAL DE CICLOS (2 BLOQUES POR MES)
    # -------------------------------------------------------------------------
    @api.model
    def _generate_subscription_slots(self, first_payment_date, up_to_date=None):
        if not first_payment_date:
            return []

        x_date = self._to_date(first_payment_date)
        today = self._to_date(up_to_date) or fields.Date.context_today(self)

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
            swap_window_start = month_start + timedelta(days=4)
            swap_window_end = min(month_start + timedelta(days=19), curr_y)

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
    # 5. HELPERS DE ASIGNACIÓN Y CRUCE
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
        if not prev_order or prev_order.state == 'cancel':
            return False
        prev_return_d = self._to_date(getattr(prev_order, 'rental_return_date', False))
        if not prev_return_d:
            return False
        return prev_return_d >= (slot['start_date'] + timedelta(days=3))

    # -------------------------------------------------------------------------
    # 6. SINCRONIZACIÓN CONTINUA DE UNA SUSCRIPCIÓN OULAPLAN-... (OPCIÓN A)
    # -------------------------------------------------------------------------
    @api.model
    def sync_subscription_continuity(self, subscription, first_payment_date, bo_rows=None, up_to_date=None):
        SaleOrder = self.env['sale.order']
        bo_rows = bo_rows or []
        slots = self._generate_subscription_slots(first_payment_date, up_to_date=up_to_date)
        tcn_tmpl = self._resolve_order_template(
            subscription=subscription,
            partner=subscription.partner_id,
            is_btl=False,
        )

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

            is_extension_gap = self._is_covered_by_extension(last_active_order, slot)
            if not bo_match and not is_extension_gap and not slot['expired']:
                stats['open_pending'] += 1
                continue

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
            if tcn_tmpl and 'sale_order_template_id' in SaleOrder._fields:
                vals['sale_order_template_id'] = tcn_tmpl.id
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

    # -------------------------------------------------------------------------
    # 7. ORQUESTADOR PARA EL WIZARD CSV (BTL + TCN)
    # -------------------------------------------------------------------------
    @api.model
    def process_bo_csv_rows(self, bo_rows, filter_email=False, include_btl=True, up_to_date=None):
        summary = {
            'total_rows': len(bo_rows),
            'skip_test': 0,
            'skip_no_plan': 0,
            'btl_linked': 0,
            'btl_created': 0,
            'btl_kept': 0,
            'tcn_subs_processed': 0,
            'tcn_linked': 0,
            'tcn_kept': 0,
            'tcn_extended': 0,
            'tcn_aux_extension': 0,
            'tcn_aux_unused': 0,
        }

        target_email = (filter_email or '').strip().lower()
        tcn_by_sub = defaultdict(list)
        subs_map = {}

        for row in bo_rows:
            email = (row.get('email') or '').strip().lower()
            if target_email and email != target_email:
                continue

            mode, sub = self._classify_bo_order_for_sync(row)
            if mode == 'skip_test':
                summary['skip_test'] += 1
            elif mode == 'skip_no_plan':
                summary['skip_no_plan'] += 1
            elif mode == 'btl':
                if include_btl:
                    res = self.sync_btl_bo_order(row)
                    summary[res] += 1
            elif mode == 'tcn' and sub:
                tcn_by_sub[sub.id].append(row)
                subs_map[sub.id] = sub

        for sub_id, rows in tcn_by_sub.items():
            sub = subs_map[sub_id]
            first_pay = getattr(sub, 'start_date', False) or sub.date_order
            st = self.sync_subscription_continuity(
                subscription=sub,
                first_payment_date=first_pay,
                bo_rows=rows,
                up_to_date=up_to_date,
            )
            summary['tcn_subs_processed'] += 1
            summary['tcn_linked'] += st['linked']
            summary['tcn_kept'] += st['kept']
            summary['tcn_extended'] += st['extended_orders']
            summary['tcn_aux_extension'] += st['created_extension_aux']
            summary['tcn_aux_unused'] += st['created_unused_aux']

        return summary
