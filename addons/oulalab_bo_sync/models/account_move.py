from datetime import datetime, timedelta
import re
from markupsafe import Markup
from odoo import api, fields, models


def _clean_rut(rut_str):
    if not rut_str:
        return ''
    s = re.sub(r'[^0-9kK]', '', str(rut_str)).upper()
    if len(s) < 2:
        return ''
    return f"{s[:-1]}-{s[-1]}"


def _parse_tax_date(raw_str):
    if not raw_str:
        return False
    s = str(raw_str).strip()
    if not s or s.lower() == 'nan':
        return False
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d/%m/%Y %H:%M:%S', '%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S'):
        try:
            return datetime.strptime(s[:19], fmt).date()
        except ValueError:
            continue
    return False


def _to_float(val):
    if val is None:
        return 0.0
    s = str(val).strip()
    if not s or s.lower() == 'nan':
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _extract_doc_type_code(raw_tipo):
    s = str(raw_tipo or '').strip()
    if not s:
        return 39
    m = re.search(r'\((\d+)\)', s)
    if m:
        return int(m.group(1))
    digits = re.sub(r'\D', '', s)
    if digits in ('33', '34', '39', '41', '56', '61'):
        return int(digits)
    sl = s.lower()
    if 'nota de crédito' in sl or 'nota de credito' in sl or 'n/c' in sl:
        return 61
    if 'nota de débito' in sl or 'nota de debito' in sl:
        return 56
    if 'factura' in sl:
        return 33
    return 39


