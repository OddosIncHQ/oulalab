# -*- coding: utf-8 -*-
"""
OulaLab BO - Sincronización de Ciclos (TCN/OULAPLAN) y BTL.

VERSIÓN CORREGIDA (motor anclado en pagos reales).

Resumen de correcciones frente a la versión anterior (ver changelog al pie):
  C1  La malla se ancla en el PRIMER PAGO 'paid' real (no en sub.start_date).
  C2  El cruce de órdenes existentes se hace SIEMPRE con alcance de suscripción
      (nunca a nivel partner suelto) para no re-etiquetar arriendos ajenos.
  C3  La suscripción se resuelve por cadena MP (preapproval/external_reference)
      e identidad por email; churn => suscripciones separadas y enlazadas.
  A1  Filtro de prueba por email + plan (reason) + excepción con historia real.
  A2  Email vacío ya NO se trata como prueba por sí solo.
  A3  Filas BO sin id nunca se consumen más de una vez.
  D1  Inicio malla = primer pago paid + 2 días (buffer de entrega).
  D2  Primer pago reembolsado: real solo si hay >=1 orden/rental en BO.
  D3  Ajuste a día hábil HACIA ADELANTE, solo en la malla teórica (feriados
      desde el calendario de la compañía).
  D4  Siempre 1 swap por mes; flex (Premium) => ventana swap [inicio+5, inicio+20].
  D5  Canje: método efectivo/transfer o etiqueta 'Canje' => sin exigir MP.
  D6  Trial se omite.

IMPORTANTE: probar en oulalab-test6 antes de producción. Los puntos marcados
con "# VALIDAR" dependen de la definición exacta de los campos de Studio en el
entorno (tipos y nombres), y pueden requerir un ajuste de una línea.
"""

from collections import defaultdict
from datetime import datetime, time, timedelta
from dateutil.relativedelta import relativedelta
import re
import unicodedata

from odoo import api, fields, models


