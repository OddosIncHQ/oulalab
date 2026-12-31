from datetime import datetime, timedelta
import re
from markupsafe import Markup
from odoo import api, fields, models
from . import bo_rental_matching as brm
from .bo_sync_rules import (
    BTL_NO_ACTION,
    BTL_PREGUNTA,
    PAYMENT_NOTE_TITLE,
    bo_manual_reservation_skip_reason,
    bo_payment_is_latest,
    bo_payment_note_matches,
    btl_booking_phase,
    btl_cycle_value,
    btl_dudas,
    btl_es_historia,
    btl_hold_abierto,
    btl_link_reason,
    btl_net_price,
    btl_order_code,
    btl_parse_clock,
    btl_prueba,
    btl_set_piece_count,
    btl_window_utc,
    local_day,
)
from .res_partner import parse_bo_iso_datetime


SPANISH_MONTHS = {
    'ene': 1, 'feb': 2, 'mar': 3, 'abr': 4, 'may': 5, 'jun': 6,
    'jul': 7, 'ago': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dic': 12,
}


def _pick(row, candidates):
    lower_map = {str(k).lstrip('\ufeff').strip().lower(): v for k, v in row.items() if k is not None}
    for cand in candidates:
        val = lower_map.get(cand.lower())
        if val is not None and str(val).strip() != '':
            return str(val).strip()
    return ''


# Estados de contrato que una fila de BO no puede pausar ni cancelar sin que
# Mercado Pago lo confirme.
BO_GUARDED_SUBSCRIPTION_STATES = ('3_progress', '4_paused', '5_renewed')


def bo_subscription_state_block(current_state, status_raw, has_expiration, mp_status):
    """Motivo para NO aplicar el estado ("paused"/"cancelled") de una fila de
    suscripci\u00f3n BO sobre un contrato existente, o None si se puede aplicar.

    BO exporta varias filas por contrato: el ciclo vigente, subciclos mensuales y
    registros de la migraci\u00f3n del 24-ago sin fecha de expiraci\u00f3n. Antes ganaba la
    \u00faltima fila aplicada: una "paused" pausaba el contrato y la "cancelled"
    siguiente lo cancelaba, porque la confirmaci\u00f3n de Mercado Pago solo se exig\u00eda
    a contratos en progreso (dic-2026: Paula Barrios, Magdalena Rodr\u00edguez).

    Reglas, solo para contratos en progreso, pausados o renovados:
      - una fila sin fecha de expiraci\u00f3n nunca cambia el estado;
      - cancelar exige que MP informe la suscripci\u00f3n cancelada;
      - pausar exige que MP informe la suscripci\u00f3n pausada.
    """
    status = (status_raw or '').strip().lower()
    is_cancel = status in ('cancelled', 'canceled', 'churned')
    is_pause = status == 'paused'
    if not (is_cancel or is_pause) or current_state not in BO_GUARDED_SUBSCRIPTION_STATES:
        return None
    if not has_expiration:
        return ("fila sin fecha de expiraci\u00f3n (registro de la migraci\u00f3n de BO), "
                "que no cambia el estado del contrato")
    if is_cancel and mp_status != 'cancelled':
        return {
            'active': "Mercado Pago informa la suscripci\u00f3n VIGENTE",
            'paused': "Mercado Pago informa la suscripci\u00f3n pausada (no cancelada)",
        }.get(mp_status, "sin dato de Mercado Pago que confirme la baja")
    if is_pause and current_state != '4_paused' and mp_status != 'paused':
        return {
            'active': "Mercado Pago informa la suscripci\u00f3n VIGENTE",
            'cancelled': "Mercado Pago informa la suscripci\u00f3n cancelada, no pausada",
        }.get(mp_status, "sin dato de Mercado Pago que confirme la pausa")
    return None