class AccountMove(models.Model):
    _inherit = 'account.move'

    x_bo_sii_status = fields.Selection(
        [
            ('pending', 'No Verificado'),
            ('matched_sii', 'Informado y Cuadrado en SII'),
            ('amount_mismatch', 'Diferencia Monto / RUT vs SII'),
            ('not_in_sii', 'No Informado en SII'),
        ],
        string='Estado Validación SII',
        default='pending',
        readonly=True,
        copy=False,
    )
    x_bo_mp_tax_status = fields.Char(string='Estado Facturador MP', readonly=True, copy=False)
    x_bo_mp_payment_id = fields.Char(string='ID Pago MP (DTE)', index=True, readonly=True, copy=False)
    x_bo_mp_device_id = fields.Char(string='ID Dispositivo POS MP', readonly=True, copy=False)
    x_bo_tax_last_sync_at = fields.Datetime(string='Última Validación SII / MP', readonly=True, copy=False)

    # --- Trazabilidad del cobro de suscripción que originó la factura ---
    # x_bo_subscription_id: el ID del contrato de suscripción de Mercado Pago que generó
    #   el cobro mensual. Es por contrato, así que se propaga (computado, almacenado) desde
    #   el pedido de venta (contrato OULAPLAN) origen de la factura.
    # x_bo_mp_external_ref: la referencia del pago de Mercado Pago asociado a ESTA factura
    #   en particular (mapeado por periodo/fecha al pago del mes). Lo estampa la
    #   sincronización de pagos BO (sale.order.upsert_from_bo_payment), no es computado.
    x_bo_subscription_id = fields.Char(
        string='ID Contrato Suscripción MP',
        compute='_compute_x_bo_subscription_ref',
        store=True, readonly=True, index=True, copy=False,
        help='ID del contrato de suscripción de Mercado Pago (preapproval) que generó este '
             'cobro mensual. Se propaga desde el pedido de venta (contrato OULAPLAN) origen.',
    )
    x_bo_mp_external_ref = fields.Char(
        string='Referencia Pago MP (Factura)',
        index=True, readonly=True, copy=False,
        help='Referencia externa del pago de Mercado Pago asociado a esta factura en '
             'particular (mapeado por periodo/fecha al pago del mes). La estampa la '
             'sincronización de pagos BO.',
    )

    @api.depends('line_ids.sale_line_ids.order_id.x_bo_subscription_id')
    def _compute_x_bo_subscription_ref(self):
        for move in self:
            order = move.line_ids.sale_line_ids.order_id[:1]
            move.x_bo_subscription_id = (order.x_bo_subscription_id or False) if order else False

    @api.model
    def _normalize_folio_str(self, raw_folio):
        s = str(raw_folio or '').strip()
        if s.endswith('.0'):
            s = s[:-2]
        digits = re.sub(r'\D', '', s)
        if not digits:
            return '', 0
        folio_int = int(digits)
        return f"{folio_int:06d}", folio_int

    @api.model
    def _find_partner_by_rut_or_name(self, rut_clean, receptor_name=''):
        Partner = self.env['res.partner']
        if rut_clean and rut_clean != '66666666-6':
            compact = rut_clean.replace('-', '')
            partner = Partner.search([
                '|', '|',
                ('vat', '=ilike', rut_clean),
                ('vat', '=ilike', f'CL{compact}'),
                ('vat', '=ilike', compact),
            ], limit=1)
            if partner:
                return partner
        if receptor_name:
            partner = Partner._find_bo_partner(name=receptor_name)
            if partner:
                return partner
        if rut_clean == '66666666-6':
            return Partner.search([('name', '=ilike', 'Consumidor Final Anónimo')], limit=1)
        return Partner.browse()

    @api.model
    def _find_existing_tax_move(self, doc_type_code, folio_str, folio_int, partner=None, inv_date=None, total_amt=0.0):
        prefix_map = {39: 'BEL', 33: 'FAC', 61: 'N/C', 56: 'N/D', 41: 'BEX'}
        prefix = prefix_map.get(doc_type_code, 'BEL')
        doc_type = self.env['l10n_latam.document.type'].search([
            ('code', '=', str(doc_type_code)),
            ('country_id.code', '=', 'CL'),
        ], limit=1)

        if folio_int > 0:
            padded_10 = f"{folio_int:010d}"
            dom = [
                ('move_type', 'in', ('out_invoice', 'out_refund')),
                '|', '|', '|', '|', '|',
                ('name', '=ilike', f"{prefix} {padded_10}"),
                ('name', '=ilike', f"{prefix} {folio_str}"),
                ('name', '=ilike', f"{prefix} {folio_int}"),
                ('name', 'ilike', folio_str),
                ('payment_reference', '=', str(folio_int)),
                ('ref', 'ilike', str(folio_int)),
            ]
            if doc_type and 'l10n_latam_document_type_id' in self._fields:
                typed_dom = [('l10n_latam_document_type_id', '=', doc_type.id)] + dom
                candidates = self.search(typed_dom, order='id desc', limit=25)
            else:
                candidates = self.search(dom, order='id desc', limit=25)

            for cand in candidates:
                cand_doc_num = getattr(cand, 'l10n_latam_document_number', False) or ''
                cand_digits = re.sub(r'\D', '', str(cand_doc_num or (cand.name or '').split('/')[-1]))
                if cand_digits and int(cand_digits) == folio_int:
                    return cand

        # Buscar borrador sin folio ('/' o vacío) para mismo cliente, fecha cercana y monto total coincidente
        if partner and inv_date and total_amt > 0:
            win_start = inv_date - timedelta(days=3)
            win_end = inv_date + timedelta(days=3)
            draft_dom = [
                ('move_type', 'in', ('out_invoice', 'out_refund')),
                ('partner_id', '=', partner.id),
                ('invoice_date', '>=', win_start),
                ('invoice_date', '<=', win_end),
                ('state', '=', 'draft'),
            ]
            if doc_type and 'l10n_latam_document_type_id' in self._fields:
                draft_dom.append(('l10n_latam_document_type_id', '=', doc_type.id))
            drafts = self.search(draft_dom, order='id desc', limit=5)
            for d in drafts:
                if abs((d.amount_total or 0.0) - total_amt) <= 5.0:
                    return d
        return self.browse()

    @api.model
    def _select_tax_journal(self, doc_type_code, is_mp_source=False, has_rut=True):
        Journal = self.env['account.journal']
        if doc_type_code == 33:
            j = Journal.search([('type', '=', 'sale'), ('name', 'ilike', 'Factura de Venta')], limit=1)
            if j:
                return j
        if doc_type_code == 39 and is_mp_source:
            target_name = 'Boleta Electronica de Venta MP c/r' if has_rut else 'Boleta Electronica de Venta MP s/r'
            j = Journal.search([('type', '=', 'sale'), ('name', '=ilike', target_name)], limit=1)
            if j:
                return j
        j = Journal.search([('type', '=', 'sale'), ('name', 'ilike', 'Boleta Electronica de Venta')], limit=1)
        return j or Journal.search([('type', '=', 'sale')], limit=1)

    @api.model
    def upsert_from_sii_rcv_row(self, row, dry_run=False):
        doc_type_code = _extract_doc_type_code(row.get('Tipo Doc'))
        rut_clean = _clean_rut(row.get('RUT Receptor'))
        inv_date = _parse_tax_date(row.get('Fecha Docto'))
        folio_str, folio_int = self._normalize_folio_str(row.get('Folio'))
        net_amt = _to_float(row.get('Monto Neto'))
        iva_amt = _to_float(row.get('Monto IVA'))
        exempt_amt = _to_float(row.get('Monto Exento'))
        total_amt = _to_float(row.get('Monto Total'))

        if not folio_int:
            return 'skipped', self.browse(), 'Fila RCV SII sin número de folio válido.'

        partner = self._find_partner_by_rut_or_name(rut_clean)
        existing = self._find_existing_tax_move(
            doc_type_code=doc_type_code,
            folio_str=folio_str,
            folio_int=folio_int,
            partner=partner,
            inv_date=inv_date,
            total_amt=total_amt,
        )

        is_mp_folio = (15000 <= folio_int <= 19999)
        has_rut = bool(rut_clean and rut_clean != '66666666-6')

        if existing:
            diff_amt = abs((existing.amount_total or 0.0) - total_amt)
            sii_status = 'matched_sii' if diff_amt <= 5.0 else 'amount_mismatch'
            vals = {
                'x_bo_sii_status': sii_status,
                'x_bo_tax_last_sync_at': fields.Datetime.now(),
            }
            if 'l10n_cl_dte_status' in existing._fields and not existing.l10n_cl_dte_status:
                vals['l10n_cl_dte_status'] = 'accepted'
            if not getattr(existing, 'l10n_latam_document_number', False) and folio_str:
                vals['l10n_latam_document_number'] = folio_str

            if not dry_run:
                existing.write(vals)
                badge = '#198754' if sii_status == 'matched_sii' else '#dc3545'
                existing.message_post(
                    body=Markup(
                        f"<div style='border-left: 4px solid {badge}; padding-left: 10px;'>"
                        f"<b>Validación RCV SII — Tipo {doc_type_code} Folio {folio_str}</b><br/>"
                        f"Estado: <b>{sii_status}</b> | RUT SII: <code>{rut_clean or 'N/A'}</code> | Fecha SII: {inv_date}<br/>"
                        f"Neto SII: <b>${net_amt:,.0f}</b> | IVA SII: <b>${iva_amt:,.0f}</b> | Total SII: <b>${total_amt:,.0f} CLP</b> "
                        f"(Total Odoo: ${existing.amount_total:,.0f} CLP)"
                        f"</div>"
                    )
                )
            return 'updated', existing, (
                f"SII ({doc_type_code}) Folio {folio_str} -> {existing.name or existing.id} "
                f"[Total SII: ${total_amt:,.0f} vs Odoo: ${existing.amount_total:,.0f}]"
            )

        # Crear documento faltante en Odoo (en borrador para revisión contable segura)
        if not partner and not dry_run:
            partner = self.env['res.partner'].create({
                'name': f"Cliente RUT {rut_clean}" if has_rut else 'Consumidor Final Anónimo',
                'vat': rut_clean if has_rut else False,
                'company_type': 'person',
            })

        journal = self._select_tax_journal(doc_type_code, is_mp_source=is_mp_folio, has_rut=has_rut)
        doc_type = self.env['l10n_latam.document.type'].search([
            ('code', '=', str(doc_type_code)),
            ('country_id.code', '=', 'CL'),
        ], limit=1)
        move_type = 'out_refund' if doc_type_code == 61 else 'out_invoice'
        tax_19 = self.env['account.tax'].search([
            ('type_tax_use', '=', 'sale'),
            ('amount', '=', 19.0),
        ], limit=1)

        line_price = net_amt if net_amt > 0 else (round(total_amt / 1.19, 2) if iva_amt > 0 else total_amt)
        line_vals = {
            'name': f"Documento SII Tipo {doc_type_code} Folio {folio_str}",
            'quantity': 1.0,
            'price_unit': line_price,
        }
        if iva_amt > 0 and tax_19:
            line_vals['tax_ids'] = [(6, 0, [tax_19.id])]
        elif exempt_amt > 0:
            line_vals['tax_ids'] = [(5, 0, 0)]

        create_vals = {
            'move_type': move_type,
            'partner_id': partner.id if partner else False,
            'journal_id': journal.id if journal else False,
            'invoice_date': inv_date or fields.Date.context_today(self),
            'l10n_latam_document_number': folio_str,
            'x_bo_sii_status': 'matched_sii',
            'x_bo_tax_last_sync_at': fields.Datetime.now(),
            'invoice_line_ids': [(0, 0, line_vals)],
        }
        if doc_type and 'l10n_latam_document_type_id' in self._fields:
            create_vals['l10n_latam_document_type_id'] = doc_type.id

        if not dry_run:
            created_move = self.create(create_vals)
            created_move.message_post(
                body=Markup(
                    f"<b>Creado desde RCV SII (Tipo {doc_type_code} Folio {folio_str})</b><br/>"
                    f"RUT Receptor: <code>{rut_clean or 'N/A'}</code> | Total SII: <b>${total_amt:,.0f} CLP</b>"
                )
            )
            return 'created', created_move, f"Nuevo documento SII creado en borrador ({folio_str} - ${total_amt:,.0f} CLP)"

        return 'created', self.browse(), f"Folio SII {folio_str} (Tipo {doc_type_code}, ${total_amt:,.0f} CLP) no existe en Odoo: se creará."

    @api.model
    def upsert_from_mp_tax_row(self, row, dry_run=False):
        folio_str, folio_int = self._normalize_folio_str(row.get('Folio'))
        rut_clean = _clean_rut(row.get('RUT Receptor'))
        receptor_name = str(row.get('Nombre Receptor') or '').strip()
        if receptor_name.lower() == 'nan':
            receptor_name = ''
        inv_date = _parse_tax_date(row.get('Fecha'))
        doc_type_code = _extract_doc_type_code(row.get('Tipo'))
        net_amt = _to_float(row.get('Monto Neto'))
        iva_amt = _to_float(row.get('Monto IVA'))
        exempt_amt = _to_float(row.get('Monto Exento'))
        total_amt = _to_float(row.get('Monto Total') or row.get('Total'))
        origen = str(row.get('Origen') or '').strip()
        medio_pago = str(row.get('Medio Pago') or '').strip()
        estado_mp = str(row.get('Estado') or '').strip()
        enviado_sii = str(row.get('Enviado SII') or '').strip().upper()
        mp_pay_id = str(row.get('ID de pago') or '').strip()
        mp_device_id = str(row.get('ID de dispositivo') or '').strip()
        if mp_pay_id.endswith('.0'):
            mp_pay_id = mp_pay_id[:-2]

        if not folio_int:
            return 'skipped', self.browse(), 'Fila de Facturador/POS Mercado Pago sin Folio.'

        has_rut = bool(rut_clean and rut_clean != '66666666-6')
        partner = self._find_partner_by_rut_or_name(rut_clean, receptor_name=receptor_name)
        existing = self._find_existing_tax_move(
            doc_type_code=doc_type_code,
            folio_str=folio_str,
            folio_int=folio_int,
            partner=partner,
            inv_date=inv_date,
            total_amt=total_amt,
        )

        mp_status_label = estado_mp or (f"Enviado SII: {enviado_sii}" if enviado_sii else 'Emitido MP')
        if existing:
            vals = {
                'x_bo_mp_tax_status': mp_status_label,
                'x_bo_tax_last_sync_at': fields.Datetime.now(),
            }
            if enviado_sii == 'NO':
                vals['x_bo_sii_status'] = 'not_in_sii'
            if mp_pay_id:
                vals['x_bo_mp_payment_id'] = mp_pay_id
                if 'x_studio_numero_de_operacion' in existing._fields and not existing.x_studio_numero_de_operacion:
                    vals['x_studio_numero_de_operacion'] = mp_pay_id
            if mp_device_id:
                vals['x_bo_mp_device_id'] = mp_device_id

            if not dry_run:
                existing.write(vals)
                warn_sii = " | <b style='color:#dc3545;'>NO ENVIADO AL SII</b>" if enviado_sii == 'NO' else ''
                existing.message_post(
                    body=Markup(
                        f"<b>Sincronización Facturador/POS Mercado Pago — Folio {folio_str}</b><br/>"
                        f"Origen: {origen or 'POS MP'} | Medio: {medio_pago} | Estado: <b>{mp_status_label}</b>{warn_sii}<br/>"
                        f"Total MP: <b>${total_amt:,.0f} CLP</b> | ID Pago MP: <code>{mp_pay_id or 'N/A'}</code>"
                    )
                )
            return 'updated', existing, (
                f"MP Folio {folio_str} -> {existing.name or existing.id} "
                f"(${total_amt:,.0f} CLP | SII={enviado_sii or 'EMITIDA'})"
            )

        if not partner and not dry_run:
            partner = self.env['res.partner'].create({
                'name': receptor_name or (f"Cliente RUT {rut_clean}" if has_rut else 'Consumidor Final Anónimo'),
                'vat': rut_clean if has_rut else False,
                'company_type': 'person',
            })

        journal = self._select_tax_journal(doc_type_code, is_mp_source=True, has_rut=has_rut)
        doc_type = self.env['l10n_latam.document.type'].search([
            ('code', '=', str(doc_type_code)),
            ('country_id.code', '=', 'CL'),
        ], limit=1)
        move_type = 'out_refund' if doc_type_code == 61 else 'out_invoice'
        tax_19 = self.env['account.tax'].search([
            ('type_tax_use', '=', 'sale'),
            ('amount', '=', 19.0),
        ], limit=1)

        line_price = net_amt if net_amt > 0 else (round(total_amt / 1.19, 2) if iva_amt > 0 else total_amt)
        line_vals = {
            'name': f"Boleta MP Folio {folio_str} ({origen or 'POS'})",
            'quantity': 1.0,
            'price_unit': line_price,
        }
        if iva_amt > 0 and tax_19:
            line_vals['tax_ids'] = [(6, 0, [tax_19.id])]
        elif exempt_amt > 0:
            line_vals['tax_ids'] = [(5, 0, 0)]

        create_vals = {
            'move_type': move_type,
            'partner_id': partner.id if partner else False,
            'journal_id': journal.id if journal else False,
            'invoice_date': inv_date or fields.Date.context_today(self),
            'l10n_latam_document_number': folio_str,
            'x_bo_sii_status': 'not_in_sii' if enviado_sii == 'NO' else 'pending',
            'x_bo_mp_tax_status': mp_status_label,
            'x_bo_mp_payment_id': mp_pay_id or False,
            'x_bo_mp_device_id': mp_device_id or False,
            'x_bo_tax_last_sync_at': fields.Datetime.now(),
            'invoice_line_ids': [(0, 0, line_vals)],
        }
        if doc_type and 'l10n_latam_document_type_id' in self._fields:
            create_vals['l10n_latam_document_type_id'] = doc_type.id

        if not dry_run:
            created_move = self.create(create_vals)
            return 'created', created_move, f"Nuevo documento MP creado en borrador ({folio_str} - ${total_amt:,.0f} CLP)"

        return 'created', self.browse(), f"Folio MP {folio_str} (${total_amt:,.0f} CLP) no existe en Odoo: se creará."