class OulalabBoCycleSync(models.AbstractModel):
    _name = 'oulalab.bo.cycle.sync'
    _description = 'Sincronización Continua de Ciclos OULAPLAN (TCN) y Órdenes BTL'

    # --- Parámetros de negocio -------------------------------------------------
    EXCLUDED_CYCLES = ('Cambio', 'Reemplazo', 'BLT', 'BTL')

    # A1: lista completa del spec. Se usa como "substring" sobre el email.
    TEST_EMAIL_MARKERS = (
        '@oulalab.com', 'test', 'prueba', 'demo', 'noreply', 'acidlabs', 'acid',
        'dummy', 'qa', 'sandbox', 'fake', 'ejemplo', 'sample', 'vilensky',
        'aizuriet', 'aizurieta',
    )
    # A1: el plan/reason también delata pruebas (Prueba Oulalab, acidlabs-check-payments...)
    TEST_PLAN_MARKERS = (
        'prueba', 'acid', 'check-payments', 'test', 'demo', 'dummy', 'sandbox',
        'sample', 'ejemplo',
    )

    # D5: métodos no-MP => canje/manual. (BO: cash/transfer/efectivo)
    CANJE_METHODS = ('cash', 'transfer', 'efectivo')
    CANJE_TAG = 'Canje'

    # D2: estados de pago que cuentan como "pagado".
    PAID_STATES = ('paid', 'approved', 'authorized', 'accredited')

    # D1 / D4
    BUFFER_DAYS = 2
    INITIAL_DURATION_DAYS = 15
    FLEX_SWAP_WINDOW = (5, 20)          # D4: flex => [inicio+5, inicio+20]
    FLEX_PLAN_MARKERS = ('premium',)    # planes con característica flex (hoy: Premium)

    # Tolerancia para casar un rental/orden real con un bloque de la malla.
    MATCH_TOLERANCE_DAYS = 5

    # =========================================================================
    # 0. HELPERS GENERALES
    # =========================================================================
    @api.model
    def _to_date(self, val):
        if not val:
            return None
        if isinstance(val, datetime):
            return val.date()
        if isinstance(val, str):
            return self._parse_date(val)
        return val

    @api.model
    def _parse_date(self, raw_val):
        val = (raw_val or '').strip()
        if not val:
            return None
        # Acepta ISO con Z/offset, 'YYYY-MM-DD HH:MM:SS' o 'YYYY-MM-DD'.
        val = val.replace('Z', '').split('.')[0].replace('T', ' ')
        val = re.sub(r'[+-]\d{2}:\d{2}$', '', val).strip()
        for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d', '%d/%m/%Y'):
            try:
                return datetime.strptime(val, fmt).date()
            except ValueError:
                continue
        return None

    @api.model
    def _norm_name(self, text):
        s = ''.join(
            c for c in unicodedata.normalize('NFD', str(text or '').lower())
            if unicodedata.category(c) != 'Mn'
        )
        return ' '.join(s.split())

    @api.model
    def _order_cycle(self, order):
        """Lee el ciclo preferiendo el campo de módulo sobre el de Studio."""
        return getattr(order, 'x_bo_cycle', False) or getattr(order, 'x_studio_ciclo', False) or ''

    @api.model
    def _write_cycle(self, vals, SaleOrder, ciclo):
        """Escribe el ciclo en el campo de módulo y, en transición, en Studio."""
        for fname in ('x_bo_cycle', 'x_studio_ciclo'):
            if fname in SaleOrder._fields:
                vals[fname] = ciclo

    @api.model
    def _write_prev_order(self, vals, SaleOrder, prev_order):
        """Escribe la orden anterior en el campo de módulo y, en transición, en Studio."""
        if not prev_order:
            return
        for fname in ('x_bo_prev_order_id', 'x_studio_orden_anterior'):
            if fname in SaleOrder._fields:
                vals[fname] = prev_order.id

    @api.model
    def _set_field_safe(self, vals, model_obj, field_name, record_or_value):
        if field_name not in model_obj._fields or record_or_value in (None, False, ''):
            return
        field = model_obj._fields[field_name]
        if field.type == 'many2one':
            vals[field_name] = record_or_value.id if hasattr(record_or_value, 'id') else int(record_or_value)
        elif field.type in ('char', 'text'):
            vals[field_name] = record_or_value.name if hasattr(record_or_value, 'name') else str(record_or_value)
        else:
            vals[field_name] = record_or_value

    # =========================================================================
    # 1. DÍA HÁBIL (D3) — solo malla teórica, hacia adelante
    # =========================================================================
    @api.model
    def _company_leave_days(self):
        """Feriados (ausencias globales) del calendario de la compañía."""
        cal = self.env.company.resource_calendar_id
        days = set()
        if not cal:
            return days
        leaves = self.env['resource.calendar.leaves'].search([
            ('calendar_id', '=', cal.id),
            ('resource_id', '=', False),  # ausencia global = feriado
        ])
        for lv in leaves:
            ds, de = self._to_date(lv.date_from), self._to_date(lv.date_to)
            if ds and de:
                cur = ds
                while cur <= de:
                    days.add(cur)
                    cur += timedelta(days=1)
        return days

    @api.model
    def _next_business_day(self, d, leave_days=None):
        if not d:
            return d
        if leave_days is None:
            leave_days = self._company_leave_days()
        guard = 0
        while (d.weekday() >= 5 or d in leave_days) and guard < 31:
            d += timedelta(days=1)
            guard += 1
        return d

    # =========================================================================
    # 2. CLASIFICACIÓN / FILTRO DE PRUEBAS (A1, A2, D5, D6)
    # =========================================================================
    @api.model
    def _is_test_email(self, email):
        em = (email or '').strip().lower()
        # A2: email vacío NO es prueba por sí solo.
        if not em:
            return False
        return any(m in em for m in self.TEST_EMAIL_MARKERS)

    @api.model
    def _is_test_plan(self, plan_name):
        p = (plan_name or '').strip().lower()
        return any(m in p for m in self.TEST_PLAN_MARKERS)

    @api.model
    def _classify_bo_order_for_sync(self, bo_row):
        """Clasifica una fila de orden / arriendo / devolución / reserva de BO para
        el filtro previo al staging (wizard oulalab.bo.import.wizard).

        Devuelve una tupla (mode, subscription):
          - 'skip_test' : correo de prueba / interno -> no se stagea.
          - 'keep'      : se stagea para Revisión Previa.

        Conservador por diseño: en modo revisión nada se aplica automáticamente
        (el precheck marca las incongruencias), así que preferimos stagear y dejar
        que el usuario decida, antes que descartar filas en silencio. Rentals,
        devoluciones y reservas no traen 'Canal' ni 'SKUs', por lo que nunca se
        descartan aquí por 'sin plan'. Si en el futuro se quiere volver a filtrar
        órdenes web sin OULAPLAN ni BTL, este es el punto para devolver
        'skip_no_plan'.
        """
        email = (bo_row.get('email') or '').strip().lower()
        if email and self._is_test_email(email):
            return ('skip_test', False)
        return ('keep', False)

    @api.model
    def _norm_tokens(self, names):
        """Normaliza una lista de nombres de producto a un SET de tokens (palabras)
        para comparar por similitud mediante intersección de conjuntos
        (tokens_a & tokens_b = palabras en común). Reutiliza _norm_name (minúsculas
        sin acentos), tokeniza, y descarta palabras muy cortas o genéricas. Se usa
        para elegir la orden candidata que mejor calza por nombre de prenda.
        """
        stop = {
            'de', 'la', 'el', 'los', 'las', 'un', 'una', 'unos', 'unas', 'y', 'o',
            'con', 'sin', 'para', 'por', 'del', 'al', 'the', 'talla', 'color', 'size',
        }
        tokens = set()
        if not names:
            return tokens
        if isinstance(names, str):
            names = [names]
        for name in names:
            if not name:
                continue
            for word in re.split(r'[^a-z0-9]+', self._norm_name(name)):
                if len(word) >= 3 and word not in stop:
                    tokens.add(word)
        return tokens

    @api.model
    def _has_real_history(self, partner):
        """A1 excepción: factura publicada u orden/arriendo previo en Odoo."""
        if not partner:
            return False
        Move = self.env['account.move']
        has_invoice = Move.search_count([
            ('partner_id', '=', partner.id),
            ('move_type', '=', 'out_invoice'),
            ('state', '=', 'posted'),
        ])
        if has_invoice:
            return True
        return bool(self.env['sale.order'].search_count([
            ('partner_id', '=', partner.id),
            ('is_rental_order', '=', True),
        ]))

    @api.model
    def _is_canje_subscription(self, subscription, payment_rows):
        """D5: canje si la suscripción tiene etiqueta 'Canje' en Odoo o si sus
        pagos vienen por método no-MP (efectivo/transfer)."""
        if subscription and 'category_id' in subscription.partner_id._fields:
            tags = subscription.partner_id.category_id.mapped('name')
            if any(self.CANJE_TAG.lower() == (t or '').lower() for t in tags):
                return True
        methods = {(r.get('method') or '').strip().lower() for r in (payment_rows or [])}
        if methods and methods.issubset(set(self.CANJE_METHODS)):
            return True
        return False

    # =========================================================================
    # 3. REFERENCIAS DE PAGO (cadena MP) — enlace pago <-> suscripción/orden
    # =========================================================================
    @api.model
    def _parse_payment_reference(self, ref):
        """payments.Referencia ->
            mp-recurring:<ext_ref>:<mp_payment_id>
            checkout:<ext_ref>:<...>
            medusa:subscription_payment:<id>
            btl:<id>
            efectivo-... / otro (canje/manual)
        """
        ref = (ref or '').strip()
        if ref.startswith('mp-recurring:'):
            p = ref.split(':')
            return {'kind': 'mp-recurring',
                    'ext_ref': p[1] if len(p) > 1 else '',
                    'mp_payment_id': p[2] if len(p) > 2 else ''}
        if ref.startswith('checkout:'):
            p = ref.split(':')
            return {'kind': 'checkout', 'ext_ref': p[1] if len(p) > 1 else '', 'mp_payment_id': ''}
        if ref.startswith('medusa:'):
            return {'kind': 'medusa', 'ext_ref': ref, 'mp_payment_id': ''}
        if ref.startswith('btl:'):
            return {'kind': 'btl', 'ext_ref': ref.split(':', 1)[1], 'mp_payment_id': ''}
        return {'kind': 'other', 'ext_ref': ref, 'mp_payment_id': ''}

    @api.model
    def _payment_is_real(self, row):
        """Un pago cuenta como real para anclar la malla solo si su monto es > 0.

        Los checkouts abandonados/superseded quedan en BO marcados 'paid' pero con
        Monto 0 (abandoned -> paid, superseded_by_newer_checkout). Sin este filtro
        inflan la malla con bloques fantasma (Orden Inicial + Swap de más).
        Si el monto viene vacío (orígenes sintéticos que no lo informan), no se
        descarta.
        """
        amt_raw = row.get('amount')
        if amt_raw in (None, ''):
            return True
        try:
            return float(str(amt_raw).replace('.', '').replace(',', '.')) > 0
        except (TypeError, ValueError):
            return True

    @api.model
    def _first_paid_date(self, payment_rows, partner=False):
        """D1/D2: fecha del primer pago 'paid' de la suscripción.
        Devuelve (fecha, info) o (None, info).
          - Ignora failed/abandoned/pending.
          - Ignora planes de prueba.
          - Si el primer pago está 'refunded': válido solo si hay historia real
            (>=1 orden/rental en BO) — D2.
        """
        info = {'refunded_first': False, 'test_plan': False, 'canje': False}
        # Orden cronológico por fecha de pago.
        def _d(r):
            return self._parse_date(r.get('pay_date') or r.get('created_at'))

        rows = [r for r in (payment_rows or []) if _d(r)]
        rows.sort(key=_d)

        # Primer pago acreditado.
        for r in rows:
            if self._is_test_plan(r.get('plan')):
                info['test_plan'] = True
                continue
            if not self._payment_is_real(r):
                continue
            state = (r.get('state') or '').strip().lower()
            if state in self.PAID_STATES:
                return _d(r), info

        # No hubo 'paid': evaluar refund-first (D2).
        for r in rows:
            if (r.get('state') or '').strip().lower() == 'refunded':
                info['refunded_first'] = True
                if self._has_real_history(partner):
                    return _d(r), info
                break
        return None, info

    # =========================================================================
    # 4. MALLA ANCLADA EN PAGOS (D1, D3, D4) — Opción B
    # =========================================================================
    @api.model
    def _plan_profile(self, plan_name):
        """D4: siempre 1 swap; flex según plan."""
        p = (plan_name or '').strip().lower()
        return {
            'includes_swap': True,
            'flex': any(m in p for m in self.FLEX_PLAN_MARKERS),
        }

    @api.model
    def _generate_slots_from_payments(self, paid_dates, plan_profile, up_to_date=None):
        """Un bloque (Orden Inicial + Swap) por cada pago 'paid'.
        Las fechas de malla se ajustan a día hábil hacia adelante (D3)."""
        paid = sorted({self._to_date(x) for x in (paid_dates or []) if x})
        if not paid:
            return []
        today = self._to_date(up_to_date) or fields.Date.context_today(self)
        leave_days = self._company_leave_days()
        flex = plan_profile.get('flex')
        slots = []

        for idx, pay_d in enumerate(paid):
            init_start = self._next_business_day(pay_d + timedelta(days=self.BUFFER_DAYS), leave_days)
            if init_start > today:
                break
            init_end = self._next_business_day(init_start + timedelta(days=self.INITIAL_DURATION_DAYS), leave_days)
            next_pay = paid[idx + 1] if idx + 1 < len(paid) else (init_start + timedelta(days=30))

            # --- Orden Inicial ---
            slots.append({
                'month': idx + 1,
                'ciclo': 'Orden Inicial',
                'anchor_payment': pay_d,
                'malla_start': init_start,
                'malla_end': init_end,
                'match_min': pay_d - timedelta(days=self.MATCH_TOLERANCE_DAYS),
                'match_max': init_start + timedelta(days=self.MATCH_TOLERANCE_DAYS + 3),
                'expired': today > init_end,
            })

            # --- Swap (D4: siempre 1) ---
            if plan_profile.get('includes_swap', True):
                if flex:
                    sw_start = init_start + timedelta(days=self.FLEX_SWAP_WINDOW[0])
                    sw_end = init_start + timedelta(days=self.FLEX_SWAP_WINDOW[1])
                else:
                    sw_start = init_end + timedelta(days=1)
                    sw_end = min(init_end + timedelta(days=self.INITIAL_DURATION_DAYS), next_pay)
                sw_end = min(sw_end, next_pay)
                slots.append({
                    'month': idx + 1,
                    'ciclo': 'Swap',
                    'anchor_payment': pay_d,
                    'malla_start': self._next_business_day(sw_start, leave_days),
                    'malla_end': self._next_business_day(sw_end, leave_days),
                    'match_min': sw_start - timedelta(days=1),
                    'match_max': sw_end + timedelta(days=self.MATCH_TOLERANCE_DAYS),
                    'expired': today > sw_end,
                })
        return slots

    # =========================================================================
    # 5. CRUCE CON ÓRDENES EXISTENTES Y RENTALS REALES
    # =========================================================================
    @api.model
    def _find_existing_order_for_slot(self, existing_orders, used_ids, slot):
        """C2: existing_orders ya viene filtrado por suscripción. Nunca cruza
        contra órdenes de otra suscripción del mismo cliente."""
        best = self.env['sale.order']
        best_score = (9, 9999)
        for order in existing_orders:
            if order.id in used_ids:
                continue
            ciclo_val = self._order_cycle(order)
            if ciclo_val in self.EXCLUDED_CYCLES:
                continue
            order_d = self._to_date(getattr(order, 'rental_start_date', False) or order.date_order)
            if not order_d or not (slot['match_min'] <= order_d <= slot['match_max']):
                continue
            ciclo_penalty = 0 if ciclo_val == slot['ciclo'] else 1
            # M1: preferir activas sobre canceladas ante igualdad.
            state_penalty = 1 if order.state == 'cancel' else 0
            diff = abs((order_d - slot['malla_start']).days)
            score = (ciclo_penalty + state_penalty, diff)
            if score < best_score:
                best, best_score = order, score
        return best

    @api.model
    def _odoo_order_covering_slot(self, SaleOrder, subscription, slot, used_ids):
        """Orden real de Odoo del cliente que empieza en la ventana del bloque.

        Odoo es la fuente de verdad de los arriendos: una orden real (no cancelada, no BTL, con
        prendas) cuenta aunque no esté ligada a la suscripción ni a un arriendo BO, siempre que
        no sea de otra suscripción. No se le escribe nada: solo evita crear un "beneficio no
        usado" donde Odoo muestra que sí se usó.
        """
        domain = SaleOrder._bo_rental_base_domain() + [
            ('partner_id', '=', subscription.partner_id.id),
            ('state', '!=', 'cancel'),
            ('rental_start_date', '>=', datetime.combine(slot['match_min'], time.min)),
            ('rental_start_date', '<=', datetime.combine(slot['match_max'], time.max)),
        ]
        if used_ids:
            domain.append(('id', 'not in', list(used_ids)))
        if 'x_studio_suscripcion_id' in SaleOrder._fields:
            f_sub = SaleOrder._fields['x_studio_suscripcion_id']
            sub_val = subscription.id if f_sub.type == 'many2one' else subscription.name
            domain += ['|', ('x_studio_suscripcion_id', '=', False), ('x_studio_suscripcion_id', '=', sub_val)]
        for order in SaleOrder.search(domain, order='rental_start_date asc, id asc'):
            if self._order_cycle(order) in self.EXCLUDED_CYCLES or SaleOrder._bo_is_btl_order(order):
                continue
            if SaleOrder._bo_garment_lines(order):
                return order
        return SaleOrder.browse()

    @api.model
    def _find_real_rental_for_slot(self, rental_rows, used_rentals, slot):
        """Casa un rental REAL (fechas reales) con el bloque de malla.
        A3: filas sin id no se reutilizan (se marcan por índice)."""
        best, best_diff = None, 10 ** 9
        for i, row in enumerate(rental_rows or []):
            key = (row.get('rental_id') or '').strip() or ('idx:%d' % i)
            if key in used_rentals:
                continue
            start_d = self._parse_date(row.get('rental_start'))
            if not start_d:
                continue
            if slot['match_min'] <= start_d <= slot['match_max']:
                diff = abs((start_d - slot['malla_start']).days)
                if diff < best_diff:
                    best, best_diff = (row, key), diff
        return best  # (row, key) o None

    # =========================================================================
    # 6. SINCRONIZACIÓN DE UNA SUSCRIPCIÓN (motor principal)
    # =========================================================================
    @api.model
    def sync_subscription_continuity(self, subscription, paid_dates, plan_name=False,
                                     rental_rows=None, order_rows=None, up_to_date=None):
        """Genera/concilia los bloques de una suscripción OULAPLAN.
        - paid_dates: fechas de pagos 'paid' (ancla real, D1).
        - rental_rows: filas de `rentals` del cliente (fechas reales).
        """
        SaleOrder = self.env['sale.order']
        rental_rows = list(rental_rows or [])
        plan_profile = self._plan_profile(plan_name or subscription.name)
        slots = self._generate_slots_from_payments(paid_dates, plan_profile, up_to_date=up_to_date)

        tcn_tmpl = self._resolve_order_template(subscription=subscription,
                                                partner=subscription.partner_id, is_btl=False)

        # C2: alcance ESTRICTO de suscripción.
        domain = [('partner_id', '=', subscription.partner_id.id)]
        if 'x_studio_suscripcion_id' in SaleOrder._fields:
            f_sub = SaleOrder._fields['x_studio_suscripcion_id']
            sub_val = subscription.id if f_sub.type == 'many2one' else subscription.name
            domain.append(('x_studio_suscripcion_id', '=', sub_val))
        else:
            # Sin el Studio field no podemos aislar la suscripción con seguridad:
            # restringimos por nombre OULAPLAN del propio contrato para no robar
            # órdenes de otras suscripciones del mismo cliente.
            domain.append(('origin', 'ilike', subscription.name or 'OULAPLAN'))

        existing_orders = SaleOrder.search(domain, order='date_order asc, id asc')
        used_order_ids = set()
        used_rentals = set()
        prev_order = self.env['sale.order']
        last_active = self.env['sale.order']
        stats = defaultdict(int)

        for slot in slots:
            start_dt = datetime.combine(slot['malla_start'], time(12, 0, 0))
            end_dt = datetime.combine(slot['malla_end'], time(12, 0, 0))
            existing = self._find_existing_order_for_slot(existing_orders, used_order_ids, slot)
            real = self._find_real_rental_for_slot(rental_rows, used_rentals, slot)
            real_row, real_key = (real if real else (None, None))

            if existing:
                used_order_ids.add(existing.id)
                # Odoo es la fuente de verdad: a una orden existente solo se le marca la malla. Sus
                # fechas reales no se reemplazan por las de BO y el arriendo BO lo vincula el
                # importador de rentals (con calce por ID, prendas y ciclo), no la cercanía de fechas.
                upd = self._build_slot_write(SaleOrder, slot, prev_order, None, subscription, existing)
                if upd:
                    existing.write(upd)
                if real_key:
                    used_rentals.add(real_key)
                stats['kept'] += 1
                prev_order = existing
                if existing.state != 'cancel':
                    last_active = existing
                continue

            # No existe orden en la slot.
            if not real_row and not slot['expired']:
                # Beneficio aún vigente, sin uso todavía: no creamos nada.
                stats['open_pending'] += 1
                continue

            if real_row:
                # Regla dic-2026: las órdenes reales de arriendo SOLO las crea el importador de
                # rentals (upsert_from_bo_rental). La malla no crea órdenes 'BO-REAL': si el
                # importador ya la creó (cualquier suscripción/fecha), solo se le marca la malla.
                rid = (real_row.get('rental_id') or '').strip()
                by_rental = SaleOrder._bo_orders_linked_to_rental(rid).filtered(
                    lambda o: o.state != 'cancel' and o.id not in used_order_ids
                )[:1] if rid else SaleOrder.browse()
                if real_key:
                    used_rentals.add(real_key)
                if by_rental:
                    used_order_ids.add(by_rental.id)
                    upd = self._build_slot_write(SaleOrder, slot, prev_order, None, subscription, by_rental)
                    if upd:
                        by_rental.write(upd)
                    stats['kept'] += 1
                    prev_order = last_active = by_rental
                    continue
                covering = self._odoo_order_covering_slot(SaleOrder, subscription, slot, used_order_ids)
                if covering:
                    used_order_ids.add(covering.id)
                    stats['covered_in_odoo'] += 1
                    prev_order = last_active = covering
                else:
                    stats['real_pending_rental_sync'] += 1
                continue

            # Beneficio expirado sin arriendo en BO: si Odoo tiene una orden real del cliente en esa
            # ventana (creada o cambiada en Odoo, p. ej. una influencer), el beneficio sí se usó.
            covering = self._odoo_order_covering_slot(SaleOrder, subscription, slot, used_order_ids)
            if covering:
                used_order_ids.add(covering.id)
                stats['covered_in_odoo'] += 1
                prev_order = last_active = covering
                continue

            vals = self._build_slot_create(SaleOrder, slot, prev_order, real_row,
                                           subscription, tcn_tmpl, start_dt, end_dt)
            order = SaleOrder.create(vals)
            # Beneficio no usado (expirado): orden "gap" que se registra cancelada para trazabilidad.
            order.with_context(disable_cancel_warning=True).action_cancel()
            stats['created_unused'] += 1
            prev_order = order
            if order.state != 'cancel':
                last_active = order

        return dict(stats)

    @api.model
    def _build_slot_write(self, SaleOrder, slot, prev_order, real_row, subscription, order=None):
        """Campos a actualizar en una orden existente de la slot."""
        upd = {}
        # Malla teórica (siempre refrescamos el rango calculado).
        self._write_malla_range(upd, SaleOrder, slot)
        # Fechas REALES desde el rental solo para órdenes que crea la malla. A las órdenes
        # existentes se les pasa real_row=None: Odoo es la fuente de verdad de sus fechas.
        if real_row:
            self._write_real_dates(upd, SaleOrder, real_row)
        # Ciclo: solo si aún no está puesto (no pisar curaduría manual).
        if order is not None and not self._order_cycle(order):
            self._write_cycle(upd, SaleOrder, slot['ciclo'])
        if slot['ciclo'] == 'Swap' and prev_order and \
                (order is None or not (getattr(order, 'x_bo_prev_order_id', False)
                                       or getattr(order, 'x_studio_orden_anterior', False))):
            self._write_prev_order(upd, SaleOrder, prev_order)
        return upd

    @api.model
    def _build_slot_create(self, SaleOrder, slot, prev_order, real_row, subscription,
                           tcn_tmpl, start_dt, end_dt):
        origin = 'BO-REAL' if real_row else 'BENEFICIO-NO-USADO'
        vals = {
            'partner_id': subscription.partner_id.id,
            'date_order': start_dt,
            'is_rental_order': True,
            'origin': origin,
        }
        if tcn_tmpl and 'sale_order_template_id' in SaleOrder._fields:
            vals['sale_order_template_id'] = tcn_tmpl.id
        self._set_field_safe(vals, SaleOrder, 'x_studio_suscripcion_id', subscription)
        # C3: enlace nativo de suscripción (contrato principal).
        if 'subscription_id' in SaleOrder._fields and subscription:
            vals['subscription_id'] = subscription.id
        self._write_cycle(vals, SaleOrder, slot['ciclo'])
        self._write_malla_range(vals, SaleOrder, slot)
        if slot['ciclo'] == 'Swap' and prev_order:
            self._write_prev_order(vals, SaleOrder, prev_order)
        if real_row:
            self._write_real_dates(vals, SaleOrder, real_row)
        else:
            # Sin rental real: usamos la malla como marcador (orden que se cancelará).
            if 'rental_start_date' in SaleOrder._fields:
                vals['rental_start_date'] = start_dt
            if 'rental_return_date' in SaleOrder._fields:
                vals['rental_return_date'] = end_dt
        return vals

    @api.model
    def _write_malla_range(self, vals, SaleOrder, slot):
        """Malla TEÓRICA en campos de MÓDULO (x_bo_malla_start / x_bo_malla_end).
        En transición, refleja el inicio también en x_studio_rental_period si existe.
        Las fechas REALES van en rental_start_date / rental_return_date.
        """
        start_dt = datetime.combine(slot['malla_start'], time(12, 0, 0))
        end_dt = datetime.combine(slot['malla_end'], time(12, 0, 0))
        if 'x_bo_malla_start' in SaleOrder._fields:
            vals['x_bo_malla_start'] = start_dt
        if 'x_bo_malla_end' in SaleOrder._fields:
            vals['x_bo_malla_end'] = end_dt
        # Espejo de compatibilidad con el campo Studio (a deprecar).
        if 'x_studio_rental_period' in SaleOrder._fields:
            f = SaleOrder._fields['x_studio_rental_period']
            if f.type == 'datetime':
                vals['x_studio_rental_period'] = start_dt
            elif f.type == 'date':
                vals['x_studio_rental_period'] = slot['malla_start']

    @api.model
    def _write_real_dates(self, vals, SaleOrder, real_row):
        """Fechas REALES desde `rentals`/`return-orders` + id del rental BO."""
        start_d = self._parse_date(real_row.get('rental_start'))
        ret_d = self._parse_date(real_row.get('rental_return'))
        if start_d and 'rental_start_date' in SaleOrder._fields:
            vals['rental_start_date'] = datetime.combine(start_d, time(12, 0, 0))
        if ret_d and 'rental_return_date' in SaleOrder._fields:
            vals['rental_return_date'] = datetime.combine(ret_d, time(12, 0, 0))
        # ID de arriendo BO en los campos reales del modelo (módulo y Studio).
        rid = (real_row.get('rental_id') or '').strip()
        if rid:
            for fname in ('x_bo_rental_id', 'x_studio_bo_rental_id', 'bo_rental_id'):
                if fname in SaleOrder._fields:
                    self._set_field_safe(vals, SaleOrder, fname, rid)

    # =========================================================================
    # 7. PLANTILLA DE COTIZACIÓN (sin cambios de lógica, con fallback seguro)
    # =========================================================================
    @api.model
    def _resolve_order_template(self, subscription=False, partner=False, is_btl=False):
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
        # Fallback: no forzar Premium si no se detecta plan -> dejar vacío.
        return Template.browse()

    # =========================================================================
    # 7b. ENCADENAMIENTO DE RENOVACIÓN / CHURN (C3) — campos nativos
    # =========================================================================
    @api.model
    def _link_renewal_chain(self, subscription):
        """D/C3: si el cliente tuvo suscripciones OULAPLAN previas (churn + re-alta),
        enlaza la actual con la anterior usando los campos nativos de Odoo:
          - subscription_id  = contrato padre (la suscripción inmediatamente anterior)
          - origin_order_id  = primer contrato de la cadena
        Solo escribe si están vacíos (no pisa un enlace existente).
        """
        SaleOrder = self.env['sale.order']
        if 'subscription_id' not in SaleOrder._fields:
            return False
        subs = SaleOrder.search([
            ('partner_id', '=', subscription.partner_id.id),
            ('is_subscription', '=', True),
            ('name', 'ilike', 'OULAPLAN'),
        ], order='date_order asc, id asc')
        if len(subs) < 2:
            return False
        first = subs[0]
        prev = SaleOrder
        for s in subs:
            if s.id == subscription.id:
                break
            prev = s
        vals = {}
        if prev and not subscription.subscription_id:
            vals['subscription_id'] = prev.id
        if 'origin_order_id' in SaleOrder._fields and first.id != subscription.id \
                and not getattr(subscription, 'origin_order_id', False):
            vals['origin_order_id'] = first.id
        if vals:
            subscription.write(vals)
            return True
        return False

    # =========================================================================
    # 8. ORQUESTADOR (lo llama el wizard Opción B)
    # =========================================================================
    @api.model
    def process_subscription_batch(self, subs_payload, up_to_date=None):
        """subs_payload: lista de dicts, uno por suscripción OULAPLAN de Odoo:
            {
              'subscription': recordset sale.order (contrato),
              'plan': 'Premium',
              'payments': [{state, plan, method, pay_date, created_at, ext_ref, mp_payment_id}, ...],
              'rentals':  [{rental_id, rental_start, rental_return}, ...],
            }
        """
        summary = defaultdict(int)
        summary['subs'] = len(subs_payload or [])
        for item in (subs_payload or []):
            sub = item['subscription']
            pays = item.get('payments') or []
            canje = self._is_canje_subscription(sub, pays)

            if canje:
                # D5: sin MP; ancla = inicio de suscripción BO / primer rental.
                anchor = self._to_date(getattr(sub, 'start_date', False) or sub.date_order)
                paid_dates = [anchor] if anchor else []
                summary['canje'] += 1
            else:
                first_paid, info = self._first_paid_date(pays, partner=sub.partner_id)
                if info.get('test_plan') and not self._has_real_history(sub.partner_id):
                    summary['skip_test'] += 1
                    continue
                if not first_paid:
                    # D5/D2: sin registro MP válido -> pendiente, nunca anclar falso.
                    summary['skip_no_payment'] += 1
                    continue
                # Todas las fechas 'paid' (una por mes) para construir la malla completa.
                paid_dates = sorted({
                    self._parse_date(r.get('pay_date'))
                    for r in pays
                    if (r.get('state') or '').lower() in self.PAID_STATES
                    and not self._is_test_plan(r.get('plan'))
                    and self._payment_is_real(r)
                    and self._parse_date(r.get('pay_date'))
                })

            # C3: enlazar cadena de renovación por churn (campos nativos).
            if self._link_renewal_chain(sub):
                summary['renewal_linked'] += 1

            st = self.sync_subscription_continuity(
                subscription=sub,
                paid_dates=paid_dates,
                plan_name=item.get('plan'),
                rental_rows=item.get('rentals'),
                up_to_date=up_to_date,
            )
            for k, v in st.items():
                summary[k] += v
        return dict(summary)
