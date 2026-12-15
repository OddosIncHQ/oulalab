import base64
import csv
import gzip
import io
from collections import defaultdict
from odoo import api, fields, models
from odoo.exceptions import UserError


def _decode_uploaded_csv(binary_data, filename=''):
    if not binary_data:
        return []
    raw = base64.b64decode(binary_data)
    if (filename or '').lower().endswith('.gz') or raw[:2] == b'\x1f\x8b':
        raw = gzip.decompress(raw)
    for enc in ('utf-8-sig', 'latin-1'):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode('utf-8', errors='replace')

    sample = text[:2048]
    delimiter = ';' if sample.count(';') > sample.count(',') else ','
    reader = csv.DictReader(io.StringIO(text, newline=''), delimiter=delimiter)
    rows = []
    for row in reader:
        clean = {(k or '').strip(): (v or '').strip() for k, v in row.items() if k is not None}
        if any(clean.values()):
            rows.append(clean)
    return rows


def _to_int_folio(val):
    if not val:
        return None
    digits = ''.join(ch for ch in str(val) if ch.isdigit())
    return int(digits) if digits else None


class OulalabSystemAudit(models.Model):
    _name = 'oulalab.system.audit'
    _description = 'Auditoría e Inconsistencias Cross-Sistema (Odoo / BO / SII / MP)'
    _order = 'audit_date desc, id desc'

    name = fields.Char(
        string='Referencia Auditoría',
        default=lambda self: f"AUD-{fields.Date.context_today(self).strftime('%Y%m%d')}",
        required=True,
    )
    audit_date = fields.Datetime(string='Fecha Ejecución', default=fields.Datetime.now, readonly=True)
    period_start = fields.Date(
        string='Desde',
        default=lambda self: fields.Date.context_today(self).replace(day=1),
        required=True,
    )
    period_end = fields.Date(
        string='Hasta',
        default=fields.Date.context_today,
        required=True,
    )
    state = fields.Selection(
        [('draft', 'Borrador'), ('done', 'Ejecutada')],
        string='Estado',
        default='draft',
        readonly=True,
    )

    # Archivos externos opcionales para cruce completo
    sii_rcv_file = fields.Binary(string='RCV Ventas SII (.csv / .csv.gz)')
    sii_rcv_filename = fields.Char(string='Archivo SII RCV')
    mp_point_file = fields.Binary(string='Reporte MP Point (.csv)')
    mp_point_filename = fields.Char(string='Archivo MP Point')
    mp_subs_file = fields.Binary(string='Suscriptores MP (.csv)')
    mp_subs_filename = fields.Char(string='Archivo Suscriptores MP')

    line_ids = fields.One2many('oulalab.system.audit.line', 'audit_id', string='Hallazgos')

    # KPIs resumen
    total_findings = fields.Integer(string='Total Hallazgos', compute='_compute_summary')
    critical_count = fields.Integer(string='Críticos', compute='_compute_summary')
    high_count = fields.Integer(string='Altos', compute='_compute_summary')
    auto_fixable_count = fields.Integer(string='Auto-Corregibles', compute='_compute_summary')
    total_clp_impact = fields.Float(string='Impacto Financiero / Tributario (CLP)', compute='_compute_summary')

    @api.depends('line_ids', 'line_ids.severity', 'line_ids.state', 'line_ids.can_auto_fix', 'line_ids.amount_impact')
    def _compute_summary(self):
        for rec in self:
            open_lines = rec.line_ids.filtered(lambda l: l.state in ('open', 'in_review'))
            rec.total_findings = len(open_lines)
            rec.critical_count = len(open_lines.filtered(lambda l: l.severity == 'critical'))
            rec.high_count = len(open_lines.filtered(lambda l: l.severity == 'high'))
            rec.auto_fixable_count = len(open_lines.filtered(lambda l: l.can_auto_fix))
            rec.total_clp_impact = sum(open_lines.mapped('amount_impact'))

    def action_run_audit(self):
        """Ejecuta el análisis completo entre Odoo, BO, SII y Mercado Pago."""
        self.ensure_one()
        self.line_ids.unlink()
        findings = []

        def _add(category, severity, code, title, description, action_text,
                 res_model=False, res_id=0, record_ref='', amount=0.0, can_auto_fix=False, fix_payload=''):
            findings.append({
                'audit_id': self.id,
                'category': category,
                'severity': severity,
                'code': code,
                'name': title,
                'description': description,
                'recommended_action': action_text,
                'res_model': res_model or False,
                'res_id': res_id or 0,
                'record_ref': record_ref or '',
                'amount_impact': amount or 0.0,
                'can_auto_fix': can_auto_fix,
                'fix_payload': fix_payload or '',
            })

        self._audit_tax_and_invoicing(_add)
        self._audit_mp_subscriptions(_add)
        self._audit_rental_operations(_add)
        self._audit_inventory_health(_add)

        if findings:
            self.env['oulalab.system.audit.line'].create(findings)
        self.write({'state': 'done', 'audit_date': fields.Datetime.now()})
        return True

    def action_auto_fix_safe(self):
        """Aplica únicamente las correcciones automáticas seguras marcadas en los hallazgos abiertos."""
        self.ensure_one()
        fixable = self.line_ids.filtered(lambda l: l.state == 'open' and l.can_auto_fix)
        for line in fixable:
            line.action_auto_fix()
        return True

    # -------------------------------------------------------------------------
    # 1. AUDITORÍA TRIBUTARIA / SII / FACTURACIÓN ODOO / MP POINT
    # -------------------------------------------------------------------------
    def _audit_tax_and_invoicing(self, add):
        Move = self.env['account.move']
        moves = Move.search([
            ('move_type', 'in', ('out_invoice', 'out_refund')),
            ('invoice_date', '>=', self.period_start),
            ('invoice_date', '<=', self.period_end),
            ('state', '!=', 'cancel'),
        ])

        sii_rows = _decode_uploaded_csv(self.sii_rcv_file, self.sii_rcv_filename)
        sii_by_folio = {}
        for r in sii_rows:
            f_int = _to_int_folio(r.get('Folio'))
            if f_int:
                sii_by_folio[f_int] = r

        mp_point_rows = _decode_uploaded_csv(self.mp_point_file, self.mp_point_filename)
        mp_point_by_folio = {}
        for r in mp_point_rows:
            f_int = _to_int_folio(r.get('Folio'))
            if f_int:
                mp_point_by_folio[f_int] = r

        by_key = defaultdict(list)
        odoo_by_folio = {}
        for mv in moves:
            f_int = _to_int_folio(
                mv.l10n_latam_document_number if 'l10n_latam_document_number' in mv._fields else mv.name
            )
            if f_int:
                odoo_by_folio[f_int] = mv

            if mv.state == 'draft' or not f_int:
                add(
                    'tax_sii', 'high', 'DRAFT_BOLETA_NO_FOLIO',
                    f"Boleta sin folio / borrador ({mv.partner_id.name})",
                    f"Documento en estado '{mv.state}' del {mv.invoice_date} sin número de folio SII (ref: {mv.ref or 'N/A'}).",
                    "Validar y enviar al SII si el cobro es real, o eliminar el borrador para no ensuciar la cartera.",
                    'account.move', mv.id, mv.name or '/', mv.amount_total,
                )
                continue

            if mv.move_type == 'out_invoice' and mv.ref and mv.payment_reference:
                key = (mv.partner_id.id, mv.ref.strip(), mv.payment_reference.strip(), round(mv.amount_total))
                by_key[key].append((f_int, mv))

            jname = (mv.journal_id.name or '').lower()
            if 'mp' in jname and mv.state == 'posted' and mv.payment_state == 'not_paid':
                mp_info = mp_point_by_folio.get(f_int)
                hint = (
                    f"Coincide con MP Point ID pago {mp_info.get('ID de pago')} ({mp_info.get('Medio Pago')})."
                    if mp_info else "Conciliar contra cartola / pago recibido en diario Mercado Pago."
                )
                add(
                    'mp_billing', 'medium', 'BOLETA_UNRECONCILED',
                    f"Boleta MP sin conciliar ({mv.name})",
                    f"Boleta {mv.name} ({mv.partner_id.name}, {mv.invoice_date}) por ${mv.amount_total:,.0f} CLP sigue en estado 'No pagada'.",
                    hint,
                    'account.move', mv.id, mv.name, mv.amount_total,
                )

            if 'mp' in jname and 'x_studio_numero_de_operacion' in mv._fields and not mv.x_studio_numero_de_operacion:
                mp_op = ''
                if f_int in mp_point_by_folio:
                    mp_op = mp_point_by_folio[f_int].get('ID de pago', '')
                elif mv.ref:
                    sub = self.env['sale.order'].search([
                        '|', ('name', '=', mv.ref), ('x_bo_order_code', '=', mv.ref)
                    ], limit=1)
                    if sub and getattr(sub, 'x_bo_mp_operation_id', False):
                        mp_op = sub.x_bo_mp_operation_id
                add(
                    'mp_billing', 'low' if not mp_op else 'medium', 'MISSING_MP_OP_ID',
                    f"Sin N° Operación MP ({mv.name})",
                    f"La boleta {mv.name} en diario '{mv.journal_id.name}' no tiene registrado el N° de operación de Mercado Pago.",
                    f"Completar x_studio_numero_de_operacion con '{mp_op}'." if mp_op else "Vincular manualmente el ID de operación desde Mercado Pago.",
                    'account.move', mv.id, mv.name, 0.0,
                    can_auto_fix=bool(mp_op),
                    fix_payload=mp_op,
                )

        for _, items in by_key.items():
            if len(items) > 1:
                items.sort(key=lambda x: x[0])
                orig_f, _ = items[0]
                for dup_f, dup_mv in items[1:]:
                    in_sii = (dup_f in sii_by_folio) if sii_by_folio else True
                    action_txt = (
                        f"Emitir Nota de Crédito Electrónica (tipo 61) en el SII por folio {dup_f} (${dup_mv.amount_total:,.0f} CLP) — duplicado de folio {orig_f}."
                        if in_sii
                        else f"Anular/cancelar folio {dup_f} directamente en Odoo (no figura en RCV SII)."
                    )
                    add(
                        'tax_sii', 'critical', 'DUP_BOLETA_SII',
                        f"Boleta duplicada: Folio {dup_f} (copia de {orig_f})",
                        f"{dup_mv.partner_id.name} tiene emisión duplicada con misma ref '{dup_mv.ref}' y payment_ref '{dup_mv.payment_reference}' por ${dup_mv.amount_total:,.0f} CLP.",
                        action_txt,
                        'account.move', dup_mv.id, dup_mv.name, dup_mv.amount_total,
                    )

        if sii_by_folio:
            for f_int, row in sii_by_folio.items():
                if f_int not in odoo_by_folio:
                    amt = float(row.get('Monto Total') or 0.0)
                    add(
                        'tax_sii', 'critical', 'SII_MISSING_IN_ODOO',
                        f"Folio SII {f_int} ausente en Odoo",
                        f"El folio {f_int} ({row.get('Fecha Docto')}, RUT {row.get('RUT Receptor')}) por ${amt:,.0f} CLP figura en RCV SII pero no existe en Odoo.",
                        "Importar o registrar la boleta en Odoo para cuadrar el libro de ventas con el SII.",
                        amount=amt,
                    )
            for f_int, mv in odoo_by_folio.items():
                if mv.state == 'posted' and f_int not in sii_by_folio:
                    add(
                        'tax_sii', 'high', 'ODOO_MISSING_IN_SII',
                        f"Folio Odoo {f_int} no figura en RCV SII",
                        f"La boleta {mv.name} ({mv.partner_id.name}, {mv.invoice_date}) por ${mv.amount_total:,.0f} CLP está publicada en Odoo pero ausente en el RCV del SII.",
                        "Verificar envío al SII o anular en Odoo si el documento nunca fue emitido tributariamente.",
                        'account.move', mv.id, mv.name, mv.amount_total,
                    )

    # -------------------------------------------------------------------------
    # 2. AUDITORÍA SUSCRIPCIONES ODOO vs. MERCADO PAGO (Suscriptores.csv)
    # -------------------------------------------------------------------------
    def _audit_mp_subscriptions(self, add):
        SaleOrder = self.env['sale.order']
        active_odoo_subs = SaleOrder.search([
            ('is_subscription', '=', True),
            ('subscription_state', '=', '3_progress'),
            ('state', '=', 'sale'),
        ])

        mp_rows = _decode_uploaded_csv(self.mp_subs_file, self.mp_subs_filename)
        if not mp_rows:
            return

        mp_active_refs = set()
        mp_active_count = 0
        for r in mp_rows:
            reason = (r.get('reason') or '').lower()
            if any(tok in reason for tok in ('prueba', 'acid', 'test')):
                continue
            status = (r.get('status') or '').lower()
            billing = (r.get('billing_status') or '').lower()
            ext_ref = (r.get('external_reference') or '').strip()
            mp_id = (r.get('id') or '').strip()

            if status == 'authorized' and billing == 'up_to_date':
                mp_active_count += 1
                if ext_ref:
                    mp_active_refs.add(ext_ref)
                if mp_id:
                    mp_active_refs.add(mp_id)
            elif status == 'authorized' and billing == 'ended':
                sub = SaleOrder._find_oulaplan_contract(bo_sub_id=ext_ref, mp_op_id=mp_id, mp_ext_ref=ext_ref)
                if sub and sub.subscription_state == '3_progress':
                    add(
                        'mp_billing', 'high', 'MP_SUB_ENDED_STILL_ACTIVE',
                        f"Suscripción MP finalizada (ended) pero activa en Odoo ({sub.name})",
                        f"Preapproval MP {mp_id} ({sub.partner_id.name}) figura 'ended' en Mercado Pago, pero el contrato {sub.name} sigue 'En progreso' en Odoo.",
                        "Verificar renovación en nuevo preapproval o pasar el contrato en Odoo a En pausa / Cancelado.",
                        'sale.order', sub.id, sub.name, sub.recurring_monthly or sub.amount_untaxed,
                    )

        for sub in active_odoo_subs:
            tokens = {
                getattr(sub, 'x_bo_order_code', '') or '',
                getattr(sub, 'x_bo_subscription_id', '') or '',
                getattr(sub, 'x_bo_mp_operation_id', '') or '',
                getattr(sub, 'x_bo_mp_external_ref', '') or '',
                getattr(sub, 'x_studio_bo_order_code', '') or '',
                getattr(sub, 'x_studio_referencia_externa_mercado_pago', '') or '',
            }
            tokens.discard('')
            if not tokens.intersection(mp_active_refs):
                add(
                    'mp_billing', 'medium', 'SUB_BO_VS_MP_GAP',
                    f"Contrato activo sin cobro automático en MP ({sub.name})",
                    f"{sub.partner_id.name} ({sub.name}) está 'En progreso' en Odoo pero no coincide con ninguno de los {mp_active_count} preapprovals activos (up_to_date) en Mercado Pago.",
                    "Confirmar si paga por transferencia/efectivo en cartola bancaria o regularizar estado de la suscripción.",
                    'sale.order', sub.id, sub.name, sub.recurring_monthly or sub.amount_untaxed,
                )

    # -------------------------------------------------------------------------
    # 3. AUDITORÍA OPERACIONES DE ALQUILER & VÍNCULO BO
    # -------------------------------------------------------------------------
    def _audit_rental_operations(self, add):
        SaleOrder = self.env['sale.order']
        ProductTmpl = self.env['product.template']
        avail_locs, _ = ProductTmpl._get_bo_rental_locations()
        Quant = self.env['stock.quant']

        rental_orders = SaleOrder.search([
            ('is_rental_order', '=', True),
            ('state', 'in', ('sale', 'cancel')),
        ])

        for order in rental_orders:
            open_pks = order.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel'))

            if open_pks and (order.state == 'cancel' or order.rental_status == 'returned'):
                all_safe = (order.state == 'cancel')
                if not all_safe:
                    all_safe = all(
                        bool(Quant.search_count([
                            ('product_id', '=', l.product_id.id),
                            ('location_id', 'in', avail_locs.ids),
                            ('quantity', '>', 0),
                        ]))
                        for l in order.order_line.filtered(lambda x: x.product_id and x.product_id.type == 'consu')
                    )
                add(
                    'rental_ops', 'high', 'STALE_PICKING_RETURNED',
                    f"Traslados residuales abiertos en {order.name} ({order.rental_status or order.state})",
                    f"La orden {order.name} ({order.partner_id.name}) tiene {len(open_pks)} traslado(s) abiertos pese a estar '{order.rental_status or order.state}'.",
                    "Cancelar traslados residuales automáticamente (prendas ya en Showroom)." if all_safe else "Verificar ubicación física real de la prenda antes de cancelar los traslados.",
                    'sale.order', order.id, order.name, 0.0,
                    can_auto_fix=all_safe,
                )

            if order.state == 'sale':
                done_out = order.picking_ids.filtered(
                    lambda p: p.state == 'done'
                    and 'alquileres' in (p.location_dest_id.complete_name or '').lower()
                )
                delivered_pids = set(done_out.mapped('move_ids.product_id').ids)
                bad_lines = order.order_line.filtered(
                    lambda l: l.is_rental and l.product_id
                    and l.qty_delivered < l.product_uom_qty
                    and (l.qty_returned > 0 or l.product_id.id in delivered_pids)
                )
                if bad_lines:
                    add(
                        'rental_ops', 'medium', 'DELIVERED_QTY_MISMATCH',
                        f"Campo 'Entregado' desfasado en {order.name}",
                        f"{len(bad_lines)} línea(s) de {order.name} ({order.partner_id.name}) tienen despacho validado o 'Devuelto > 0', pero 'Entregado = 0'.",
                        "Sincronizar automáticamente qty_delivered en las líneas afectadas.",
                        'sale.order', order.id, order.name, 0.0,
                        can_auto_fix=True,
                    )

            # Arriendo activo en BO cuya prenda está en ubicación DISPONIBLE y SIN reserva.
            # Es tomable por otra orden pese a estar comprometida -> riesgo de doble reserva.
            # (La prenda reservada en Showroom antes del despacho es legítima y NO se marca.)
            if getattr(order, 'bo_rental_state', False) == 'active':
                ghost_lines = []
                for l in order.order_line.filtered(
                    lambda x: x.product_id and x.product_id.type == 'consu'
                ):
                    q = Quant.search([
                        ('product_id', '=', l.product_id.id),
                        ('location_id', 'in', avail_locs.ids),
                        ('quantity', '>', 0),
                        ('reserved_quantity', '=', 0),
                    ], limit=1)
                    if q:
                        ghost_lines.append((l, q))
                if ghost_lines:
                    names = ", ".join(
                        (l.product_id.default_code or l.product_id.name) for l, _ in ghost_lines
                    )
                    delivered_n = sum(1 for l, _ in ghost_lines if l.qty_delivered >= 1)
                    add(
                        'rental_ops', 'high', 'RENTAL_ACTIVE_UNRESERVED_AVAIL',
                        f"Prenda(s) de arriendo activo disponibles y sin reservar en {order.name}",
                        f"{len(ghost_lines)} prenda(s) del arriendo activo {order.name} "
                        f"({order.partner_id.name}) están en ubicación de stock DISPONIBLE y sin "
                        f"reserva ({delivered_n} ya entregada(s)): {names}. Odoo las muestra tomables "
                        f"por otra orden pese a estar comprometidas en un arriendo vigente.",
                        "Si la prenda está con la clienta, trasladarla a Alquiler TCN/BTL (o la "
                        "ubicación de proceso real); si sigue en Showroom, generar la reserva. No dejar "
                        "prendas de arriendos activos como stock disponible.",
                        'sale.order', order.id, order.name, 0.0,
                        can_auto_fix=False,
                    )

            if 'bo_sync_status' in order._fields and order.bo_sync_status == 'manual_review':
                add(
                    'bo_sync', 'high', 'BO_ORDER_CONFLICT',
                    f"Conflicto pedido–arriendo BO en {order.name}",
                    f"El pedido BO {getattr(order, 'x_bo_order_code', '') or 'N/A'} tiene estado de vínculo 'conflict' con su arriendo asociado ({getattr(order, 'x_bo_rental_id', '') or 'N/A'}).",
                    "Revisar en BackOffice cuál estado prevalece (arriendo vs. pedido) y regularizar en Odoo.",
                    'sale.order', order.id, order.name,
                )

    # -------------------------------------------------------------------------
    # 4. AUDITORÍA DE INVENTARIO FÍSICO Y CATÁLOGO BO (1 prenda = 1 unidad física)
    # -------------------------------------------------------------------------
    def _audit_inventory_health(self, add):
        ProductTmpl = self.env['product.template']
        avail_locs, reserved_locs = ProductTmpl._get_bo_rental_locations()
        fleet_locs = avail_locs | reserved_locs
        Quant = self.env['stock.quant']

        garments = ProductTmpl.search([('active', '=', True), ('rent_ok', '=', True), ('type', '=', 'consu')])
        for tmpl in garments:
            prod = tmpl.product_variant_id
            if not prod:
                continue

            if not tmpl.default_code:
                add(
                    'inventory', 'medium', 'PROD_NO_DEFAULT_CODE',
                    f"Prenda activa sin referencia interna ({tmpl.name})",
                    f"El producto '{tmpl.name}' (stock={tmpl.qty_available:g}) no tiene Referencia Interna (default_code).",
                    "Asignar código unitario (-00001) o archivar si es un borrador huérfano.",
                    'product.template', tmpl.id, tmpl.name,
                )
            elif (
                tmpl.qty_available >= 1
                and not getattr(tmpl, 'x_studio_id_bo_variante', False)
                and not getattr(tmpl, 'x_studio_id_bo_prenda', False)
                and (tmpl.default_code or '').upper() != 'OULABAGRENT'
            ):
                add(
                    'bo_sync', 'medium', 'PROD_MISSING_IN_BO',
                    f"Prenda con stock en Odoo ausente en BO ({tmpl.default_code})",
                    f"{tmpl.name} ({tmpl.default_code}) tiene stock físico {tmpl.qty_available:g} en Odoo pero no tiene ID de prenda/variante vinculado en el BackOffice.",
                    "Evaluar publicación en BO (o sincronizar inventory-*.csv si ya existe con otro SKU).",
                    'product.template', tmpl.id, tmpl.default_code,
                )

            quants = Quant.search([
                ('product_id', '=', prod.id),
                ('location_id', 'in', fleet_locs.ids),
                ('quantity', '>', 0),
            ])
            total_qty = sum(quants.mapped('quantity'))
            if total_qty > 1.0 and (tmpl.default_code or '').upper() != 'OULABAGRENT':
                add(
                    'inventory', 'high', 'INV_QTY_GT_ONE',
                    f"Prenda unitaria con stock > 1 ({tmpl.default_code or tmpl.name})",
                    f"La unidad {tmpl.default_code or tmpl.name} registra cantidad física {total_qty:g} en ubicaciones de arriendo (debe ser exactamente 1).",
                    "Revisar ubicaciones en Inventario y corregir duplicidad de quant (o separar en unidad -00002).",
                    'product.template', tmpl.id, tmpl.default_code or tmpl.name,
                )

    @api.model
    def cron_run_daily_system_audit(self):
        today = fields.Date.context_today(self)
        audit = self.create({
            'name': f"Auditoría Automática {today.strftime('%Y-%m-%d')}",
            'period_start': today.replace(day=1),
            'period_end': today,
        })
        audit.action_run_audit()
        return audit