def _parse_mp_date(raw_str, reference_dt=None):
    if not raw_str:
        return False
    s = str(raw_str).strip().lower()
    m = re.match(r'^(\d{1,2})\s+([a-z]{3})\s+(\d{1,2}):(\d{2})', s)
    if not m:
        return False
    day = int(m.group(1))
    mon = SPANISH_MONTHS.get(m.group(2))
    hour = int(m.group(3))
    minute = int(m.group(4))
    if not mon:
        return False
    ref = reference_dt or datetime.utcnow()
    year = ref.year
    try:
        dt = datetime(year, mon, day, hour, minute)
        if dt > ref + timedelta(days=7):
            dt = datetime(year - 1, mon, day, hour, minute)
        return dt
    except ValueError:
        return False


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    x_bo_sync_status = fields.Char(string='Estado Sincronización BO', readonly=True, copy=False)
    x_bo_return_order_id = fields.Char(string='ID Orden Devolución BO', index=True, copy=False, readonly=True)
    x_bo_return_status = fields.Char(string='Estado Devolución BO', copy=False, readonly=True)
    x_bo_order_code = fields.Char(string='Código Pedido / Suscripción BO', index=True, copy=False, readonly=True)
    x_bo_rental_id = fields.Char(string='ID Alquiler BO', index=True, copy=False, readonly=True)
    x_bo_btl_booking_id = fields.Char(string='ID Reserva Book The Look (BO)', index=True, copy=False, readonly=True)
    # Hold de la reserva BTL: los pagos BO de la reserva traen la referencia 'btl:<hold>'.
    x_bo_btl_hold_id = fields.Char(string='ID Hold Book The Look (BO)', index='btree_not_null',
                                   copy=False, readonly=True)
    x_bo_subscription_id = fields.Char(string='ID Suscripción BO', index=True, copy=False, readonly=True)
    x_bo_channel = fields.Char(string='Canal Origen BO', copy=False, readonly=True)
    x_bo_last_sync_at = fields.Datetime(string='Fecha Última Sync BO', copy=False, readonly=True)
    x_bo_last_payment_id = fields.Char(string='Último ID Pago BO', copy=False, readonly=True)
    x_bo_last_payment_status = fields.Char(string='Estado Último Pago BO', copy=False, readonly=True)
    x_bo_last_payment_amount = fields.Float(string='Monto Último Pago BO (CLP)', copy=False, readonly=True)
    x_bo_last_payment_method = fields.Char(string='Método Último Pago BO', copy=False, readonly=True)
    x_bo_last_payment_date = fields.Datetime(string='Fecha Último Pago BO', copy=False, readonly=True)
    x_bo_mp_operation_id = fields.Char(string='N° Operación Mercado Pago', index=True, copy=False, readonly=True)
    x_bo_mp_external_ref = fields.Char(string='Referencia Externa MP (Sync)', index=True, copy=False, readonly=True)
    x_bo_review_pending = fields.Boolean(
        string='Por revisar (sin arriendo)', default=False, copy=False, index=True,
        help='Contrato de suscripción con pago pero sin orden de arriendo (RO) vinculada. '
             'Queda en Presupuesto y fuera de reportes hasta que se vincule un arriendo; '
             'el sync lo limpia solo cuando aparece el RO.')

    @api.model
    def _filter_existing_fields(self, vals):
        return {k: v for k, v in vals.items() if k in self._fields}

    @api.model
    def _get_fallback_rental_product(self):
        """Servicio 'Cupo de Prenda Arriendo BO' (se crea o reactiva si falta).

        Antes, si no existía, se tomaba el primer producto arrendable: una prenda real (p. ej.
        el bolso Coosy Aila) terminaba en órdenes de relleno y reservaba stock. Nunca más.
        """
        return self._bo_fallback_product(create=True)

    def _trigger_physical_stock_reservation(self):
        for order in self:
            pickings = order.picking_ids.filtered(lambda p: p.state in ('draft', 'confirmed', 'waiting', 'assigned'))
            if pickings:
                pickings.action_assign()

    @api.model
    def _find_oulaplan_contract(self, bo_sub_id=None, partner=None, mp_op_id=None, mp_ext_ref=None):
        base_dom = [('name', '=ilike', 'OULAPLAN-%')]
        if bo_sub_id:
            sub = self.search(
                base_dom + ['|', ('x_bo_order_code', '=', bo_sub_id), ('x_studio_bo_order_code', '=', bo_sub_id)],
                order='id desc',
                limit=1,
            )
            if sub:
                return sub

        if mp_op_id and 'x_studio_numero_operacion_mercado_pago' in self._fields:
            sub = self.search(
                base_dom + [('x_studio_numero_operacion_mercado_pago', '=', str(mp_op_id).strip())],
                order='id desc',
                limit=1,
            )
            if sub:
                return sub

        if mp_ext_ref and 'x_studio_referencia_externa_mercado_pago' in self._fields:
            sub = self.search(
                base_dom + [('x_studio_referencia_externa_mercado_pago', 'ilike', str(mp_ext_ref).strip())],
                order='id desc',
                limit=1,
            )
            if sub:
                return sub

        if partner:
            sub = self.search(
                base_dom + [
                    ('partner_id', '=', partner.id),
                    ('subscription_state', 'in', ('3_progress', '4_paused', '2_renewal')),
                ],
                order='id desc',
                limit=1,
            )
            if sub:
                return sub
            sub = self.search(
                base_dom + [
                    ('partner_id', '=', partner.id),
                    ('state', '=', 'sale'),
                ],
                order='id desc',
                limit=1,
            )
            if sub:
                return sub

            # Sanar duplicados: si el partner del pedido no tiene contrato, buscar
            # el contrato en contactos de la MISMA identidad (mismo RUT o nombre),
            # p. ej. cuando el cliente cambió de email y el contrato quedó en el
            # contacto anterior (caso Magdalena Rodriguez: pedido en 2297 sin
            # contrato, OULAPLAN en 734).
            siblings = partner._bo_identity_siblings(partner)
            if siblings:
                sub = self.search(
                    base_dom + [
                        ('partner_id', 'in', siblings.ids),
                        ('subscription_state', 'in', ('3_progress', '4_paused', '2_renewal')),
                    ],
                    order='id desc',
                    limit=1,
                )
                if sub:
                    return sub
                sub = self.search(
                    base_dom + [
                        ('partner_id', 'in', siblings.ids),
                        ('state', '=', 'sale'),
                    ],
                    order='id desc',
                    limit=1,
                )
                if sub:
                    return sub

        return self.browse()

    def _resolve_rental_order_name(self, active_sub=None, channel='subscription'):
        SeqModel = self.env['oulalab.bo.rental.sequence']
        if active_sub and active_sub.order_line:
            prod = active_sub.order_line[0].product_id
            pmap = self.env['oulalab.bo.plan.map'].search([('product_id', '=', prod.id)], limit=1)
            if pmap and pmap.rental_sequence_id and pmap.rental_sequence_id.ir_sequence_id:
                return pmap.rental_sequence_id.ir_sequence_id.next_by_id()
        return SeqModel.get_next_order_name(channel=channel)

    @api.model
    def _has_billing_invoice_in_odoo(self, partner=None, contract=None, bo_sub_id=None):
        """Verifica si existe al menos una factura de venta publicada en Odoo para el cliente o contrato."""
        Move = self.env['account.move']
        if 'move_type' not in Move._fields:
            return False

        domains = []
        if contract:
            so_ids = contract.ids
            if 'invoice_ids' in contract._fields and contract.invoice_ids:
                posted_linked = contract.invoice_ids.filtered(
                    lambda m: m.move_type == 'out_invoice' and m.state == 'posted'
                )
                if posted_linked:
                    return True
            if contract.name:
                domains.append([
                    ('move_type', '=', 'out_invoice'),
                    ('state', '=', 'posted'),
                    ('invoice_origin', 'ilike', contract.name),
                ])
            if so_ids and 'sale_line_ids' in Move._fields:
                domains.append([
                    ('move_type', '=', 'out_invoice'),
                    ('state', '=', 'posted'),
                    ('invoice_line_ids.sale_line_ids.order_id', 'in', so_ids),
                ])

        if bo_sub_id:
            domains.append([
                ('move_type', '=', 'out_invoice'),
                ('state', '=', 'posted'),
                '|',
                ('invoice_origin', 'ilike', str(bo_sub_id).strip()),
                ('ref', 'ilike', str(bo_sub_id).strip()),
            ])

        if partner:
            domains.append([
                ('move_type', '=', 'out_invoice'),
                ('state', '=', 'posted'),
                ('partner_id', '=', partner.id),
            ])

        for dom in domains:
            if Move.search_count(dom):
                return True
        return False

    @api.model
    def _has_prior_order_or_invoice(self, partner=None, contract=None, bo_sub_id=None):
        """Verifica si el cliente/suscripción ya tiene factura publicada o alguna orden/alquiler en Odoo."""
        if self._has_billing_invoice_in_odoo(partner=partner, contract=contract, bo_sub_id=bo_sub_id):
            return True

        domain_clauses = []
        if bo_sub_id:
            sub_clean = str(bo_sub_id).strip()
            domain_clauses.append(('x_bo_subscription_id', '=', sub_clean))
            domain_clauses.append(('x_bo_order_code', '=', sub_clean))
            domain_clauses.append(('bo_order_ref', '=', sub_clean))
            if 'x_studio_bo_order_code' in self._fields:
                domain_clauses.append(('x_studio_bo_order_code', '=', sub_clean))

        if partner:
            domain_clauses.append(('partner_id', '=', partner.id))

        if not domain_clauses:
            return False

        dom = [('id', '!=', contract.id)] if contract else []
        if len(domain_clauses) == 1:
            dom.append(domain_clauses[0])
        else:
            dom.extend(['|'] * (len(domain_clauses) - 1))
            dom.extend(domain_clauses)

        return bool(self.search_count(dom))

    @api.model
    def _is_test_subscription_row(self, client_name='', email='', plan_code='', bo_sub_id=''):
        """Detecta nombres, correos o referencias típicas de pruebas/internos."""
        combined = f"{client_name or ''} {email or ''} {plan_code or ''} {bo_sub_id or ''}".lower()
        test_tokens = (
            'prueba', 'test', 'acidlabs', 'acid', 'demo', 'dummy',
            'qa', 'sandbox', 'fake', 'ejemplo', 'sample', 'oulalab.com',
            'vilensky', 'aizuriet', 'aizurieta',
        )
        return any(tok in combined for tok in test_tokens)

    @api.model
    def _has_suspicious_test_signals(self, client_name='', email='', plan_code='', bo_sub_id=''):
        """
        Heurística general para detectar registros de prueba futuros sin depender
        únicamente de palabras clave fijas.
        """
        if self._is_test_subscription_row(
            client_name=client_name,
            email=email,
            plan_code=plan_code,
            bo_sub_id=bo_sub_id,
        ):
            return True

        name_clean = re.sub(r'\s+', ' ', (client_name or '').strip())
        email_clean = (email or '').strip().lower()

        # Nombre vacío o de una sola palabra corta (ej. "asd", "x", "user")
        if not name_clean:
            return True
        parts = [p for p in name_clean.split(' ') if p]
        if len(parts) == 1 and len(parts[0]) <= 4:
            return True

        # Caracteres repetidos 3 o más veces seguidas (ej. "aaa", "111", "xxx")
        combined_alpha = f"{name_clean.lower()} {email_clean}"
        if re.search(r'(.)\1{2,}', combined_alpha):
            return True

        # Secuencias numéricas o de teclado obvias
        if re.search(r'(1234|qwerty|asdf|zxcv)', combined_alpha):
            return True

        # Correo inexistente, sin '@' o de dominios temporales/desechables conocidos
        if email_clean:
            if '@' not in email_clean or '.' not in email_clean.split('@')[-1]:
                return True
            domain = email_clean.split('@')[-1]
            temp_domains = (
                'mailinator.com', 'guerrillamail.com', 'tempmail.com',
                '10minutemail.com', 'yopmail.com', 'trashmail.com', 'example.com',
            )
            if domain in temp_domains:
                return True

        return False

    @api.model
    def _is_short_lived_cancelled_test(self, is_cancelled, start_dt, next_dt, min_days=3):
        """
        Detecta suscripciones canceladas con vigencia muy corta (típico de pruebas
        que se crean y cancelan de inmediato), sin afectar ciclos reales.
        """
        if not is_cancelled:
            return False
        if not start_dt or not next_dt:
            return True
        delta_days = (next_dt.date() - start_dt.date()).days
        return delta_days < min_days

    # -------------------------------------------------------------------------
    # 1. SUSCRIPCIONES (subscriptions-*.csv -> 1 Contrato OULAPLAN por cliente/plan)
    # -------------------------------------------------------------------------
    @api.model
    def upsert_from_bo_subscription(self, row, dry_run=False, external_payment_evidence=False):
        # external_payment_evidence=True: el llamador ya verificó que existe un pago
        # BO validado para este cliente (ver _contract_from_validated_payment). En ese
        # caso el pago ES la evidencia que respalda el alta, de modo que se omiten las
        # guardas que descartan altas nuevas "sin pago ni arriendo" o con pinta de test.
        bo_sub_id = _pick(row, ['ID'])
        client_name = _pick(row, ['Cliente', 'Nombre'])
        email = _pick(row, ['Email', 'Correo']).lower()
        plan_code = _pick(row, ['Plan de arriendo', 'Plan'])
        status_raw = _pick(row, ['Estado']).lower() or 'active'
        start_str = _pick(row, ['Inicio'])
        next_inv_str = _pick(row, ['Expiración'])

        if not client_name and not email and not bo_sub_id:
            return 'skipped', self.browse(), 'Fila de suscripción sin Cliente ni ID.'

        Partner = self.env['res.partner']
        partner = Partner._find_bo_partner(email=email, name=client_name)
        existing = self._find_oulaplan_contract(bo_sub_id=bo_sub_id, partner=partner)

        start_dt, _ = parse_bo_iso_datetime(start_str)
        next_dt, _ = parse_bo_iso_datetime(next_inv_str)

        is_cancelled = status_raw in ('cancelled', 'canceled', 'churned')
        is_paused = status_raw in ('paused',)

        has_invoice = self._has_billing_invoice_in_odoo(
            partner=partner,
            contract=existing,
            bo_sub_id=bo_sub_id,
        )
        has_prior_activity = self._has_prior_order_or_invoice(
            partner=partner,
            contract=existing,
            bo_sub_id=bo_sub_id,
        )
        looks_like_test = self._has_suspicious_test_signals(
            client_name=client_name,
            email=email,
            plan_code=plan_code,
            bo_sub_id=bo_sub_id,
        )
        is_short_cancelled_test = self._is_short_lived_cancelled_test(
            is_cancelled=is_cancelled,
            start_dt=start_dt,
            next_dt=next_dt,
            min_days=3,
        )

        # Omitir altas nuevas canceladas de vigencia corta sin contrato ni factura previa
        if not existing and not has_invoice and is_short_cancelled_test and not external_payment_evidence:
            days_span = (next_dt.date() - start_dt.date()).days if (start_dt and next_dt) else 0
            return 'skipped', self.browse(), (
                f"Suscripción cancelada de vigencia corta omitida ({days_span} días) sin contrato ni factura en Odoo "
                f"({client_name or 'N/A'} | {email or 'N/A'} | ID={bo_sub_id or 'N/A'})."
            )

        # Omitir suscripciones con señales de prueba sin contrato ni factura/orden previa en Odoo
        if looks_like_test and not existing and not has_prior_activity and not external_payment_evidence:
            return 'skipped', self.browse(), (
                f"Suscripción de prueba/sospechosa omitida sin contrato, orden ni factura en Odoo "
                f"({client_name or 'N/A'} | {email or 'N/A'} | ID={bo_sub_id or 'N/A'})."
            )

        # Guarda "opción simple": un contrato de suscripción sin arriendo (RO) solo se
        # crea/mantiene si hay evidencia de pago. Sin pago ni RO -> se omite (evita
        # suscripciones de prueba). Con pago pero sin RO -> queda "Por revisar" y en
        # estado Presupuesto (no se confirma) hasta que se vincule un arriendo. El sync
        # recalcula el flag en cada corrida, así que se limpia solo al aparecer el RO.
        has_rental_order = bool(partner) and self.search_count([
            ('partner_id', '=', partner.id), ('x_bo_rental_id', '!=', False),
        ]) > 0
        has_payment_evidence = bool(has_invoice or has_prior_activity or external_payment_evidence)
        review_pending = not has_rental_order
        if not existing and not has_rental_order and not has_payment_evidence:
            return 'skipped', self.browse(), (
                f"Suscripción sin pago ni arriendo en Odoo omitida "
                f"({client_name or 'N/A'} | {email or 'N/A'} | ID={bo_sub_id or 'N/A'})."
            )

        if not partner and not dry_run:
            chile = self.env.ref('base.cl', raise_if_not_found=False)
            partner = Partner.create({
                'name': client_name or email,
                'email': email or False,
                'company_type': 'person',
                'is_oulalab_member': True,
                'country_id': chile.id if chile else False,
            })

        PlanMap = self.env['oulalab.bo.plan.map']
        company_id = PlanMap._oulalab_company_id()
        # Plan por nombre sin espacios repetidos ("Premium  Summer" = "Premium Summer"). Sin
        # plan mapeado no se adivina el producto: un contrato existente conserva su línea y
        # uno nuevo no se crea (antes se tomaba el primer producto recurrente y se reemplazaba
        # la línea del contrato con él).
        plan_map, plan_motivo = PlanMap._find_bo_plan(name=plan_code) if plan_code else (PlanMap.browse(), '')
        product = plan_map.product_id if plan_map else self.env['product.product']
        if product and product.company_id.id != company_id:
            plan_motivo = (f"el producto {product.display_name} del plan no es de la compañía "
                           f"{company_id}")
            product = self.env['product.product']
        plan_aviso = ''
        if not product:
            plan_aviso = (f"Plan BO '{plan_code}' sin producto de la compañía {company_id} en "
                          f"OulaLab BO Sync > Planes y Productos"
                          f"{': ' + plan_motivo if plan_motivo else ''}")
            if not existing:
                return 'error', self.browse(), f"{plan_aviso}. Importe o corrija plans-*.csv."

        # Proteger contrato activo contra ciclos históricos de 30 días más antiguos
        if existing and next_dt and 'next_invoice_date' in existing._fields and existing.next_invoice_date:
            if next_dt.date() < existing.next_invoice_date:
                return 'skipped', existing, (
                    f"Ciclo histórico omitido para {existing.name}: expiración BO ({next_dt.date()}) "
                    f"es anterior a la vigencia actual en Odoo ({existing.next_invoice_date})."
                )

        if (
            existing
            and (is_cancelled or is_paused)
            and 'subscription_state' in existing._fields
            and existing.subscription_state in BO_GUARDED_SUBSCRIPTION_STATES
        ):
            # Una cancelación o pausa que llega por un CICLO MENSUAL de BO, o por un
            # registro de la migración, no prueba el estado real: BO genera subciclos
            # mensuales para calzar cada cobro en el webhook de Mercado Pago. La fuente de
            # verdad (authorized / paused / cancelled) es el preapproval de MP. Por eso no
            # se pausa ni se cancela un contrato vigente salvo que MP lo confirme.
            mp_status = None
            if next_dt:
                try:
                    mp_status = self.env['oulalab.mp.preapproval'].status_for(
                        external_reference=bo_sub_id, email=email, bo_sub_id=bo_sub_id,
                    )
                except KeyError:
                    mp_status = None
            motivo = bo_subscription_state_block(
                existing.subscription_state, status_raw, bool(next_dt), mp_status,
            )
            if motivo:
                accion = 'Cancelación' if is_cancelled else 'Pausa'
                return 'skipped', existing, (
                    f"{accion} informada por BO para el contrato vigente {existing.name} no se "
                    f"registra: {motivo}. Un ciclo mensual o un registro de la migración en BO no "
                    f"prueba la baja; el estado real es el del preapproval de Mercado Pago."
                )
            # Mercado Pago confirma la baja o la pausa: se registra lo que informa BO (estado BO
            # y una nota), pero el contrato no se cierra ni se pausa desde el sync.

        # Proteger contrato activo contra ciclos futuros pre-creados (ej. 3 días antes por cron BO)
        today = fields.Date.today()
        if (
            existing
            and start_dt
            and start_dt.date() > today
            and 'subscription_state' in existing._fields
            and existing.subscription_state == '3_progress'
            and status_raw != 'active'
        ):
            return 'skipped', existing, (
                f"Ciclo futuro pre-creado omitido para {existing.name}: inicia el {start_dt.date()} "
                f"en estado '{status_raw}' y no debe alterar el contrato activo en curso."
            )

        # Una fila cancelada no toca a la clienta si su contrato sigue vigente en Odoo (el sync
        # no lo cierra: lo decide una persona) ni si tiene otro contrato vigente (p. ej. volvió
        # a suscribirse): no se la marca como ex-miembro ni se le cambia el tope de prendas con
        # el plan de un contrato viejo.
        contrato_vivo = bool(existing) and 'subscription_state' in existing._fields \
            and existing.subscription_state in BO_GUARDED_SUBSCRIPTION_STATES
        if partner and not dry_run and not (
            is_cancelled and (
                contrato_vivo
                or self._bo_partner_has_other_live_contract(partner, exclude=existing)
            )
        ):
            p_vals = {
                'is_oulalab_member': not is_cancelled,
                'x_studio_bo_active': not is_cancelled,
            }
            if plan_map and plan_map.garment_limit:
                p_vals['x_studio_tope_de_prendas'] = plan_map.garment_limit
            partner.write(Partner._filter_existing_fields(p_vals))

        now_dt = fields.Datetime.now()
        vals = {
            'x_bo_sync_status': status_raw,
            'x_bo_subscription_id': bo_sub_id or False,
            'x_bo_order_code': bo_sub_id or False,
            'x_bo_channel': 'subscription',
            'x_bo_last_sync_at': now_dt,
            'x_bo_review_pending': review_pending,
            'bo_order_ref': bo_sub_id or False,
            'bo_channel': 'subscription',
            'bo_last_sync': now_dt,
        }
        if bo_sub_id and 'x_studio_bo_order_code' in self._fields:
            vals['x_studio_bo_order_code'] = bo_sub_id
        if plan_map and plan_map.subscription_plan_id and 'plan_id' in self._fields:
            vals['plan_id'] = plan_map.subscription_plan_id.id

        if existing:
            plan_changed_msg = ''
            estado_bo_anterior = (getattr(existing, 'x_bo_sync_status', '') or '').strip().lower()
            conflicto = self._bo_estado_en_conflicto(existing, status_raw)
            if not dry_run:
                existing.write(self._filter_existing_fields(vals))
                if product and existing.order_line:
                    sub_line = existing.order_line[0]
                    if sub_line.product_id != product:
                        old_plan_name = sub_line.product_id.display_name
                        line_update = {'product_id': product.id}
                        if plan_map and plan_map.monthly_price > 0:
                            line_update['price_unit'] = round(plan_map.monthly_price / 1.19, 2)
                        sub_line.write(line_update)
                        plan_changed_msg = f" | Cambio de plan: {old_plan_name} -> {product.display_name}"
                        existing.message_post(
                            body=Markup(
                                f"<b>Cambio de Plan desde BO:</b> {old_plan_name} → <b>{product.display_name}</b> "
                                f"(Tope prendas: {plan_map.garment_limit if plan_map else 'N/A'})"
                            )
                        )

                # El sync no cierra, no pausa ni reabre contratos (dic-2026): BO marca
                # canceladas suscripciones por errores propios o semanas después de que
                # cambiaron en Mercado Pago, y el contrato de Odoo lo decide una persona. Si lo
                # que informa BO no calza con el contrato, queda una nota (solo cuando BO cambia
                # lo que informa: el export trae cada día todas las suscripciones) y la alerta
                # «Contratos» del sync (scripts/alertas_sync.py) abre un ticket para revisarlo.
                if conflicto and estado_bo_anterior != status_raw:
                    existing.message_post(body=self._bo_nota_estado(
                        existing, status_raw, self._bo_estado_mp(bo_sub_id, email)))
                elif (
                    status_raw in ('active', 'trial')
                    and 'subscription_state' in existing._fields
                    and existing.subscription_state == '1_draft'
                ):
                    # Una alta que sigue en presupuesto sí se activa: no es reabrir un contrato.
                    existing.subscription_state = '3_progress'
                    existing.message_post(body=Markup(f"<b>Suscripción Activada desde BO ({status_raw}).</b>"))
            if conflicto:
                plan_changed_msg += (
                    f" | BO informa '{status_raw}' y el contrato sigue "
                    f"'{existing.subscription_state}' en Odoo: el sync no cambia su estado")

            inv_tag = 'Factura OK' if has_invoice else 'Sin factura previa'
            if plan_aviso:
                plan_changed_msg += f" | {plan_aviso}: se conserva la línea del contrato"
            return 'updated', existing, (
                f"Contrato {existing.name} consolidado [{inv_tag}] ({client_name} | Plan: {plan_code} | Estado: {status_raw}{plan_changed_msg})"
            )

        line_vals = {
            'product_id': product.id,
            'product_uom_qty': 1.0,
        }
        if plan_map and plan_map.monthly_price > 0:
            line_vals['price_unit'] = plan_map.monthly_price

        create_vals = {
            'partner_id': partner.id,
            'company_id': company_id,
            'is_subscription': True,
            'order_line': [(0, 0, line_vals)],
            **vals,
        }
        if start_dt and 'start_date' in self._fields:
            create_vals['start_date'] = start_dt.date()
        if next_dt and 'next_invoice_date' in self._fields:
            create_vals['next_invoice_date'] = next_dt.date()
        if not dry_run:
            existing = self.create(self._filter_existing_fields(create_vals))
            if existing.state in ('draft', 'sent') and not is_cancelled and not review_pending:
                existing.action_confirm()
            if is_cancelled and 'subscription_state' in existing._fields:
                existing.subscription_state = '6_churn'
            elif is_paused and 'subscription_state' in existing._fields:
                existing.subscription_state = '4_paused'
        return 'created', existing, f"Nuevo contrato creado ({existing.name if existing else 'OULAPLAN'} - {client_name})"

    @api.model
    def _bo_estado_mp(self, bo_sub_id, email):
        """Estado de la suscripción en Mercado Pago: 'active', 'paused', 'cancelled' o None."""
        try:
            return self.env['oulalab.mp.preapproval'].status_for(
                external_reference=bo_sub_id, email=email, bo_sub_id=bo_sub_id,
            )
        except KeyError:
            return None

    @api.model
    def _bo_estado_en_conflicto(self, contrato, status_raw):
        """True si lo que informa BO cambiaría el estado del contrato en Odoo: baja de un
        contrato vigente o pausado, pausa de uno vigente, o activa de uno pausado o cerrado.
        El sync ya no hace ese cambio: lo deja anotado y lo avisa la alerta «Contratos»."""
        if not contrato or 'subscription_state' not in contrato._fields:
            return False
        estado = contrato.subscription_state
        status = (status_raw or '').strip().lower()
        if status in ('cancelled', 'canceled', 'churned'):
            return estado in BO_GUARDED_SUBSCRIPTION_STATES
        if status == 'paused':
            return estado in ('3_progress', '5_renewed')
        if status in ('active', 'trial'):
            return estado in ('4_paused', '6_churn')
        return False

    @api.model
    def _bo_nota_estado(self, contrato, status_raw, mp_status):
        """Nota del contrato cuando BO informa un estado distinto al de Odoo."""
        status = (status_raw or '').strip().lower()
        texto_bo = {
            'cancelled': 'cancelada', 'canceled': 'cancelada', 'churned': 'cancelada',
            'paused': 'pausada', 'active': 'activa', 'trial': 'en prueba',
        }.get(status, status)
        texto_mp = {
            'active': 'autorizada', 'paused': 'pausada', 'cancelled': 'cancelada',
        }.get(mp_status, 'sin dato')
        texto_odoo = {
            '3_progress': 'vigente', '4_paused': 'pausado', '5_renewed': 'renovado',
            '6_churn': 'cerrado',
        }.get(contrato.subscription_state, contrato.subscription_state)
        if status in ('active', 'trial'):
            accion = ('El sync no reabre contratos: si la clienta sigue, reactívalo en Odoo; si '
                      'se fue, cancela su suscripción en Mercado Pago y en BO.')
        else:
            accion = ('El sync no cierra ni pausa contratos: si la baja es real, ciérralo (o '
                      'páusalo) en Odoo con la fecha de término de su último período pagado.')
        return Markup('<b>BO informa la suscripción %s</b> (Mercado Pago: %s) y el contrato '
                      'sigue %s en Odoo. %s') % (texto_bo, texto_mp, texto_odoo, accion)

    @api.model
    def _bo_partner_has_other_live_contract(self, partner, exclude=None):
        """True si la clienta tiene un contrato de suscripción vigente fuera de `exclude`."""
        if not partner or 'subscription_state' not in self._fields:
            return False
        domain = [
            ('partner_id', '=', partner.id),
            ('subscription_state', 'in', ('2_renewal', '3_progress', '4_paused')),
        ]
        if exclude:
            domain.append(('id', 'not in', exclude.ids))
        return bool(self.search_count(domain, limit=1))

    def _bo_payment_note_exists(self, pay_id, status_raw):
        """True si el contrato ya tiene la nota "Referencia de Pago BO" de ese pago y estado."""
        self.ensure_one()
        if not pay_id:
            return False
        notes = self.env['mail.message'].sudo().search([
            ('model', '=', self._name),
            ('res_id', '=', self.id),
            ('body', 'ilike', str(pay_id)),
        ])
        return any(bo_payment_note_matches(note.body, pay_id, status_raw) for note in notes)

    # -------------------------------------------------------------------------
    # 2. PAGOS BO (payments-*.csv -> Solo referencia informativa; conciliación real vía MP / Cartola)
    # -------------------------------------------------------------------------
    @api.model
    def upsert_from_bo_payment(self, row, dry_run=False):
        pay_id = _pick(row, ['ID'])
        status_raw = _pick(row, ['Estado']).lower()
        client_name = _pick(row, ['Cliente'])
        plan_code = _pick(row, ['Plan de arriendo', 'Plan'])
        amount_raw = _pick(row, ['Monto (CLP)', 'Monto'])
        method_raw = _pick(row, ['Método'])
        ref_raw = _pick(row, ['Referencia'])
        paid_at_str = _pick(row, ['Fecha de pago'])

        if not pay_id and not ref_raw:
            return 'skipped', self.browse(), 'Fila de pago sin ID ni Referencia.'

        try:
            amount_clp = float(amount_raw)
        except ValueError:
            amount_clp = 0.0

        # Filtrar registros no reales, ajustes manuales, cortesías o pruebas del BO
        method_ref_lower = f"{method_raw} {ref_raw}".lower()
        non_real_tokens = (
            'ajuste', 'adjustment', 'manual', 'cortesia', 'cortesía',
            'free', 'gratis', 'test', 'prueba', 'migracion', 'migración',
            'admin', 'efectivo',
        )
        if amount_clp <= 0 or any(tok in method_ref_lower for tok in non_real_tokens):
            return 'skipped', self.browse(), (
                f"Pago BO omitido por ser ajuste/no real ({pay_id} | {client_name} | "
                f"Método: {method_raw or 'N/A'} | Monto: {amount_clp:,.0f} CLP)."
            )

        # Pago de una reserva Book The Look (ref. 'btl:<hold>'): va a la orden BTL de la reserva,
        # nunca a un contrato del plan, aunque la clienta también sea suscriptora.
        if ref_raw.lower().startswith('btl:'):
            return self._bo_btl_payment(
                pay_id=pay_id, status_raw=status_raw, client_name=client_name,
                amount_clp=amount_clp, method_raw=method_raw, ref_raw=ref_raw,
                paid_at_str=paid_at_str, created_at_str=_pick(row, ['Fecha de alta']), dry_run=dry_run,
            )

        sub_uuid = ''
        mp_op_id = ''
        m_checkout = re.match(r'^checkout:([0-9a-fA-F-]{36}):', ref_raw)
        if m_checkout:
            sub_uuid = m_checkout.group(1)
        m_mp = re.match(r'^mp-recurring:[^:]+:(\d+)$', ref_raw)
        if m_mp:
            mp_op_id = m_mp.group(1)

        Partner = self.env['res.partner']
        partner = Partner._find_bo_partner(name=client_name) if client_name else Partner.browse()
        sub = self._find_oulaplan_contract(
            bo_sub_id=sub_uuid,
            partner=partner,
            mp_op_id=mp_op_id,
            mp_ext_ref=ref_raw,
        )

        # Si el contrato resuelto no cubre el periodo del pago pero el cliente tiene otro
        # contrato cuyo periodo (inicio–fin) sí contiene la fecha del pago, reasignar a ese.
        # Corrige pagos que, por match por cliente, caían en el contrato equivocado cuando
        # el cliente tiene varios periodos/contratos (p.ej. pago de junio -> contrato de junio).
        _pay_dt_sel, _ = parse_bo_iso_datetime(paid_at_str)
        if partner and _pay_dt_sel:
            sub = self._bo_contract_for_period(partner, _pay_dt_sel, current=sub) or sub

        if not sub:
            # Cliente nuevo sin contrato OULAPLAN: si el pago está validado y es de un
            # plan real de suscripción (no BTL, no test), crear su contrato en vez de
            # saltar todo. Cierra el "chicken-and-egg" en que la suscripción se omite por
            # falta de evidencia en Odoo mientras el pago se omite por falta de contrato.
            ok, new_sub = self._contract_from_validated_payment(
                status_raw=status_raw,
                client_name=client_name,
                partner=partner,
                plan_code=plan_code,
                amount_clp=amount_clp,
                sub_uuid=sub_uuid,
                mp_op_id=mp_op_id,
                paid_at_str=paid_at_str,
                dry_run=dry_run,
            )
            if not ok:
                # Pago pendiente/fallido/abandonado de un intento de suscripción real:
                # en vez de solo omitir, registrar la gestión comercial (lead en etapa
                # 'Suscripción sin Pago' + actividad de seguimiento + borrador de correo).
                fu_ok, _lead = self.env['crm.lead']._register_bo_unpaid_subscription(
                    partner=partner,
                    client_name=client_name,
                    email=(partner.email if partner else ''),
                    phone=(partner.phone if partner else ''),
                    plan_code=plan_code,
                    amount_clp=amount_clp,
                    ref_raw=ref_raw,
                    pay_id=pay_id,
                    status_raw=status_raw,
                    sub_uuid=sub_uuid,
                    mp_op_id=mp_op_id,
                    dry_run=dry_run,
                )
                if fu_ok:
                    if dry_run:
                        return 'created', self.browse(), (
                            f"Pago pendiente de cliente sin contrato ({status_raw}): se registrará "
                            f"lead 'Suscripción sin Pago' + seguimiento para {client_name}."
                        )
                    return 'updated', self.browse(), (
                        f"Pago pendiente registrado como lead 'Suscripción sin Pago' con "
                        f"seguimiento y borrador de correo ({client_name} / ref: {ref_raw})."
                    )
                return 'skipped', self.browse(), (
                    f"No se encontró contrato OULAPLAN para pago {pay_id} ({client_name} / ref: {ref_raw})."
                )
            if dry_run:
                return 'created', self.browse(), (
                    f"Cliente nuevo con pago validado ({status_raw}, {amount_clp:,.0f} CLP): "
                    f"se creará contrato OULAPLAN para {client_name} (plan '{plan_code or 'N/A'}')."
                )
            sub = new_sub

        paid_dt, _ = parse_bo_iso_datetime(paid_at_str)
        alta_dt, _ = parse_bo_iso_datetime(_pick(row, ['Fecha de alta']))
        event_dt = paid_dt or alta_dt
        # "Último pago" solo avanza: el export trae los pagos del más nuevo al más antiguo
        # y el lote se aplica en ese orden, así que si cada fila pisara estos campos el
        # contrato terminaba mostrando el pago MÁS ANTIGUO (ver bo_payment_is_latest).
        is_latest = bo_payment_is_latest(
            sub.x_bo_last_payment_id, sub.x_bo_last_payment_date, sub.x_bo_last_payment_status,
            pay_id, event_dt, status_raw,
        )
        now_dt = fields.Datetime.now()
        vals = {
            'x_bo_last_sync_at': now_dt,
            'bo_last_sync': now_dt,
        }
        if is_latest:
            vals.update({
                'x_bo_last_payment_id': pay_id or False,
                'x_bo_last_payment_status': status_raw or False,
                'x_bo_last_payment_amount': amount_clp,
                'x_bo_last_payment_method': method_raw or False,
            })
            if event_dt:
                vals['x_bo_last_payment_date'] = event_dt
        if sub_uuid:
            # La suscripción BO del contrato es la del pago más reciente: un pago antiguo
            # no vuelve a apuntar el contrato a una suscripción anterior.
            if is_latest:
                vals['x_bo_subscription_id'] = sub_uuid
            # Si el contrato queda identificado como suscripción por un pago pero aún
            # no tiene canal, estampar 'subscription' para que filtros/reportes por
            # x_bo_channel lo incluyan. Solo si está vacío: no pisar 'btl' ni un valor ya puesto.
            if not sub.x_bo_channel:
                vals['x_bo_channel'] = 'subscription'
            if not sub.bo_channel:
                vals['bo_channel'] = 'subscription'
            if not sub.x_bo_order_code:
                vals['x_bo_order_code'] = sub_uuid
                vals['bo_order_ref'] = sub_uuid
            if 'x_studio_bo_order_code' in self._fields and not sub.x_studio_bo_order_code:
                vals['x_studio_bo_order_code'] = sub_uuid
        # No sobrescribir referencias/operaciones ya conciliadas desde Mercado Pago o Cartola Bancaria
        if ref_raw and not sub.x_bo_mp_external_ref:
            vals['x_bo_mp_external_ref'] = ref_raw
            if 'x_studio_referencia_externa_mercado_pago' in self._fields and not sub.x_studio_referencia_externa_mercado_pago:
                vals['x_studio_referencia_externa_mercado_pago'] = ref_raw
        if mp_op_id and not sub.x_bo_mp_operation_id:
            vals['x_bo_mp_operation_id'] = mp_op_id
            if 'x_studio_numero_operacion_mercado_pago' in self._fields and not sub.x_studio_numero_operacion_mercado_pago:
                vals['x_studio_numero_operacion_mercado_pago'] = mp_op_id

        if not dry_run:
            if vals:
                sub.write(self._filter_existing_fields(vals))
            # Estampar la referencia del pago en la factura del MISMO periodo (match por glosa),
            # para dejar en cada factura la ref MP del pago que la cubrió (trazabilidad por factura).
            # Prioridad: un pago 'paid' con ref MP real siempre estampa (pisa lo que haya); un
            # pago no preferido (abandoned/failed/pending, o btl/efectivo) solo rellena si la
            # factura está vacía. Así el pago real gana sobre intentos fallidos o ajustes.
            if ref_raw and paid_dt:
                inv = sub._bo_invoice_for_payment_period(paid_dt)
                if inv and 'x_bo_mp_external_ref' in inv._fields:
                    preferido = (
                        status_raw == 'paid'
                        and not ref_raw.startswith(('btl:', 'efectivo'))
                    )
                    if preferido or not inv.x_bo_mp_external_ref:
                        inv.x_bo_mp_external_ref = ref_raw
            # Una nota por pago y estado: el export trae todos los pagos cada día, y sin
            # este control cada aplicación repetía la nota de cada pago en el contrato.
            if not sub._bo_payment_note_exists(pay_id, status_raw):
                sub.message_post(
                    body=Markup(
                        f"<b>Referencia de Pago BO ({pay_id}) — Solo informativo (conciliación contable vía MP/Cartola)</b><br/>"
                        f"Estado BO: <b>{status_raw}</b> | Monto Ref: <b>{amount_clp:,.0f} CLP</b> | "
                        f"Método: {method_raw} | Ref: <code>{ref_raw}</code> | Fecha: {paid_at_str or 'Pendiente'}"
                    )
                )
        return 'updated', sub, f"Referencia pago BO ({status_raw} - {amount_clp:,.0f} CLP) registrada en {sub.name} (sin alterar precios ni conciliación MP)"

    @api.model
    def _bo_btl_payment(self, pay_id, status_raw, client_name, amount_clp, method_raw, ref_raw,
                        paid_at_str, created_at_str='', dry_run=False):
        """Pago BO de una reserva Book The Look (ref. 'btl:<hold>') -> la orden BTL de la reserva.

        La reserva de BO es el arriendo BTL, con su fecha de inicio y término, y su pago se
        identifica por referencia: el hold de la referencia, o el ID del pago que BO guarda en
        la reserva (Mercado Pago lo trae como referencia externa del cobro). No se busca un
        contrato del plan: una suscriptora puede arrendar un BTL aparte, y antes ese pago
        quedaba como "último pago" de su contrato. Solo informativo: el pago real llega por la
        cartola de Mercado Pago. Si su reserva no tiene orden en Odoo, no se hace nada: hasta el
        30-11-2026 solo cuentan las órdenes BTL de Odoo, y desde el 01-12-2026 el pago se
        registra cuando su reserva llega a Odoo (el lote de reservas la crea).
        """
        hold = ref_raw.split(':', 1)[1].strip()
        dominios = []
        if hold:
            dominios.append([('x_bo_btl_hold_id', '=', hold)])
        if pay_id:
            dominios.append([('name', '=like', 'BTL-RO-%'), ('x_bo_last_payment_id', '=', pay_id)])
        order = self.browse()
        for dominio in dominios:
            order = (self.search(dominio + [('state', '!=', 'cancel')], order='id desc', limit=1)
                     or self.search(dominio, order='id desc', limit=1))
            if order:
                break
        label = (
            f"Pago BO {(pay_id or hold)[:8]} de Book The Look ({client_name or 'sin nombre'}, "
            f"{status_raw or 'sin estado'}, {amount_clp:,.0f} CLP)"
        )
        if not order:
            if btl_es_historia(paid_at_str or created_at_str):
                return 'skipped', self.browse(), (
                    f"{BTL_NO_ACTION}: {label}, anterior al 01-12-2026 y sin orden BTL en Odoo (hasta esa "
                    "fecha solo cuentan las órdenes BTL de Odoo)."
                )
            return 'skipped', self.browse(), (
                f"{BTL_NO_ACTION}: {label}: su reserva aún no tiene orden BTL en Odoo; el pago se registra "
                "cuando la reserva llegue a Odoo."
            )
        if order._bo_payment_note_exists(pay_id, status_raw):
            return 'skipped', order, f"{BTL_NO_ACTION}: {label} ya registrado en {order.name}."
        if not dry_run:
            if pay_id and pay_id == (order.x_bo_last_payment_id or ''):
                paid_dt, _hour = parse_bo_iso_datetime(paid_at_str)
                vals = {
                    'x_bo_last_payment_status': status_raw or False,
                    'x_bo_last_payment_amount': amount_clp,
                    'x_bo_last_payment_method': method_raw or False,
                }
                if paid_dt:
                    vals['x_bo_last_payment_date'] = paid_dt
                order.write(self._filter_existing_fields(vals))
            order.message_post(body=Markup(
                "<b>{} ({}) — pago de la reserva Book The Look, solo informativo (conciliación "
                "contable vía MP/Cartola)</b><br/>Estado BO: <b>{}</b> | Monto Ref: <b>{} CLP</b> | "
                "Método: {} | Ref: <code>{}</code> | Fecha: {}"
            ).format(
                PAYMENT_NOTE_TITLE, pay_id, status_raw, f"{amount_clp:,.0f}", method_raw or 'N/A',
                ref_raw, paid_at_str or 'Pendiente',
            ))
        return 'updated', order, f"{label} registrado en {order.name} (reserva Book The Look, solo informativo)."

    @api.model
    def _bo_contract_for_period(self, partner, pay_dt, current=None):
        """Contrato OULAPLAN del cliente cuyo periodo (start_date–end_date) contiene la
        fecha del pago. Si el contrato actual ya la contiene, lo deja (no reasigna). Solo
        corrige cuando el actual NO cubre el periodo y existe otro del cliente que sí.
        Devuelve `current` si no hay mejor candidato (no empeora matches correctos)."""
        if not partner or not pay_dt:
            return current
        pay_d = pay_dt.date()

        def contains(order):
            s, e = order.start_date, order.end_date
            return bool(s and e and s <= pay_d <= e)

        if current and contains(current):
            return current
        cands = self.search([
            ('partner_id', '=', partner.id),
            ('name', '=like', 'OULAPLAN%'),
        ])
        inperiod = cands.filtered(contains)
        if inperiod:
            # si varios periodos contienen la fecha, el que empezó más tarde (más específico)
            return inperiod.sorted('start_date')[-1:]
        return current

    # Periodo de servicio declarado en la glosa de la línea de factura, p.ej.
    # "1 mes 27-09-2026 hasta 26-10-2026". Es el periodo REAL que cubre el pago,
    # aunque la factura se haya emitido el mes siguiente.
    _BO_GLOSA_PERIOD_RE = re.compile(r'(\d{2}-\d{2}-\d{4})\s+hasta\s+(\d{2}-\d{2}-\d{4})')

    def _bo_invoice_for_payment_period(self, pay_dt):
        """Factura (out_invoice) de este contrato cuyo PERIODO corresponde al pago.

        Prioridad de match:
        1. Periodo declarado en la glosa de la línea ("DD-MM-YYYY hasta DD-MM-YYYY"):
           la factura cuyo periodo CONTIENE la fecha del pago. Es el criterio correcto
           porque la factura puede emitirse el mes siguiente pero su glosa indica el
           periodo que cubre.
        2. Fallback: mes calendario de la fecha de factura == mes del pago.
        3. Fallback: la factura por fecha más cercana dentro de 25 días.
        Devuelve recordset vacío si no hay candidata razonable."""
        self.ensure_one()
        Move = self.env['account.move']
        if not pay_dt or 'invoice_ids' not in self._fields:
            return Move.browse()
        pay_d = pay_dt.date()
        invs = self.invoice_ids.filtered(lambda m: m.move_type == 'out_invoice')
        if not invs:
            return Move.browse()

        # 1. Por periodo de la glosa (contención de la fecha de pago).
        for inv in invs:
            for line in inv.invoice_line_ids:
                mt = self._BO_GLOSA_PERIOD_RE.search(line.name or '')
                if not mt:
                    continue
                try:
                    d1 = datetime.strptime(mt.group(1), '%d-%m-%Y').date()
                    d2 = datetime.strptime(mt.group(2), '%d-%m-%Y').date()
                except ValueError:
                    continue
                if d1 <= pay_d <= d2:
                    return inv
                break  # una línea de plan por factura basta

        # 2. Por mes de la fecha de factura.
        dated = invs.filtered(lambda m: m.invoice_date)
        same = dated.filtered(
            lambda m: m.invoice_date.year == pay_d.year and m.invoice_date.month == pay_d.month
        )
        if same:
            return same.sorted('invoice_date')[-1:]

        # 3. Más cercana por fecha de factura dentro de 25 días.
        if dated:
            nearest = min(dated, key=lambda m: abs((m.invoice_date - pay_d).days))
            if abs((nearest.invoice_date - pay_d).days) <= 25:
                return nearest
        return Move.browse()

    @api.model
    def _contract_from_validated_payment(self, status_raw, client_name, partner,
                                         plan_code, amount_clp, sub_uuid, mp_op_id,
                                         paid_at_str, dry_run=False):
        """Crea (o proyecta) un contrato OULAPLAN para un cliente nuevo a partir de un
        pago BO validado, cuando aún no existe contrato.

        Devuelve una tupla (ok, record):
          - (False, browse()) si NO corresponde crear (pago no validado, monto <= 0,
            pago puntual/BTL, plan desconocido o señales de cuenta de prueba): el
            llamador mantiene el 'skipped' original.
          - (True, browse()) en dry_run cuando sí correspondería crear (proyección
            para la Revisión Previa del lote).
          - (True, contrato) en ejecución real, con el contrato ya creado/encontrado.

        El alta real se delega a upsert_from_bo_subscription con
        external_payment_evidence=True, reutilizando todo el mapeo de plan/producto/
        estado; el pago validado actúa como la evidencia que respalda el alta.
        """
        VALIDATED = ('paid', 'approved', 'authorized', 'accredited')
        if status_raw not in VALIDATED:
            return False, self.browse()
        if amount_clp <= 0:
            return False, self.browse()
        # Debe ser un pago de suscripción recurrente o checkout de plan; los puntuales
        # Book The Look (ref btl:*) no traen sub_uuid ni mp_op_id y no generan contrato.
        if not (sub_uuid or mp_op_id):
            return False, self.browse()
        if not plan_code:
            return False, self.browse()
        # El plan debe existir en el mapeo (excluye 'acidlabs-check-payments',
        # glosas de conjuntos BTL y cualquier texto que no sea un plan real).
        plan_map, _motivo = self.env['oulalab.bo.plan.map']._find_bo_plan(name=plan_code)
        if not plan_map:
            return False, self.browse()
        # Descartar cuentas con pinta de prueba/interna (Cano, Acidlabs, demos, etc.).
        email = (partner.email if partner else '') or ''
        if self._has_suspicious_test_signals(
            client_name=client_name, email=email,
            plan_code=plan_code, bo_sub_id=sub_uuid or '',
        ):
            return False, self.browse()

        if dry_run:
            return True, self.browse()

        syn_row = {
            'Cliente': client_name,
            'Email': email,
            'Plan de arriendo': plan_code,
            'Estado': 'active',
            'ID': sub_uuid or '',
            'Inicio': paid_at_str or '',
            'Expiración': '',
        }
        action, rec, _msg = self.upsert_from_bo_subscription(
            syn_row, dry_run=False, external_payment_evidence=True,
        )
        if action in ('created', 'updated') and rec:
            return True, rec
        return False, self.browse()

    # -------------------------------------------------------------------------
    # 3. CONCILIACIÓN VENTAS Y SUSCRIPTORES MERCADO PAGO (.xlsx / .csv)
    # -------------------------------------------------------------------------
    @api.model
    def upsert_from_mercadopago_sale(self, row, dry_run=False):
        # Detectar si viene del export de Preapprovals / Suscriptores MP (en inglés)
        is_mp_preapproval = bool(
            _pick(row, ['id']) and (
                _pick(row, ['billing_status', 'preapproval_plan_id', 'next_payment_date', 'charged_quantity'])
                or not _pick(row, ['Número de operación'])
            )
        )

        if is_mp_preapproval:
            op_num = _pick(row, ['id'])
            ext_ref = _pick(row, ['external_reference'])
            buy_date_str = _pick(row, ['last_charge_date', 'date_created'])
            raw_status = _pick(row, ['status']).lower()
            billing_status = _pick(row, ['billing_status']).lower()
            item_desc = _pick(row, ['reason'])
            gross_raw = _pick(row, ['last_charge_amount', 'transaction_amount'])
            fee_raw = '0'
            refund_raw = '0'
            net_raw = gross_raw
            tool_raw = 'Suscripción MP (Preapproval)'
            pay_method = 'preapproval'
            pay_method_desc = f"billing_status={billing_status or 'N/A'}"
            next_pay_str = _pick(row, ['next_payment_date'])

            # Omitir registros de prueba internos (Prueba Oulalab, acidlabs, etc.)
            reason_lower = item_desc.lower()
            if any(tok in reason_lower for tok in ('prueba', 'acidlabs', 'acid')):
                return 'skipped', self.browse(), f"Suscripción de prueba omitida ({op_num} | {item_desc})."

            status_map = {
                'authorized': 'Aprobado',
                'cancelled': 'Cobro anulado',
                'paused': 'Pausado',
            }
            mp_status = status_map.get(raw_status, raw_status.title() or 'Pendiente')
            status_desc = f"status={raw_status} | billing={billing_status} | próx. cobro={next_pay_str or 'N/A'}"
        else:
            op_num = _pick(row, ['Número de operación'])
            buy_date_str = _pick(row, ['Fecha de la compra'])
            mp_status = _pick(row, ['Estado'])
            status_desc = _pick(row, ['Descripción del estado'])
            gross_raw = _pick(row, ['Cobro'])
            fee_raw = _pick(row, ['Cargos e impuestos'])
            refund_raw = _pick(row, ['Anulaciones y reembolsos'])
            net_raw = _pick(row, ['Total a recibir'])
            tool_raw = _pick(row, ['Herramienta de cobro'])
            pay_method = _pick(row, ['Medio de pago'])
            pay_method_desc = _pick(row, ['Descripción del medio de pago'])
            item_desc = _pick(row, ['Descripción del ítem'])
            ext_ref = _pick(row, ['Referencia externa'])

        if not op_num and not ext_ref:
            return 'skipped', self.browse(), 'Fila de Mercado Pago sin Número de operación ni Referencia externa.'

        def _f(v):
            try:
                return float(v)
            except (ValueError, TypeError):
                return 0.0

        gross_amt = _f(gross_raw)
        fee_amt = _f(fee_raw)
        refund_amt = _f(refund_raw)
        net_amt = _f(net_raw)

        target_order = self._find_oulaplan_contract(
            bo_sub_id=ext_ref,
            mp_op_id=op_num,
            mp_ext_ref=ext_ref,
        )
        if not target_order and ext_ref:
            target_order = self.search(
                ['|', ('name', '=ilike', ext_ref), ('client_order_ref', 'ilike', ext_ref)],
                order='id desc',
                limit=1,
            )
            if not target_order and '-' in ext_ref:
                base_ref = re.sub(r'-\d+$', '', ext_ref)
                target_order = self.search([('name', '=ilike', base_ref)], order='id desc', limit=1)

        if not target_order:
            return 'skipped', self.browse(), (
                f"Op MP {op_num} ({mp_status} | {item_desc} | Ref={ext_ref or 'N/A'}) sin contrato/orden enlazada."
            )

        now_dt = fields.Datetime.now()
        vals = {
            'x_bo_last_sync_at': now_dt,
            'bo_last_sync': now_dt,
            'x_bo_last_payment_status': mp_status or False,
            'x_bo_last_payment_method': pay_method or 'mercadopago',
        }
        if op_num:
            vals['x_bo_mp_operation_id'] = str(op_num).strip()
            if 'x_studio_numero_operacion_mercado_pago' in self._fields:
                vals['x_studio_numero_operacion_mercado_pago'] = str(op_num).strip()
        if ext_ref:
            vals['x_bo_mp_external_ref'] = ext_ref
            if 'x_studio_referencia_externa_mercado_pago' in self._fields and not target_order.x_studio_referencia_externa_mercado_pago:
                vals['x_studio_referencia_externa_mercado_pago'] = ext_ref

        status_lower = mp_status.lower()
        is_approved = status_lower == 'aprobado'
        is_refunded = status_lower in ('reembolsado', 'pausado')
        is_rejected = status_lower in ('rechazado', 'cobro anulado')

        badge_color = '#198754' if is_approved else ('#fd7e14' if is_refunded else '#dc3545')
        body_html = (
            f"<div style='border-left: 4px solid {badge_color}; padding-left: 10px;'>"
            f"<b>Conciliación Mercado Pago — Op. #{op_num}</b><br/>"
            f"Estado MP: <b style='color:{badge_color};'>{mp_status}</b> ({status_desc})<br/>"
            f"Fecha: {buy_date_str or 'N/A'} | Herramienta: {tool_raw} | Medio: {pay_method} ({pay_method_desc})<br/>"
            f"Cobro Bruto: <b>${gross_amt:,.0f} CLP</b> | Comisión MP: <b>${fee_amt:,.0f} CLP</b> | "
            f"Reembolsos: <b>${refund_amt:,.0f} CLP</b> | Neto a recibir: <b>${net_amt:,.0f} CLP</b><br/>"
            f"Ítem: {item_desc} | Ref. Externa: <code>{ext_ref or 'N/A'}</code>"
            f"</div>"
        )

        if not dry_run:
            if vals:
                target_order.write(self._filter_existing_fields(vals))
            if is_rejected and 'payment_exception' in target_order._fields:
                target_order.payment_exception = True
            elif is_approved and 'payment_exception' in target_order._fields:
                target_order.payment_exception = False
            target_order.message_post(body=Markup(body_html))

        return 'updated', target_order, (
            f"Op MP {op_num} [{mp_status}] -> {target_order.name} "
            f"(Bruto: ${gross_amt:,.0f} | Comisión: ${fee_amt:,.0f} | Neto: ${net_amt:,.0f})"
        )

    # -------------------------------------------------------------------------
    # 4. ÓRDENES DE ALQUILER (rentals-*.csv: única fuente de arriendos de suscripción)
    # -------------------------------------------------------------------------
    @api.model
    def upsert_from_bo_rental(self, row, dry_run=False):
        """Sincroniza una fila de ``rentals-*.csv`` con las órdenes de alquiler de suscripción.

        Reglas (dic-2026):
          * Odoo es la fuente de verdad de suscripciones y arriendos. Antes de octubre de 2026 las
            órdenes se creaban o cambiaban en Odoo y no en BO, y hay arriendos que solo están en
            Odoo (p. ej. influencers). La sincronización nunca cambia fechas, prendas ni estado de
            una orden real, ni la cancela: solo la vincula al arriendo BO e informa diferencias.
          * Solo este archivo crea órdenes de arriendo de suscripción, y solo para arriendos
            vigentes ('active') desde la fecha de la política de BO (parámetro del sistema
            ``oulalab_bo_sync.bo_policy_start_date``), cuando Odoo no tiene ninguna orden que les
            corresponda. El archivo de pedidos (orders) es una consulta: por "Arriendo vinculado"
            se obtienen el código de pedido y las prendas.
          * Calce: 1) por ID de arriendo; 2) con órdenes del mismo cliente: mismas prendas (SKU)
            dentro del ciclo; sin prendas en común, complemento antes de que corresponda el swap si
            la suma cabe en el plan (reglas del plan solo desde la fecha de la política); sin datos
            de prendas, fechas casi iguales; 3) antes de crear, una orden de Odoo del cliente sin
            arriendo BO en el mismo período. Ver ``bo_rental_matching``.
          * Varios arriendos del mismo ciclo quedan vinculados a la misma orden (``x_bo_rental_links``).
          * Órdenes de relleno creadas por la sincronización (sin prendas reales): se completan con
            las prendas de BO, quedan en presupuesto o se cancelan (gap) según el arriendo.
          * Los arriendos BTL no vienen en este archivo.
        """
        bo_rental_id = _pick(row, ['ID'])
        email = _pick(row, ['Email']).lower()
        qty_raw = _pick(row, ['Prendas']) or '1'
        start_str = _pick(row, ['Fecha del arriendo'])
        return_str = _pick(row, ['Devolución estimada'])
        status_raw = _pick(row, ['Estado']).lower() or 'active'

        if not bo_rental_id and not email:
            return 'skipped', self.browse(), 'Fila de alquiler sin ID ni Email.'
        if 'btl' in (bo_rental_id or '').lower():
            return 'skipped', self.browse(), (
                f"Arriendo {bo_rental_id} es BTL: las órdenes BTL se sincronizan desde su propio archivo."
            )

        start_dt, _ = parse_bo_iso_datetime(start_str)
        return_dt, _ = parse_bo_iso_datetime(return_str)
        stock_cfg = self.env['oulalab.bo.stock.config'].get_active_config()
        if start_dt and not return_dt:
            return_dt = start_dt + timedelta(days=(stock_cfg.sub_default_duration_days or 15))
        try:
            qty = float(qty_raw)
        except ValueError:
            qty = 1.0
        now = fields.Datetime.now()
        legacy = self._bo_is_legacy_rental(start_dt)
        current = brm.is_current(return_dt, now)

        Partner = self.env['res.partner']
        partner = Partner._find_bo_partner(email=email) if email else Partner.browse()

        Snapshot = self.env['oulalab.bo.order.snapshot']
        snaps = Snapshot.get_for_rental(bo_rental_id)
        match_items = snaps._bo_items()                      # para calzar (incluye vínculos en conflicto)
        line_items = snaps._bo_items(confident_only=True)    # para crear o completar prendas
        skus = [item['sku'] for item in match_items]
        order_codes = snaps.mapped('order_code')

        active_sub = self._find_oulaplan_contract(partner=partner) if partner else self.browse()
        cfg = self._bo_matching_cfg(active_sub, legacy)
        link_info = {
            'status': status_raw,
            'prendas': int(qty),
            'start': fields.Datetime.to_string(start_dt) if start_dt else '',
            'return': fields.Datetime.to_string(return_dt) if return_dt else '',
            'orders': order_codes,
        }

        # 1. Orden que ya tiene este arriendo (las canceladas cuentan: si Odoo la canceló, manda Odoo).
        linked_all = self._bo_orders_linked_to_rental(bo_rental_id)
        linked = linked_all.filtered(lambda o: o.state != 'cancel')
        order = linked[:1]
        how = 'ID de arriendo' if order else ''
        stale_order = self.browse()

        # Autocorrección: orden de relleno -> buscar la orden real del arriendo (también una orden
        # de Odoo del mismo período sin arriendo BO, salvo antes de la política).
        if order and partner and not self._bo_garment_lines(order):
            real, why = self._bo_find_order_for_rental(
                partner, start_dt, skus, qty, cfg, exclude_ids=linked_all.ids,
            )
            if not real and not legacy:
                real = self._bo_find_odoo_only_order(partner, start_dt, return_dt, exclude_ids=linked_all.ids)
                why = brm.MATCH_REASONS[3] if real else ''
            if real:
                stale_order, order, how = order, real, why

        # 2. Calce por cliente, ciclo y prendas.
        if not order and partner:
            order, how = self._bo_find_order_for_rental(
                partner, start_dt, skus, qty, cfg, exclude_ids=linked_all.ids,
            )

        # 3. Sin calce: ¿corresponde crear? Antes, una orden de Odoo del mismo período sin arriendo BO.
        decision = ''
        if not order:
            decision = brm.decide_without_order(
                status_raw, legacy, bool(line_items), current, traced=bool(linked_all),
            )
            if decision in ('create', 'create_quotation'):
                if not partner and not email:
                    decision = 'skip_no_partner'
                elif partner:
                    odoo_only = self._bo_find_odoo_only_order(partner, start_dt, return_dt)
                    if odoo_only:
                        order, how, decision = odoo_only, brm.MATCH_REASONS[3], ''
            if decision and not decision.startswith('create'):
                return self._bo_rental_skip_result(decision, bo_rental_id, status_raw, linked_all)

        if dry_run:
            if order:
                kind = 'orden de relleno' if not self._bo_garment_lines(order) else 'orden real: no se modifica'
                return 'updated', order, f"Arriendo {bo_rental_id} -> {order.name} (calce por {how}; {kind})."
            plan_txt = self._bo_cycle_slot_text(self._bo_cycle_slot_for(
                self._bo_contract_for_period(partner, start_dt, current=active_sub) if start_dt else active_sub,
                partner, start_dt,
            ))
            if decision == 'create':
                return 'created', self.browse(), (
                    f"Se creará orden para el arriendo {bo_rental_id} con {len(line_items)} prenda(s) del pedido BO"
                    f"{plan_txt}."
                )
            return 'created', self.browse(), (
                f"Se creará orden en presupuesto para el arriendo {bo_rental_id} (BO no trae prendas vinculadas)"
                f"{plan_txt}."
            )

        # --- Orden calzada ---
        if order:
            prev_entry = order._bo_links().get(bo_rental_id)
            prev_status = (prev_entry or {}).get('status')
            order._bo_link_rental(bo_rental_id, link_info)
            delivered = self._bo_order_delivered(order)
            placeholder_only = not self._bo_garment_lines(order)
            vals = {
                'x_bo_sync_status': status_raw,
                'x_bo_channel': order.x_bo_channel or 'subscription',
                'bo_channel': order.bo_channel or 'subscription',
                'x_bo_last_sync_at': now,
                'bo_last_sync': now,
            }
            if order_codes and not order.x_bo_order_code:
                vals['x_bo_order_code'] = order_codes[0]
                vals['bo_order_ref'] = order_codes[0]
            if placeholder_only and not delivered and not legacy:
                # Orden de relleno (creada por la sincronización): sus datos vienen de BO.
                if active_sub and 'x_studio_suscripcion_id' in self._fields and not order.x_studio_suscripcion_id:
                    vals['x_studio_suscripcion_id'] = active_sub.id
                if start_dt and order.x_bo_rental_id == bo_rental_id:
                    # Fechas y ciclo según la malla del contrato (si no hay malla, las de BO).
                    slot = self._bo_cycle_slot_for(
                        self._bo_contract_for_period(partner, start_dt, current=active_sub),
                        partner, start_dt, exclude_ids=[order.id],
                    )
                    if slot:
                        vals.update(self._bo_cycle_vals(slot))
                    else:
                        vals['rental_start_date'] = start_dt
                        if return_dt:
                            vals['rental_return_date'] = return_dt
                    if 'x_studio_bo_rental_order_date' in self._fields:
                        vals['x_studio_bo_rental_order_date'] = local_day(start_dt)
            order.write(self._filter_existing_fields(vals))

            if placeholder_only:
                _action, notes = order._bo_apply_placeholder_action(
                    bo_rental_id, status_raw, legacy, line_items, current, delivered, qty,
                )
            else:
                notes = order._bo_report_real_order(
                    bo_rental_id, status_raw, legacy, how, prev_entry is None, prev_status, delivered,
                    skus, start_dt,
                )

            if stale_order:
                stale_order._bo_unlink_rental(bo_rental_id)
                if stale_order.state != 'cancel' and not self._bo_garment_lines(stale_order) \
                        and not self._bo_order_delivered(stale_order):
                    self._bo_cancel_order(
                        stale_order,
                        f"Duplicado: el arriendo BO {bo_rental_id} corresponde a {order.name} ({how}).",
                    )
                    notes.append(f"duplicado {stale_order.name} cancelado")

            msg = f"Arriendo {bo_rental_id} -> {order.name} (calce por {how}"
            msg += f"; {'; '.join(notes)})" if notes else ")"
            return 'updated', order, msg

        # --- Arriendo vigente nuevo, sin orden en Odoo: se crea ---
        if not partner:
            partner = Partner.create({
                'name': email,
                'email': email,
                'company_type': 'person',
            })
        # Ciclo, orden anterior y fechas según la malla del contrato (día de cobro): la primera
        # orden del ciclo es la Orden Inicial; la siguiente, el Swap de esa Inicial. Sin contrato
        # con fecha de inicio se usa la regla anterior (fechas de BO; Swap si hay orden previa).
        contract = self._bo_contract_for_period(partner, start_dt, current=active_sub) if start_dt else active_sub
        slot = self._bo_cycle_slot_for(contract, partner, start_dt)
        if slot:
            ciclo, prev_ro = slot['ciclo'], slot['prev']
        else:
            prev_ro = self._bo_prev_rental_order(partner, start_dt)
            ciclo = 'Swap' if prev_ro else 'Orden Inicial'
        line_cmds, notes = self._bo_garment_line_commands(line_items)
        if slot and slot['extra']:
            notes.append(f"ya hay {ciclo} en este ciclo: revisar si es una entrega extra")
        if not line_cmds:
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
            line_cmds = [(0, 0, line_vals)]

        create_vals = {
            'partner_id': partner.id,
            'is_rental_order': True,
            'is_subscription': False,
            'plan_id': False,
            'order_line': line_cmds,
            'x_bo_sync_status': status_raw,
            'x_bo_rental_id': bo_rental_id,
            'x_studio_bo_rental_id': bo_rental_id,
            'bo_rental_id': bo_rental_id,
            'bo_rental_state': status_raw,
            'x_bo_rental_links': brm.dump_links({bo_rental_id: link_info}) if bo_rental_id else False,
            'x_bo_order_codes': brm.merge_codes('', order_codes) or False,
            'x_bo_channel': 'subscription',
            'bo_channel': 'subscription',
            'x_bo_last_sync_at': now,
            'bo_last_sync': now,
            'x_studio_ciclo': ciclo,
        }
        if order_codes:
            create_vals['x_bo_order_code'] = order_codes[0]
            create_vals['bo_order_ref'] = order_codes[0]
        if start_dt:
            create_vals['rental_start_date'] = start_dt
            create_vals['x_studio_bo_rental_order_date'] = local_day(start_dt)
        if return_dt:
            create_vals['rental_return_date'] = return_dt
        if contract:
            create_vals['x_studio_suscripcion_id'] = contract.id
        if prev_ro:
            create_vals['x_studio_orden_anterior'] = prev_ro.id
        if slot:
            create_vals.update(self._bo_cycle_vals(slot))
        tmpl = self.env['oulalab.bo.cycle.sync']._resolve_order_template(
            subscription=active_sub, partner=partner, is_btl=False
        )
        if tmpl and 'sale_order_template_id' in self._fields:
            create_vals['sale_order_template_id'] = tmpl.id
        custom_name = self._resolve_rental_order_name(active_sub=active_sub, channel='subscription')
        if custom_name:
            create_vals['name'] = custom_name

        order = self.with_context(default_plan_id=False).create(self._filter_existing_fields(create_vals))
        if 'plan_id' in order._fields and order.plan_id:
            order.sudo().write({'plan_id': False})

        if self._bo_garment_lines(order):
            if order.state in ('draft', 'sent'):
                order.with_context(default_plan_id=False).action_confirm()
            msg = (f"Orden {order.name} creada para el arriendo {bo_rental_id} con "
                   f"{len(self._bo_garment_lines(order))} prenda(s) ({email} | {ciclo})")
        else:
            order.message_post(body=Markup(
                '<b>Sync BO (arriendos):</b> arriendo vigente sin prendas asignadas (BO no informa prendas o no '
                'hay unidad libre); la orden queda en presupuesto hasta completar sus prendas.'
            ))
            msg = f"Orden {order.name} creada en presupuesto para el arriendo {bo_rental_id} (sin prendas en BO)"
        if notes:
            msg += f" | {' ; '.join(notes[:5])}"
        return 'created', order, msg

    @api.model
    def _bo_rental_skip_result(self, decision, bo_rental_id, status_raw, linked_all):
        """Arriendo BO que no se crea en Odoo, con el motivo para la bandeja de revisión."""
        policy = self._bo_policy_start()
        policy_txt = policy.strftime('%d-%m-%Y') if policy else 'la fecha de la política'
        texts = {
            'skip_cancelled': f"Arriendo {bo_rental_id} cancelado en BO y sin orden en Odoo: no se crea.",
            'skip_legacy': (
                f"Arriendo {bo_rental_id} anterior al {policy_txt} sin orden en Odoo: no se crea "
                "(antes de la política de BO, Odoo es la fuente de verdad)."
            ),
            'skip_traced': (
                f"Arriendo {bo_rental_id} ya registrado en {linked_all[:1].name} (cancelada en Odoo): "
                "no se vuelve a crear."
            ),
            'skip_not_current': (
                f"Arriendo {bo_rental_id} ({status_raw}) sin orden en Odoo: no se crea porque ya no está "
                "vigente; revisar en Odoo."
            ),
            'skip_no_partner': f"Arriendo {bo_rental_id} sin cliente identificable.",
        }
        record = linked_all[:1] if decision == 'skip_traced' else self.browse()
        return 'skipped', record, texts.get(decision, f"Arriendo {bo_rental_id} omitido ({decision}).")

    # -------------------------------------------------------------------------
    # 5. DETALLE DE PEDIDOS / ÍTEMS (orders-*.csv -> Líneas unitarias en RO / STKOUT)
    # -------------------------------------------------------------------------
    @api.model
    def upsert_from_bo_order(self, row, dry_run=False):
        order_code = _pick(row, ['Código del pedido'])
        internal_id = _pick(row, ['ID interno'])
        email = _pick(row, ['Email del cliente']).lower()
        client_name = _pick(row, ['Nombre del cliente'])
        status_raw = _pick(row, ['Estado']).lower()
        pay_status = _pick(row, ['Estado de pago']).lower()
        fulfill_status = _pick(row, ['Estado de despacho']).lower()
        channel = _pick(row, ['Canal'])
        created_str = _pick(row, ['Fecha de creación'])

        skus_raw = _pick(row, ['SKUs de ítems'])
        names_raw = _pick(row, ['Nombres de ítems'])
        prices_raw = _pick(row, ['Precio unitario por ítem (CLP)'])

        if not order_code and not internal_id:
            return 'skipped', self.browse(), 'Fila de pedido sin Código ni ID interno.'

        # Regla dic-2026: los pedidos BO de suscripción NO crean ni modifican órdenes de alquiler
        # (BO genera varios pedidos por cliente en un mismo día). Se guardan como referencia y el
        # importador de arriendos (rentals) los usa vía "Arriendo vinculado" para completar código
        # de pedido y prendas. Los pedidos BTL siguen su flujo propio más abajo.
        _skus_probe = [s.strip() for s in skus_raw.split(';')] if skus_raw else []
        if not (any('-btl-' in s.lower() for s in _skus_probe) or 'btl' in (channel or '').lower()):
            action, snap, msg = self.env['oulalab.bo.order.snapshot'].upsert_from_row(row, dry_run=dry_run)
            if not dry_run and snap and snap.rental_id:
                self._bo_complete_orders_from_snapshot(snap)
            return action, snap, msg

        Partner = self.env['res.partner']
        partner = Partner._find_bo_partner(email=email, name=client_name)
        if not partner and not dry_run:
            partner = Partner.create({
                'name': client_name or email,
                'email': email or False,
                'company_type': 'person',
            })

        created_dt, _ = parse_bo_iso_datetime(created_str)
        SeqModel = self.env['oulalab.bo.rental.sequence']
        rental_base_dom = SeqModel.build_rental_order_domain()

        skus = [s.strip() for s in skus_raw.split(';')] if skus_raw else []
        names = [n.strip() for n in names_raw.split(';')] if names_raw else []
        prices = [p.strip() for p in prices_raw.split(';')] if prices_raw else []

        existing = self.search(
            [
                ('is_subscription', '=', False),
                '|', ('x_bo_order_code', '=', order_code), ('x_studio_bo_order_code', '=', order_code),
            ],
            limit=1,
        ) if order_code else self.browse()

        if not existing and partner and created_dt:
            # 1. Coincidencia exacta por ventana de ±5 minutos
            win_start = created_dt - timedelta(minutes=5)
            win_end = created_dt + timedelta(minutes=5)
            existing = self.search(
                rental_base_dom + [
                    ('is_subscription', '=', False),
                    ('partner_id', '=', partner.id),
                    ('rental_start_date', '>=', win_start),
                    ('rental_start_date', '<=', win_end),
                ],
                order='id desc',
                limit=1,
            )

        if not existing and partner and created_dt and (skus or names):
            # 2. Coincidencia con orden manual en ventana de ±3 días validando prendas
            day_start = created_dt - timedelta(days=3)
            day_end = created_dt + timedelta(days=3)
            candidates = self.search(
                rental_base_dom + [
                    ('is_subscription', '=', False),
                    ('state', '!=', 'cancel'),
                    ('partner_id', '=', partner.id),
                    ('x_bo_order_code', '=', False),
                    '|',
                    '&', ('rental_start_date', '>=', day_start), ('rental_start_date', '<=', day_end),
                    '&', ('date_order', '>=', day_start), ('date_order', '<=', day_end),
                ],
                order='id desc',
                limit=15,
            )
            if candidates:
                cycle_sync = self.env['oulalab.bo.cycle.sync']
                bo_skus_upper = [s.upper() for s in skus if s]
                bo_tokens = cycle_sync._norm_tokens(names)
                best_cand = self.browse()
                best_score = (0, -999999)

                for cand in candidates:
                    cand_codes = [(c or '').upper() for c in cand.order_line.mapped('product_id.default_code') if c]
                    sku_hits = sum(
                        1 for bs in bo_skus_upper
                        if any(cc == bs or cc.startswith(bs + '-') for cc in cand_codes)
                    )
                    cand_tokens = cycle_sync._norm_tokens(cand.order_line.mapped('product_id.name'))
                    token_hits = len(bo_tokens & cand_tokens)

                    if sku_hits == 0 and token_hits < 2:
                        continue

                    cand_dt = getattr(cand, 'rental_start_date', False) or cand.date_order
                    diff_secs = abs((created_dt - cand_dt).total_seconds()) if cand_dt else 999999
                    score = (sku_hits * 10 + token_hits, -diff_secs)
                    if score > best_score:
                        best_score = score
                        best_cand = cand

                if best_cand:
                    existing = best_cand

        item_count = max(len(skus), len(names))
        ProductTmpl = self.env['product.template']
        fallback_prod = self._get_fallback_rental_product()

        preferred_ids = set(existing.order_line.mapped('product_id').ids) if existing else set()
        used_in_order = set()
        new_lines = []
        selection_notes = []

        for i in range(item_count):
            sku_tok = skus[i] if i < len(skus) else ''
            item_name = names[i] if i < len(names) else sku_tok
            qty = 1.0
            try:
                raw_price = float(prices[i]) if i < len(prices) and prices[i] else 0.0
            except ValueError:
                raw_price = 0.0

            avail_preferred = preferred_ids - used_in_order
            prod, is_avail, sel_msg = ProductTmpl._select_available_unit_for_bo_sku(
                bo_sku=sku_tok,
                garment_name=item_name,
                qty_needed=qty,
                preferred_product_ids=avail_preferred,
            )
            if prod and prod.id in used_in_order:
                prod, is_avail, sel_msg = ProductTmpl._select_available_unit_for_bo_sku(
                    bo_sku=sku_tok,
                    garment_name=item_name,
                    qty_needed=qty,
                    preferred_product_ids=None,
                )

            if not prod:
                prod = fallback_prod
            else:
                used_in_order.add(prod.id)
            selection_notes.append(sel_msg)

            is_btl_item = '-btl-' in sku_tok.lower() or 'btl' in channel.lower()
            effective_price = (raw_price or prod.list_price or 0.0) if is_btl_item else 0.0
            line_dict = {
                'product_id': prod.id,
                'name': f"[{prod.default_code}] {item_name}" if prod.default_code and prod != fallback_prod else (item_name or prod.display_name),
                'product_uom_qty': qty,
                'price_unit': effective_price,
            }
            if 'is_rental' in self.env['sale.order.line']._fields:
                line_dict['is_rental'] = True
            new_lines.append((0, 0, line_dict))

        is_btl_order = any('-btl-' in s.lower() for s in skus) or 'btl' in channel.lower()
        active_sub = self.browse() if is_btl_order else self._find_oulaplan_contract(partner=partner)
        vals = {
            'x_bo_sync_status': f"{status_raw}|{pay_status}|{fulfill_status}",
            'x_bo_order_code': order_code,
            'bo_order_ref': order_code,
            'x_bo_channel': channel or ('btl' if is_btl_order else 'subscription'),
            'bo_channel': channel or ('btl' if is_btl_order else 'subscription'),
            'x_bo_last_sync_at': fields.Datetime.now(),
            'bo_last_sync': fields.Datetime.now(),
        }
        if 'plan_id' in self._fields:
            vals['plan_id'] = False
        btl_cycle = self._bo_btl_cycle_value() if is_btl_order else ''
        if btl_cycle:
            vals['x_studio_ciclo'] = btl_cycle
        if order_code and 'x_studio_bo_order_code' in self._fields:
            vals['x_studio_bo_order_code'] = order_code
        if active_sub and 'x_studio_suscripcion_id' in self._fields and not (existing and existing.x_studio_suscripcion_id):
            vals['x_studio_suscripcion_id'] = active_sub.id
        if channel:
            vals['client_order_ref'] = f"{order_code} ({channel})" if order_code else channel

        if existing:
            if not dry_run:
                if new_lines and len(existing.order_line) == 1 and existing.order_line[0].product_id == fallback_prod:
                    if existing.state == 'sale':
                        existing.action_draft()
                    existing.order_line.unlink()
                    vals['order_line'] = new_lines
                    existing.write(self._filter_existing_fields(vals))
                    if 'plan_id' in existing._fields and existing.plan_id:
                        existing.sudo().write({'plan_id': False})
                    if status_raw != 'cancelled':
                        existing.with_context(default_plan_id=False).action_confirm()
                        existing._trigger_physical_stock_reservation()
                else:
                    existing.write(self._filter_existing_fields(vals))
                    if existing.state == 'sale' and status_raw != 'cancelled':
                        existing._trigger_physical_stock_reservation()
                if is_btl_order and pay_status == 'paid' and existing.state == 'sale' and existing.invoice_status == 'to invoice':
                    try:
                        existing._create_invoices()
                    except Exception:
                        pass
            return 'updated', existing, f"Pedido {order_code} -> {existing.name}: {' | '.join(selection_notes)}"

        if status_raw in ('cancelled', 'canceled'):
            return 'skipped', self.browse(), f"Pedido cancelado {order_code} omitido (no se crea en Odoo)."

        tmpl = self.env['oulalab.bo.cycle.sync']._resolve_order_template(
            subscription=active_sub, partner=partner, is_btl=is_btl_order
        )
        create_vals = {
            'partner_id': partner.id,
            'is_rental_order': True,
            'is_subscription': False,
            'plan_id': False,
            'order_line': new_lines or [(0, 0, {'product_id': fallback_prod.id, 'product_uom_qty': 1.0})],
            **vals,
        }
        if tmpl and 'sale_order_template_id' in self._fields:
            create_vals['sale_order_template_id'] = tmpl.id

        if created_dt:
            create_vals['date_order'] = created_dt
            if 'rental_start_date' in self._fields:
                create_vals['rental_start_date'] = created_dt
            if 'rental_return_date' in self._fields:
                cfg = self.env['oulalab.bo.stock.config'].get_active_config()
                default_days = (cfg.btl_reservation_days or 3) if is_btl_order else (cfg.sub_default_duration_days or 15)
                create_vals['rental_return_date'] = created_dt + timedelta(days=default_days)
        if not dry_run:
            seq_channel = 'btl' if is_btl_order else 'subscription'
            custom_name = self._resolve_rental_order_name(active_sub=active_sub, channel=seq_channel)
            if custom_name:
                create_vals['name'] = custom_name
            elif is_btl_order:
                fallback_seq = self.env['ir.sequence'].next_by_code('sale.order') or ''
                if fallback_seq:
                    create_vals['name'] = f"BTL-RO-{fallback_seq}"
            existing = self.with_context(default_plan_id=False).create(
                self._filter_existing_fields(create_vals)
            )
            if 'plan_id' in existing._fields and existing.plan_id:
                existing.sudo().write({'plan_id': False})
            if status_raw in ('confirmed', 'fulfilled', 'pending') and status_raw != 'cancelled' and existing.state in ('draft', 'sent'):
                existing.with_context(default_plan_id=False).action_confirm()
                existing._trigger_physical_stock_reservation()
            if is_btl_order and pay_status == 'paid' and existing.state == 'sale' and existing.invoice_status == 'to invoice':
                try:
                    existing._create_invoices()
                except Exception:
                    pass
        comp_alerts = self.env['oulalab.bo.cycle.family.rule'].evaluate_order_composition(names)
        if comp_alerts and existing and not dry_run:
            existing.message_post(body=Markup("<br/>".join(f"⚠️ <b>{a}</b>" for a in comp_alerts)))
        alert_suffix = f" | {' ; '.join(comp_alerts)}" if comp_alerts else ""
        return 'created', existing, f"Pedido {order_code} creado: {' | '.join(selection_notes)}{alert_suffix}"

    # -------------------------------------------------------------------------
    # 6. RESERVAS DE INVENTARIO (inventory-reservations-*.csv)
    # -------------------------------------------------------------------------
    @api.model
    def upsert_from_bo_inventory_reservation(self, row, dry_run=False):
        res_code = _pick(row, ['Código de reserva'])
        sku = _pick(row, ['SKU'])
        garment_name = _pick(row, ['Prenda'])
        origin_type = _pick(row, ['Origen de la reserva']).lower()
        order_code = _pick(row, ['Código del pedido'])
        rental_uuid = _pick(row, ['Arriendo asociado'])
        rental_state = _pick(row, ['Estado del arriendo']).lower()
        return_code = _pick(row, ['Código de devolución'])
        return_state = _pick(row, ['Estado de devolución']).lower()
        bo_note = _pick(row, ['Descripción / nota'])
        is_manual = origin_type == 'manual'

        if not rental_uuid and not order_code:
            return 'skipped', self.browse(), f"Reserva sin pedido ni arriendo asociado ({res_code} - {sku})."
        if is_manual:
            # Cambio de prenda o prenda agregada a mano en BO: se suma al rental con ese ID
            # de arriendo BO, solo si el arriendo sigue vigente.
            skip_reason = bo_manual_reservation_skip_reason(rental_uuid, rental_state)
            if skip_reason:
                return 'skipped', self.browse(), f"{skip_reason} ({res_code} - {sku})."

        SeqModel = self.env['oulalab.bo.rental.sequence']
        rental_base_dom = SeqModel.build_rental_order_domain()

        order = self.search(
            rental_base_dom + ['|', ('x_bo_rental_id', '=', rental_uuid), ('x_studio_bo_rental_id', '=', rental_uuid)],
            limit=1,
        ) if rental_uuid else self.browse()

        if not order and order_code:
            order = self.search(['|', ('x_bo_order_code', '=', order_code), ('x_studio_bo_order_code', '=', order_code)], limit=1)

        if not order:
            return 'skipped', self.browse(), (
                f"No se encontró orden de alquiler para reserva {res_code} (arriendo={rental_uuid}, pedido={order_code})."
            )

        vals = {}
        if order_code and 'x_bo_order_code' in self._fields and not order.x_bo_order_code:
            vals['x_bo_order_code'] = order_code
        if order_code and 'x_studio_bo_order_code' in self._fields and not order.x_studio_bo_order_code:
            vals['x_studio_bo_order_code'] = order_code
        if return_code:
            vals['x_bo_return_order_id'] = return_code
        if return_state:
            vals['x_bo_return_status'] = return_state
        if rental_state:
            vals['x_bo_sync_status'] = rental_state
        vals['x_bo_last_sync_at'] = fields.Datetime.now()
        vals['bo_last_sync'] = fields.Datetime.now()

        qty = 1.0
        ProductTmpl = self.env['product.template']
        preferred_ids = set(order.order_line.mapped('product_id').ids)
        prod, is_avail, sel_msg = ProductTmpl._select_available_unit_for_bo_sku(
            bo_sku=sku,
            garment_name=garment_name,
            qty_needed=qty,
            preferred_product_ids=preferred_ids,
        )
        fallback_prod = self._get_fallback_rental_product()

        if not dry_run:
            if vals:
                order.write(self._filter_existing_fields(vals))
            if return_state in ('received', 'inspected') and 'rental_status' in order._fields:
                order.rental_status = 'returned'

            if prod:
                has_fallback = len(order.order_line) == 1 and order.order_line[0].product_id == fallback_prod
                already_has_prod = bool(order.order_line.filtered(lambda l: l.product_id == prod))
                if has_fallback or not already_has_prod:
                    was_sale = order.state == 'sale'
                    if was_sale:
                        order.action_draft()
                    if has_fallback:
                        order.order_line.unlink()
                    line_dict = {
                        'order_id': order.id,
                        'product_id': prod.id,
                        'name': f"[{prod.default_code}] {garment_name or prod.name}" if prod.default_code else (garment_name or prod.display_name),
                        'product_uom_qty': qty,
                        # Órdenes de plan: valor 0 vía descuento global 100% sobre el precio de lista.
                        'price_unit': prod.lst_price,
                        'discount': 100.0,
                    }
                    if 'is_rental' in self.env['sale.order.line']._fields:
                        line_dict['is_rental'] = True
                    self.env['sale.order.line'].create(line_dict)
                    if is_manual:
                        order.message_post(body=Markup(
                            "<b>Prenda agregada desde BO</b> (reserva manual {}{}): {}"
                        ).format(res_code, f" · {bo_note}" if bo_note else '', prod.default_code or prod.display_name))
                    if (was_sale or rental_state in ('active', 'overdue')) and rental_state != 'cancelled':
                        if order.state in ('draft', 'sent'):
                            order.action_confirm()
                        if rental_state not in ('returned',) and return_state not in ('received', 'inspected'):
                            order._trigger_physical_stock_reservation()
                elif order.state == 'sale' and rental_state in ('active', 'overdue') and return_state not in ('received', 'inspected'):
                    order._trigger_physical_stock_reservation()

        origin_txt = f"manual{f' ({bo_note})' if bo_note else ''} " if is_manual else ''
        return 'updated', order, (
            f"Reserva {origin_txt}{res_code} -> {order.name} | {sel_msg} | Dev={return_state or 'N/A'}"
        )

    # -------------------------------------------------------------------------
    # 7. ÓRDENES DE DEVOLUCIÓN (return-orders-*.csv)
    # -------------------------------------------------------------------------
    @api.model
    def upsert_from_bo_return_order(self, row, dry_run=False):
        ret_id = _pick(row, ['ID'])
        rental_uuid = _pick(row, ['Arriendo'])
        email = _pick(row, ['Email']).lower()
        status_raw = _pick(row, ['Activo', 'Estado']).lower()

        if not rental_uuid and not ret_id:
            return 'skipped', self.browse(), 'Fila de devolución sin ID ni Arriendo.'

        SeqModel = self.env['oulalab.bo.rental.sequence']
        rental_base_dom = SeqModel.build_rental_order_domain()

        order = self.search(
            rental_base_dom + ['|', ('x_bo_rental_id', '=', rental_uuid), ('x_studio_bo_rental_id', '=', rental_uuid)],
            limit=1,
        ) if rental_uuid else self.browse()

        if not order:
            return 'skipped', self.browse(), (
                f"No se encontró orden de alquiler con ID {rental_uuid} ({email})."
            )

        vals = {
            'x_bo_return_order_id': ret_id,
            'x_bo_return_status': status_raw,
            'x_bo_last_sync_at': fields.Datetime.now(),
            'bo_last_sync': fields.Datetime.now(),
        }
        if not dry_run:
            order.write(vals)
            if status_raw in ('received', 'inspected') and 'rental_status' in order._fields:
                order.rental_status = 'returned'
            order.message_post(
                body=Markup(f"<b>Devolución BO ({ret_id})</b>: estado actualizado a <b>{status_raw}</b>.")
            )
        return 'updated', order, f"Devolución ({status_raw}) vinculada a {order.name}"

    # -------------------------------------------------------------------------
    # 8. WEBHOOK EN TIEMPO REAL MERCADO PAGO (API GET /v1/payments/{payment_id})
    # -------------------------------------------------------------------------
    @api.model
    def process_mercadopago_webhook_payment(self, payment_id):
        import json
        import urllib.error
        import urllib.request

        pay_id_str = str(payment_id or '').strip()
        if not pay_id_str:
            return 'skipped', self.browse(), 'Webhook Mercado Pago sin payment_id.'

        cfg = self.env['oulalab.bo.outbound.config'].get_any_config()
        access_token = (cfg.mp_access_token or '').strip()
        if not access_token:
            return 'error', self.browse(), (
                f"Se recibió notificación de Mercado Pago (payment_id={pay_id_str}), "
                "pero falta configurar el 'Mercado Pago Access Token' en OulaLab BO Sync > Configuración > Webhook Saliente & MP."
            )

        url = f"https://api.mercadopago.com/v1/payments/{pay_id_str}"
        req = urllib.request.Request(
            url,
            headers={
                'Authorization': f'Bearer {access_token}',
                'Content-Type': 'application/json',
            },
            method='GET',
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                mp_data = json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as http_err:
            err_body = http_err.read().decode('utf-8', errors='replace')[:400]
            return 'error', self.browse(), f"Error HTTP {http_err.code} consultando Mercado Pago API: {err_body}"
        except Exception as exc:
            return 'error', self.browse(), f"Error conectando con Mercado Pago API: {exc}"

        status_map = {
            'approved': 'Aprobado',
            'rejected': 'Rechazado',
            'cancelled': 'Cobro anulado',
            'refunded': 'Reembolsado',
            'charged_back': 'Reembolsado',
            'in_process': 'Pendiente',
            'pending': 'Pendiente',
        }
        raw_status = (mp_data.get('status') or '').lower()
        mapped_status = status_map.get(raw_status, raw_status.title())

        tx_amount = float(mp_data.get('transaction_amount') or 0.0)
        tx_details = mp_data.get('transaction_details') or {}
        net_received = float(tx_details.get('net_received_amount') or 0.0)
        fee_details = mp_data.get('fee_details') or []
        total_fees = -sum(float(f.get('amount') or 0.0) for f in fee_details)
        refunded_amt = float(mp_data.get('transaction_amount_refunded') or 0.0)
        ext_ref = (mp_data.get('external_reference') or '').strip()
        payer_email = ((mp_data.get('payer') or {}).get('email') or '').strip().lower()
        desc = (mp_data.get('description') or '').strip()
        pay_method = (mp_data.get('payment_type_id') or '').strip()
        pay_method_id = (mp_data.get('payment_method_id') or '').strip()
        date_approved = (mp_data.get('date_approved') or mp_data.get('date_created') or '').strip()

        # Si external_reference no viene en el pago pero sí payer.email, intentar encontrar el OULAPLAN del cliente
        if not ext_ref and payer_email:
            partner = self.env['res.partner']._find_bo_partner(email=payer_email)
            if partner:
                sub = self._find_oulaplan_contract(partner=partner)
                if sub:
                    ext_ref = sub.x_studio_bo_order_code or sub.name

        normalized_row = {
            'Número de operación': pay_id_str,
            'Fecha de la compra': date_approved,
            'Estado': mapped_status,
            'Descripción del estado': mp_data.get('status_detail') or raw_status,
            'Cobro': tx_amount,
            'Cargos e impuestos': total_fees,
            'Anulaciones y reembolsos': refunded_amt,
            'Total a recibir': net_received if net_received else (tx_amount + total_fees),
            'Herramienta de cobro': 'Webhook API MP',
            'Medio de pago': pay_method,
            'Descripción del medio de pago': pay_method_id,
            'Descripción del ítem': desc,
            'Referencia externa': ext_ref,
        }
        return self.upsert_from_mercadopago_sale(normalized_row, dry_run=False)

    # -------------------------------------------------------------------------
    # Reservas Book The Look (btl-bookings-*.csv): una orden BTL-RO-* por reserva
    # -------------------------------------------------------------------------
    @api.model
    def _bo_btl_parse_row(self, row):
        booking_id = _pick(row, ['ID reserva BTL'])
        status = _pick(row, ['Estado']).lower()
        order_uuid = _pick(row, ['ID pedido BO'])
        try:
            amount = float(_pick(row, ['Monto (CLP)']) or 0)
        except ValueError:
            amount = 0.0
        return {
            'booking_id': booking_id,
            'short': booking_id[:8],
            'status': status,
            'phase': btl_booking_phase(status),
            'email': _pick(row, ['Email']).lower(),
            'name': _pick(row, ['Nombre del cliente']),
            'sku': _pick(row, ['SKU']),
            'variant_id': _pick(row, ['ID de variante']),
            'bo_stock': _pick(row, ['Stock BO']),
            'garment': _pick(row, ['Prenda']),
            'clutch_sku': _pick(row, ['SKU clutch']),
            'clutch_variant_id': _pick(row, ['ID de variante clutch']),
            'delivery_on': _pick(row, ['Fecha de entrega'])[:10],
            'return_on': _pick(row, ['Fecha de devolución', 'Fin de uso'])[:10],
            'tier': _pick(row, ['Tarifa']).lower(),
            'amount': amount,
            'order_code': _pick(row, ['Código pedido BO']) or btl_order_code(order_uuid),
            'payment_id': _pick(row, ['ID pago BO']),
            'hold_id': _pick(row, ['ID hold']),
            'created_at': _pick(row, ['Fecha de creación']),
        }

    @api.model
    def _bo_btl_cycle_value(self):
        """Opción Book The Look del campo Studio x_studio_ciclo ('BTL'; antes 'BLT')."""
        field = self._fields.get('x_studio_ciclo')
        if not field or field.type != 'selection':
            return ''
        try:
            values = field.get_values(self.env)
        except Exception:  # noqa: BLE001 (selección dinámica o campo sin opciones)
            values = []
        return btl_cycle_value(values)

    @api.model
    def _bo_btl_window(self, info):
        """Inicio y devolución (UTC) de la reserva con la hora de la configuración BTL."""
        cfg = self.env['oulalab.bo.stock.config'].get_active_config()
        start_clock = btl_parse_clock(cfg.btl_delivery_window if cfg else '', (10, 0))
        return_clock = btl_parse_clock(cfg.btl_return_cutoff_time if cfg else '', (18, 0))
        return btl_window_utc(info['delivery_on'], info['return_on'], start_clock, return_clock)

    @api.model
    def _bo_btl_departed(self, order):
        """True si la prenda ya salió (Odoo registró la entrega de la línea de alquiler)."""
        if 'rental_status' in order._fields and order.rental_status in ('return', 'returned'):
            return True
        lines = order.order_line.filtered(lambda l: getattr(l, 'is_rental', False)) or \
            order.order_line.filtered(lambda l: l.product_id.type != 'service')
        return any(line.qty_delivered for line in lines)

    @api.model
    def _bo_btl_find_order(self, info, partner, allow_link=True):
        """(orden, cómo) de la reserva en Odoo.

        'id': ya vinculada por ID de reserva. Si no, y allow_link, la orden BTL que el equipo
        creó a mano: 'pedido' (su referencia trae el código del pedido BO) o 'ventana' (misma
        prenda y fecha de inicio a ±3 días, y misma clienta si BO la identifica). 'varias':
        más de una candidata (no se elige ninguna).
        """
        if info['booking_id']:
            order = self.search([('x_bo_btl_booking_id', '=', info['booking_id'])], limit=1)
            if order:
                return order, 'id'
        if not allow_link:
            return self.browse(), ''
        try:
            delivery_day = datetime.strptime(info['delivery_on'], '%Y-%m-%d').date() if info['delivery_on'] else False
        except ValueError:
            delivery_day = False
        commercial = partner.commercial_partner_id if partner else False
        found = []
        for cand in self.search([
            ('x_rental_business_line', '=', 'btl'),
            ('x_bo_btl_booking_id', '=', False),
            ('state', '!=', 'cancel'),
        ], order='id desc', limit=200):
            start = cand.rental_start_date if 'rental_start_date' in cand._fields else False
            reason = btl_link_reason(
                order_ref=' '.join(filter(None, [cand.client_order_ref or '', cand.x_bo_order_code or ''])),
                unit_codes=cand.order_line.mapped('product_id.default_code'),
                start_day=start.date() if start else False,
                same_partner=(cand.partner_id.commercial_partner_id == commercial) if commercial else None,
                booking_code=info['order_code'],
                sku=info['sku'],
                delivery_day=delivery_day,
            )
            if reason:
                found.append((cand, reason))
        pick = [f for f in found if f[1] == 'pedido'] or found
        if len(pick) == 1:
            return pick[0][0], pick[0][1]
        return self.browse(), ('varias' if pick else '')

    @api.model
    def _bo_btl_free_units(self, units):
        """Unidades libres ahora en las ubicaciones de disponible (Racks y afines)."""
        if not units:
            return units
        locs = self.env['oulalab.bo.stock.config'].get_active_config().get_available_locations_tree()
        quants = self.env['stock.quant'].search([('product_id', 'in', units.ids), ('location_id', 'in', locs.ids)])
        free_ids = {q.product_id.id for q in quants if q.quantity - q.reserved_quantity >= 1}
        return units.filtered(lambda u: u.id in free_ids)

    @api.model
    def _bo_btl_units(self, sku, variant_id, bo_stock):
        """(unidades, todas_libres, detalle) de la prenda reservada.

        Solo por SKU o ID de variante: el nombre de la prenda es el mismo en todas las tallas
        y el respaldo por nombre podría tomar otra talla. Un conjunto trae todas sus piezas.
        """
        Tmpl = self.env['product.template']
        key = sku or variant_id
        units = Tmpl._get_candidate_units_for_bo_sku(bo_sku=key, garment_name=None, allow_name_fallback=False)
        pieces = btl_set_piece_count(sku, len(units), bo_stock)
        if pieces == 1 or not units:
            prod, is_avail, sel_msg = Tmpl._select_available_unit_for_bo_sku(bo_sku=key, garment_name=None)
            return prod, is_avail, sel_msg
        if not pieces:
            return units.browse(), False, (
                f"Conjunto {sku}: {len(units)} piezas en Odoo no calzan con el stock BO ({bo_stock}); asignarlas a mano."
            )
        free = self._bo_btl_free_units(units)
        chosen = (free + (units - free))[:pieces]
        all_free = all(u in free for u in chosen)
        return chosen, all_free, (
            f"Conjunto {sku}: {len(chosen)} piezas ({', '.join(chosen.mapped('default_code'))})"
            f"{'' if all_free else ', alguna sin unidad libre en Racks'}"
        )

    @api.model
    def _bo_btl_tax_percent(self, product):
        taxes = product.taxes_id
        if hasattr(taxes, '_filter_taxes_by_company'):
            taxes = taxes._filter_taxes_by_company(self.env.company)
        else:
            taxes = taxes.filtered(lambda t: not t.company_id or t.company_id == self.env.company)
        return sum(t.amount for t in taxes if t.amount_type == 'percent' and not t.price_include)

    @api.model
    def _bo_btl_order_name(self):
        name = self.env['oulalab.bo.rental.sequence'].get_next_order_name(channel='btl')
        if name:
            return name
        seq = self.env['ir.sequence'].next_by_code('sale.order') or ''
        return f"BTL-RO-{seq}" if seq else False

    @api.model
    def _bo_btl_status_vals(self, order, info, link=False):
        now = fields.Datetime.now()
        vals = {
            'x_bo_sync_status': f"btl:{info['status']}",
            'x_bo_last_sync_at': now,
            'bo_last_sync': now,
        }
        if link:
            vals['x_bo_btl_booking_id'] = info['booking_id']
        if not (order and (order.x_bo_channel or order.bo_channel)):
            vals['x_bo_channel'] = 'book_the_look'
            vals['bo_channel'] = 'book_the_look'
        if info['order_code'] and not (order and order.x_bo_order_code):
            vals['x_bo_order_code'] = info['order_code']
        if info['payment_id']:
            # ID del pago en BO: Mercado Pago lo trae como referencia externa del cobro, y con él
            # el panel de boletas calza el pago de la reserva (nunca por monto).
            vals['x_bo_last_payment_id'] = info['payment_id']
        if info.get('hold_id') and not (order and order.x_bo_btl_hold_id == info['hold_id']):
            vals['x_bo_btl_hold_id'] = info['hold_id']
        return vals

    @api.model
    def upsert_from_bo_btl_booking(self, row, dry_run=False):
        """Reserva Book The Look de BO -> orden BTL-RO-* en Odoo (una orden por reserva).

        - Sin orden en Odoo y creada en BO hasta el 30-11-2026: nada que hacer (BTL_NO_ACTION:
          la línea del lote se descarta sola). Hasta esa fecha solo cuentan las órdenes BTL de
          Odoo; lo demás de BO son pruebas o errores de implementación.
        - Desde el 01-12-2026, toda reserva sin orden se registra, salvo pruebas, simulaciones,
          ajustes o cuentas internas (btl_prueba) y las que alguien descartó a mano:
          - confirmada, entregada, atrasada o devuelta: primero se busca la orden BTL que el
            equipo creó a mano para esa reserva y se vincula; si no hay, se crea la orden
            confirmada con la unidad física del SKU, la ventana de BO y el monto BO sin IVA;
          - hold sin pagar: queda como presupuesto (se confirma sola si BO la confirma);
          - cancelada, o hold vencido o abandonado (desistida): queda registrada y cancelada.
          Si hay dudas (btl_dudas, o un contacto nuevo), la línea pregunta (BTL_PREGUNTA) y
          solo se registra si alguien la aprueba.
        - Con orden: se actualiza el estado BO; si aún no sale la prenda, también la ventana.
          Cancelada en BO, o el hold de un presupuesto venció: se cancela la orden si la prenda
          no salió. Si BO confirma una reserva que el sync registró cancelada, se reactiva.
        - Nunca registra salidas ni devoluciones de stock: eso lo hace el equipo en Odoo.
        """
        info = self._bo_btl_parse_row(row)
        if not info['booking_id']:
            return 'skipped', self.browse(), 'Fila BTL sin ID de reserva.'
        phase = info['phase']
        label = (
            f"Reserva BTL {info['short']} ({info['sku'] or info['garment'] or 'sin SKU'}, "
            f"{info['delivery_on'] or '?'} → {info['return_on'] or '?'}, BO '{info['status'] or 'sin estado'}')"
        )
        if phase == 'unknown':
            return 'skipped', self.browse(), f"{label}: estado de BO desconocido, revisar antes de aplicar."

        Partner = self.env['res.partner']
        partner = Partner._find_bo_partner(email=info['email']) if info['email'] else Partner.browse()
        # Una reserva cancelada o sin confirmar solo toca la orden que ya tiene su ID: una orden
        # hecha a mano para la misma clienta y prenda puede ser la de la reserva que la reemplazó.
        order, how = self._bo_btl_find_order(
            info, partner, allow_link=phase in ('reserved', 'with_customer', 'overdue', 'returned')
        )

        if not order:
            if btl_es_historia(info['created_at']):
                return 'skipped', self.browse(), (
                    f"{BTL_NO_ACTION}: {label}, creada en BO antes del 01-12-2026 y sin orden en Odoo "
                    "(hasta esa fecha solo cuentan las órdenes BTL de Odoo)."
                )
            prueba = btl_prueba(info['email'], info['name'])
            if prueba:
                return 'skipped', self.browse(), f"{BTL_NO_ACTION}: {label}, {prueba}: no se registra en Odoo."
            if self._bo_btl_descartada(info['booking_id']):
                return 'skipped', self.browse(), (
                    f"{BTL_NO_ACTION}: {label}: alguien descartó su registro en un lote anterior."
                )

        if phase == 'unconfirmed':
            abierto = btl_hold_abierto(info['status'])
            if not order:
                return self._bo_btl_create_order(
                    info, partner, label, dry_run=dry_run, modo='presupuesto' if abierto else 'cancelada')
            if order.state == 'cancel':
                return 'skipped', order, f"{BTL_NO_ACTION}: {label}; {order.name} ya está cancelada."
            if order.state in ('draft', 'sent'):
                if abierto:
                    return self._bo_btl_update_order(order, info, how, label, dry_run=dry_run)
                if not dry_run:
                    order.write(self._filter_existing_fields(self._bo_btl_status_vals(order, info)))
                    order.with_context(disable_cancel_warning=True).action_cancel()
                    order.message_post(body=Markup(
                        "<b>Reserva Book The Look {}</b>: la clienta no la pagó (BO '{}'); se cancela el presupuesto."
                    ).format(info['booking_id'], info['status']))
                return 'updated', order, (
                    f"{label}: no se pagó (BO '{info['status']}'); se cancela el presupuesto {order.name}."
                )
            return 'skipped', order, f"{label}: BO la tiene sin confirmar pero ya existe {order.name}; revisar."

        if phase == 'cancelled':
            if not order:
                return self._bo_btl_create_order(info, partner, label, dry_run=dry_run, modo='cancelada')
            if order.state == 'cancel':
                return 'skipped', order, f"{BTL_NO_ACTION}: {label} cancelada; {order.name} ya está cancelada."
            if self._bo_btl_departed(order):
                return 'skipped', order, (
                    f"{label}: cancelada en BO, pero {order.name} ya registró la salida de la prenda; revisar a mano."
                )
            if not dry_run:
                order.write(self._filter_existing_fields(self._bo_btl_status_vals(order, info)))
                order.with_context(disable_cancel_warning=True).action_cancel()
                order.message_post(body=Markup("<b>Reserva Book The Look {} cancelada en BO</b>: se cancela la orden (la prenda no había salido).").format(info['booking_id']))
            return 'updated', order, f"{label}: cancelada en BO; se cancela {order.name} (la prenda no había salido)."

        if how == 'varias':
            return 'skipped', self.browse(), (
                f"{label}: hay más de una orden BTL creada a mano que podría ser esta reserva; vincularla a mano."
            )
        if order:
            return self._bo_btl_update_order(order, info, how, label, dry_run=dry_run)
        return self._bo_btl_create_order(info, partner, label, dry_run=dry_run)

    @api.model
    def _bo_btl_descartada(self, booking_id):
        """True si alguien descartó a mano, en un lote anterior, la pregunta de registrar esta
        reserva en Odoo (BTL_PREGUNTA): no se vuelve a proponer."""
        Linea = self.env['oulalab.bo.staging.line'].sudo()
        if not booking_id or 'discarded_by_user' not in Linea._fields:
            return False
        return bool(Linea.search_count([
            ('effective_entity_type', '=', 'btl_bookings'),
            ('external_key', '=', booking_id),
            ('discarded_by_user', '=', True),
            ('changes_summary', 'ilike', BTL_PREGUNTA),
        ], limit=1))

    @api.model
    def _bo_btl_update_order(self, order, info, how, label, dry_run=False):
        changes = []
        link = how in ('pedido', 'ventana')
        if link:
            changes.append(
                f"se vincula {order.name} (creada a mano) por "
                f"{'código de pedido BO' if how == 'pedido' else 'clienta, prenda y fecha'}"
            )
        new_vals = {}
        if info['phase'] == 'reserved' and order.state != 'cancel' and not self._bo_btl_departed(order):
            start, ret = self._bo_btl_window(info)
            if start and ret and 'rental_start_date' in order._fields and (
                order.rental_start_date != start or order.rental_return_date != ret
            ):
                new_vals = {'rental_start_date': start, 'rental_return_date': ret}
                changes.append(f"ventana BO {info['delivery_on']} → {info['return_on']}")
        # Una reserva que el sync registró cancelada (hold vencido o cancelada en BO) y que BO
        # ahora confirma se reactiva; una orden cancelada a mano no se toca.
        previo = order.x_bo_sync_status or ''
        reactivar = (
            order.state == 'cancel' and info['phase'] in ('reserved', 'with_customer', 'overdue')
            and previo.startswith('btl:') and btl_booking_phase(previo[4:]) in ('unconfirmed', 'cancelled')
        )
        if reactivar:
            changes.append('se reactiva la orden (BO confirmó la reserva)')
        confirm = (order.state in ('draft', 'sent') or reactivar) and info['phase'] in ('reserved', 'with_customer', 'overdue')
        if confirm:
            changes.append('se confirma la orden')
        status_tag = f"btl:{info['status']}"
        if (order.x_bo_sync_status or '') != status_tag:
            changes.append(f"estado BO {(order.x_bo_sync_status or 'sin estado').replace('btl:', '')} → {info['status']}")
        if not dry_run:
            if reactivar:
                order.action_draft()
            vals = self._bo_btl_status_vals(order, info, link=link)
            vals.update(new_vals)
            order.write(self._filter_existing_fields(vals))
            if confirm:
                order.with_context(default_plan_id=False).action_confirm()
                order._trigger_physical_stock_reservation()
            if changes:
                order.message_post(body=Markup("<b>Reserva Book The Look {}</b>: {}.").format(
                    info['booking_id'], '; '.join(changes)))
        return 'updated', order, f"{label} -> {order.name}: {'; '.join(changes) if changes else 'sin cambios'}."

    @api.model
    def _bo_btl_create_order(self, info, partner, label, dry_run=False, modo='confirmar'):
        """Crea la orden BTL de una reserva de BO.

        modo 'confirmar' (confirmada, entregada, atrasada o devuelta): orden confirmada; salvo
        si ya se devolvió, reserva la unidad en Racks. 'presupuesto' (hold sin pagar): queda en
        borrador. 'cancelada' (cancelada o desistida): queda registrada y cancelada. Ninguna
        mueve stock. Si hay dudas, el mensaje lleva BTL_PREGUNTA y la línea queda en revisión.
        """
        Tmpl = self.env['product.template']
        units, is_avail, sel_msg = self._bo_btl_units(info['sku'], info['variant_id'], info['bo_stock'])
        if not units:
            return 'skipped', self.browse(), f"{label}: {sel_msg}"
        prod = units[0]
        start, ret = self._bo_btl_window(info)
        if not (start and ret):
            return 'skipped', self.browse(), f"{label}: BO no trae fecha de entrega y devolución; no se crea."
        if not partner and not info['email']:
            if modo != 'confirmar':
                return 'skipped', self.browse(), (
                    f"{BTL_NO_ACTION}: {label}, sin pagar o cancelada y BO no identifica a la clienta: "
                    "no hay a quién registrarla."
                )
            return 'skipped', self.browse(), (
                f"{label}: BO no identifica a la clienta (perfil sin correo). {BTL_PREGUNTA}: si es un "
                "arriendo real, crea la orden BTL a mano con la prenda y las fechas (la próxima carga la "
                "vincula sola); si es una prueba o un ajuste de BO, descarta la línea."
            )
        dudas = btl_dudas(info['email'], info['amount'], info['created_at'], info['delivery_on'])
        if not partner:
            dudas.append(f"contacto nuevo {info['name'] or info['email']}: revisa si ya existe con otro correo")
        net = btl_net_price(info['amount'], self._bo_btl_tax_percent(prod))
        who = partner.display_name if partner else f"contacto nuevo {info['name'] or info['email']}"
        if modo == 'confirmar' and info['phase'] != 'returned':
            stock = f" ({'libre en Racks' if is_avail else 'SIN unidad libre ahora'})"
        else:
            stock = ''
        queda = {
            'confirmar': '',
            'presupuesto': ' Queda como presupuesto hasta que BO la confirme (hold sin pagar).',
            'cancelada': f" Queda registrada y cancelada (BO '{info['status']}').",
        }[modo]
        msg = (
            f"{label}: se crea orden BTL para {who} con {', '.join(units.mapped('default_code'))}{stock}, "
            f"{info['amount']:,.0f} CLP IVA incluido, tarifa {info['tier'] or 'sin dato'}.{queda}"
        )
        if dudas:
            msg += f" {BTL_PREGUNTA}: {'; '.join(dudas)}."
        if dry_run:
            return 'created', self.browse(), msg

        if not partner:
            partner = self.env['res.partner'].create({
                'name': info['name'] or info['email'],
                'email': info['email'],
                'company_type': 'person',
            })
        # El monto va en la primera pieza; las demás piezas de un conjunto quedan en 0 (como
        # las órdenes BTL hechas a mano).
        prices = {unit.id: (net if unit == prod else 0.0) for unit in units}
        if info['clutch_sku'] or info['clutch_variant_id']:
            clutch, _avail, _msg = Tmpl._select_available_unit_for_bo_sku(
                bo_sku=info['clutch_sku'] or info['clutch_variant_id'], garment_name=None)
            if clutch and clutch.id not in prices:
                prices[clutch.id] = 0.0
        lines = [
            (0, 0, {'product_id': pid, 'product_uom_qty': 1.0, 'price_unit': price, 'is_rental': True})
            for pid, price in prices.items()
        ]
        created_dt, _hour = parse_bo_iso_datetime(info['created_at'])
        vals = {
            'partner_id': partner.id,
            'is_rental_order': True,
            'is_subscription': False,
            'plan_id': False,
            'date_order': created_dt or fields.Datetime.now(),
            'rental_start_date': start,
            'rental_return_date': ret,
            'client_order_ref': info['order_code'] or f"BTL {info['short']}",
            'order_line': lines,
            **self._bo_btl_status_vals(self.browse(), info, link=True),
        }
        name = self._bo_btl_order_name()
        if name:
            vals['name'] = name
        btl_cycle = self._bo_btl_cycle_value()
        if btl_cycle:
            vals['x_studio_ciclo'] = btl_cycle
        tmpl = self.env['oulalab.bo.cycle.sync']._resolve_order_template(subscription=False, partner=partner, is_btl=True)
        if tmpl:
            vals['sale_order_template_id'] = tmpl.id
        order = self.with_context(default_plan_id=False).create(self._filter_existing_fields(vals))
        if 'plan_id' in order._fields and order.plan_id:
            order.sudo().write({'plan_id': False})
        if modo == 'confirmar':
            order.with_context(default_plan_id=False).action_confirm()
            if info['phase'] != 'returned':
                order._trigger_physical_stock_reservation()
        # Los precios son los de BO (sin IVA); si un recálculo de Odoo los cambió, se reponen.
        for line in order.order_line:
            target = prices.get(line.product_id.id)
            if target is not None and abs(line.price_unit - target) > 0.01:
                line.price_unit = target
        if modo == 'cancelada':
            order.with_context(disable_cancel_warning=True).action_cancel()
        note = Markup(
            "<b>Orden creada desde la reserva Book The Look {}</b> de BO: estado {}, entrega {}, "
            "devolución {}, tarifa {}, monto {} CLP (IVA incluido){}."
        ).format(
            info['booking_id'], info['status'], info['delivery_on'], info['return_on'],
            info['tier'] or 'sin dato', f"{info['amount']:,.0f}",
            f", pedido BO {info['order_code']}" if info['order_code'] else '',
        )
        if info['phase'] in ('with_customer', 'overdue'):
            note += Markup("<br/>BO la informa con la clienta: registrar la salida de la prenda en Odoo.")
        elif info['phase'] == 'returned':
            note += Markup("<br/>BO la informa devuelta: registrar en Odoo la salida y la devolución de la prenda.")
        elif modo == 'presupuesto':
            note += Markup("<br/>Hold sin pagar en BO: queda como presupuesto y se confirma sola si BO la confirma.")
        elif modo == 'cancelada':
            note += Markup("<br/>Se registra cancelada: BO la tiene '{}'.").format(info['status'])
        order.message_post(body=note)
        return 'created', order, msg

    @api.model
    def _bo_btl_review(self, row, action, order, message):
        """(alertas, detalle) de una reserva BTL para la revisión previa del lote."""
        info = self._bo_btl_parse_row(row)
        phase = info['phase']
        warnings, diffs = [], [message]
        try:
            delivery_day = datetime.strptime(info['delivery_on'], '%Y-%m-%d').date() if info['delivery_on'] else False
        except ValueError:
            delivery_day = False
        # BO no tiene un estado "entregada": la reserva sigue 'confirmed' mientras la clienta
        # usa la prenda. Si la entrega ya pasó y Odoo no registró la salida, se avisa.
        delivery_passed = bool(delivery_day) and delivery_day < fields.Date.context_today(self)
        if action == 'skipped':
            if not (message or '').startswith(BTL_NO_ACTION):
                warnings.append(message)
            return warnings, diffs
        if action == 'created':
            # Dudas (prueba o ajuste posible, contacto nuevo, sin clienta): se registra solo si
            # alguien aprueba la línea. Las demás altas limpias se aplican solas.
            if BTL_PREGUNTA in (message or ''):
                warnings.append(message[message.index(BTL_PREGUNTA):])
            if phase in ('cancelled', 'unconfirmed'):
                return warnings, diffs  # queda cancelada o como presupuesto: no mueve stock
            if 'SIN unidad libre' in (message or ''):
                warnings.append(
                    f"La prenda {info['sku']} no tiene unidad libre en Racks ahora: revisar que esté disponible "
                    f"para la entrega del {info['delivery_on']}."
                )
            if phase in ('with_customer', 'overdue'):
                warnings.append(
                    f"BO la informa {'atrasada' if phase == 'overdue' else 'entregada'}: después de crearla hay que "
                    "registrar la salida de la prenda en Odoo."
                )
            elif phase == 'returned':
                warnings.append(
                    "BO la informa devuelta: después de crearla hay que registrar en Odoo la salida y la "
                    "devolución de la prenda."
                )
            elif delivery_passed:
                warnings.append(
                    f"La entrega era el {info['delivery_on']}: si la prenda ya salió, registrar la salida en Odoo "
                    "después de crear la orden."
                )
            return warnings, diffs
        if order:
            departed = self._bo_btl_departed(order)
            returned = 'rental_status' in order._fields and order.rental_status == 'returned'
            if order.state == 'cancel' and phase in ('reserved', 'with_customer', 'overdue'):
                warnings.append(f"{order.name} está cancelada en Odoo pero la reserva sigue vigente en BO.")
            elif phase in ('with_customer', 'overdue') and not departed:
                warnings.append(
                    f"BO la informa {'atrasada' if phase == 'overdue' else 'entregada'} y {order.name} no tiene "
                    "registrada la salida de la prenda."
                )
            elif phase == 'reserved' and delivery_passed and not departed and order.state != 'cancel':
                warnings.append(
                    f"La entrega era el {info['delivery_on']} y {order.name} no tiene registrada la salida de la prenda."
                )
            elif phase == 'returned' and not returned:
                warnings.append(
                    f"BO la marca devuelta y {order.name} no tiene registrada la "
                    f"{'devolución' if departed else 'salida ni la devolución'} de la prenda."
                )
            total = order.amount_total or 0.0
            if info['amount'] and abs(total - info['amount']) > 1:
                diffs.append(f"Monto BO {info['amount']:,.0f} CLP vs total de {order.name} {total:,.0f} CLP.")
        return warnings, diffs


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    bo_garment_id = fields.Char(
        string='ID Prenda BO',
        index=True,
        copy=False,
        readonly=True,
    )
    bo_rental_line_id = fields.Char(
        string='ID Línea Arriendo BO',
        index=True,
        copy=False,
        readonly=True,
    )
    bo_order_line_id = fields.Char(
        string='ID Línea Pedido BO',
        index=True,
        copy=False,
        readonly=True,
    )
    bo_sku = fields.Char(
        string='SKU BO (Línea)',
        copy=False,
        readonly=True,
    )