class OulalabSystemAuditLine(models.Model):
    _name = 'oulalab.system.audit.line'
    _description = 'Hallazgo de Auditoría Cross-Sistema'
    _order = 'severity asc, amount_impact desc, id asc'

    audit_id = fields.Many2one('oulalab.system.audit', string='Auditoría', required=True, ondelete='cascade')
    category = fields.Selection(
        [
            ('tax_sii', 'Tributario / SII'),
            ('mp_billing', 'Mercado Pago / Cobros'),
            ('rental_ops', 'Operaciones Alquiler'),
            ('bo_sync', 'Vínculo BO'),
            ('inventory', 'Inventario Físico'),
        ],
        string='Categoría',
        required=True,
    )
    severity = fields.Selection(
        [
            ('critical', 'Crítico'),
            ('high', 'Alto'),
            ('medium', 'Medio'),
            ('low', 'Bajo'),
        ],
        string='Severidad',
        required=True,
    )
    code = fields.Char(string='Código', required=True)
    name = fields.Char(string='Hallazgo', required=True)
    description = fields.Text(string='Detalle')
    recommended_action = fields.Text(string='Acción Recomendada')
    res_model = fields.Char(string='Modelo')
    res_id = fields.Integer(string='ID Registro')
    record_ref = fields.Char(string='Registro')
    amount_impact = fields.Float(string='Impacto (CLP)')
    can_auto_fix = fields.Boolean(string='Auto-Corregible', default=False)
    fix_payload = fields.Char(string='Dato Corrección')
    state = fields.Selection(
        [
            ('open', 'Pendiente'),
            ('in_review', 'En Revisión'),
            ('resolved', 'Resuelto'),
            ('ignored', 'Omitido'),
        ],
        string='Estado',
        default='open',
        required=True,
    )

    def action_open_record(self):
        self.ensure_one()
        if not self.res_model or not self.res_id:
            raise UserError('Este hallazgo no tiene un registro específico vinculado en Odoo.')
        return {
            'type': 'ir.actions.act_window',
            'res_model': self.res_model,
            'res_id': self.res_id,
            'view_mode': 'form',
            'target': 'current',
        }

    def action_auto_fix(self):
        for line in self:
            if not line.can_auto_fix or line.state == 'resolved':
                continue
            if line.code == 'STALE_PICKING_RETURNED' and line.res_model == 'sale.order' and line.res_id:
                order = self.env['sale.order'].browse(line.res_id)
                open_pks = order.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel'))
                if open_pks:
                    open_pks.action_cancel()
                line.state = 'resolved'
            elif line.code == 'DELIVERED_QTY_MISMATCH' and line.res_model == 'sale.order' and line.res_id:
                order = self.env['sale.order'].browse(line.res_id)
                order._sync_rental_delivered_quantities()
                line.state = 'resolved'
            elif line.code == 'MISSING_MP_OP_ID' and line.res_model == 'account.move' and line.res_id and line.fix_payload:
                mv = self.env['account.move'].browse(line.res_id)
                if 'x_studio_numero_de_operacion' in mv._fields:
                    mv.write({'x_studio_numero_de_operacion': line.fix_payload})
                line.state = 'resolved'

    def action_mark_resolved(self):
        self.write({'state': 'resolved'})

    def action_mark_ignored(self):
        self.write({'state': 'ignored'})
