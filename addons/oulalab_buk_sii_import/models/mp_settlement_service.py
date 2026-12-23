import html
import logging
import re
from datetime import datetime

from markupsafe import Markup

from odoo import api, fields, models, _

_logger = logging.getLogger(__name__)


class MpSettlementService(models.AbstractModel):
    _name = 'mp.settlement.service'
    _description = 'Servicio de Complemento de Pagos Mercado Pago (settlement_v2)'

    @api.model
    def parse_mp_date(self, val):
        if not val:
            return fields.Date.context_today(self)
        raw = str(val).strip()
        # Soporta YYYY-MM-DD o ISO 2026-12-06T22:37:24.000-03:00
        date_part = raw[:10]
        for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y'):
            try:
                return datetime.strptime(date_part, fmt).date()
            except ValueError:
                continue
        return fields.Date.context_today(self)

    @api.model
    def parse_float(self, val):
        if val is None or val == '':
            return 0.0
        if isinstance(val, (int, float)):
            return float(val)
        cleaned = str(val).strip().replace(',', '.')
        try:
            return float(cleaned)
        except ValueError:
            return 0.0

    @api.model
    def extract_metadata_field(self, metadata_str, key):
        """Extrae un valor de la columna METADATA de MP (que a veces viene con comillas escapadas o JSON parcial)."""
        if not metadata_str:
            return ''
        pattern = rf'{re.escape(key)}["\s]*:["\s]*([^",}}\]\s]+)'
        match = re.search(pattern, str(metadata_str))
        return match.group(1).strip() if match else ''

    @api.model
    def format_payment_method(self, method_type, method, installments=None):
        parts = [p for p in [method_type, method] if p]
        label = ' - '.join(parts)
        if installments and str(installments).isdigit() and int(installments) > 1:
            label = f'{label} ({installments} cuotas)'
        return label

    @api.model
    def find_matching_move(self, source_id, external_ref):
        """
        Busca un account.move existente en la compañía usando SOURCE_ID o EXTERNAL_REFERENCE
        en los campos de oulalab_bo_sync, Odoo Studio y referencias estándar.
        """
        Move = self.env['account.move']
        company_id = self.env.company.id
        source_str = str(source_id or '').strip()
        ext_str = str(external_ref or '').strip().strip('"')

        if source_str:
            or_clauses = []
            if 'x_bo_mp_payment_id' in Move._fields:
                or_clauses.append(('x_bo_mp_payment_id', '=', source_str))
            if 'x_studio_payment_id' in Move._fields:
                or_clauses.append(('x_studio_payment_id', '=', source_str))
            or_clauses.append(('payment_reference', 'ilike', source_str))
            or_clauses.append(('ref', 'ilike', source_str))

            domain = [('company_id', '=', company_id), ('state', '!=', 'cancel')]
            if len(or_clauses) > 1:
                domain += ['|'] * (len(or_clauses) - 1) + or_clauses
            else:
                domain += or_clauses
            move = Move.search(domain, limit=1)
            if move:
                return move

        if ext_str and ext_str.lower() not in ('venta presencial', '1234567890'):
            or_clauses = []
            if 'x_studio_referencia_adicional' in Move._fields:
                or_clauses.append(('x_studio_referencia_adicional', '=', ext_str))
            or_clauses.append(('invoice_origin', '=', ext_str))
            or_clauses.append(('ref', 'ilike', ext_str))

            domain = [('company_id', '=', company_id), ('state', '!=', 'cancel')]
            if len(or_clauses) > 1:
                domain += ['|'] * (len(or_clauses) - 1) + or_clauses
            else:
                domain += or_clauses
            move = Move.search(domain, limit=1)
            if move:
                return move

        return Move.browse()

    @api.model
    def enrich_move_payment_info(self, move, row_data, post_chatter_note=True):
        """Complementa los campos de información de pago en account.move sin sobrescribir datos previos."""
        if not move:
            return False

        Move = self.env['account.move']
        vals = {}

        source_id = row_data.get('source_id', '')
        ext_ref = row_data.get('external_ref', '')
        auth_code = row_data.get('auth_code', '')
        pos_id = row_data.get('pos_id', '')
        pos_name = row_data.get('pos_name', '')
        payment_method_label = row_data.get('payment_method_label', '')
        subscription_id = row_data.get('subscription_id', '')

        if 'x_bo_mp_payment_id' in Move._fields and source_id and not move.x_bo_mp_payment_id:
            vals['x_bo_mp_payment_id'] = source_id
        if 'x_bo_mp_device_id' in Move._fields and (pos_id or pos_name) and not move.x_bo_mp_device_id:
            vals['x_bo_mp_device_id'] = f'{pos_id} ({pos_name})'.strip(' ()') if pos_id else pos_name
        if 'x_studio_payment_id' in Move._fields and source_id and not move.x_studio_payment_id:
            vals['x_studio_payment_id'] = source_id
        if 'x_studio_medio_de_pago' in Move._fields and payment_method_label and not move.x_studio_medio_de_pago:
            vals['x_studio_medio_de_pago'] = payment_method_label
        if 'x_studio_numero_de_operacion' in Move._fields and (auth_code or source_id) and not move.x_studio_numero_de_operacion:
            vals['x_studio_numero_de_operacion'] = auth_code or source_id
        if 'x_studio_referencia_adicional' in Move._fields and ext_ref and not move.x_studio_referencia_adicional:
            vals['x_studio_referencia_adicional'] = ext_ref
        if 'x_studio_suscription_id' in Move._fields and subscription_id and not move.x_studio_suscription_id:
            vals['x_studio_suscription_id'] = subscription_id

        if vals:
            move.write(vals)

        tx_type = row_data.get('tx_type', '-')
        # Una nota por movimiento (pago + tipo): re-importar el mismo settlement, o el
        # de días siguientes que repite movimientos, no vuelve a escribir en el chatter.
        if post_chatter_note and not self._settlement_note_exists(move, source_id, tx_type):
            note = Markup(_(
                'Información de pago complementada desde Liquidación Mercado Pago (settlement_v2):<br/>'
                '• <b>ID Pago (SOURCE_ID):</b> %(source_id)s<br/>'
                '• <b>Tipo:</b> %(tx_type)s | <b>Medio:</b> %(method)s<br/>'
                '• <b>Monto Bruto:</b> %(gross).0f | <b>Comisión MP:</b> %(fee).0f | <b>Neto Liberado:</b> %(net).0f<br/>'
                '• <b>Fecha Liquidación:</b> %(settle_date)s | <b>Cód. Autorización:</b> %(auth)s'
            )) % {
                'source_id': source_id or '-',
                'tx_type': tx_type,
                'method': payment_method_label or '-',
                'gross': row_data.get('gross_amount', 0.0),
                'fee': row_data.get('fee_amount', 0.0),
                'net': row_data.get('real_amount', 0.0),
                'settle_date': row_data.get('settlement_date') or '-',
                'auth': auth_code or '-',
            }
            move.message_post(body=note, subtype_xmlid='mail.mt_note')

        return bool(vals)

    @api.model
    def _settlement_note_exists(self, move, source_id, tx_type):
        """True si el documento ya tiene la nota de este movimiento (mismo pago y tipo)."""
        if not source_id:
            return False
        notes = self.env['mail.message'].sudo().search([
            ('model', '=', move._name),
            ('res_id', '=', move.id),
            ('body', 'ilike', 'settlement_v2'),
            ('body', 'ilike', str(source_id)),
        ])
        # Las notas antiguas quedaron con el HTML escapado; se comparan sin escapar.
        tipo = re.compile(r'Tipo:\s*(?:</b>)?\s*' + re.escape(str(tx_type)) + r'\b')
        return any(tipo.search(html.unescape(str(note.body or ''))) for note in notes)

    @api.model
    def journal_cartola_summary(self, journal):
        """(cantidad, última fecha) de líneas de extracto del diario que no vienen del settlement.

        Las que crea este importador tienen unique_import_id 'MP-...' (campo de Enterprise)
        y una descripción 'MP <TIPO> #<id> ...' o 'Comisión Mercado Pago #<id> ...'; el
        resto es la cartola (estado de cuenta) cargada por otra vía.
        """
        StatementLine = self.env['account.bank.statement.line']
        fnames = ['date', 'payment_ref']
        if 'unique_import_id' in StatementLine._fields:
            fnames.append('unique_import_id')
        desde_settlement = re.compile(r'^(MP [A-Z_]+ #\d|Comisión Mercado Pago #\d)')

        def es_del_settlement(line):
            uid = str(line.get('unique_import_id') or '')
            if uid:
                return uid.startswith('MP-')
            return bool(desde_settlement.match(str(line.get('payment_ref') or '')))

        lines = StatementLine.search_read([('journal_id', '=', journal.id)], fnames)
        cartola = [line for line in lines if not es_del_settlement(line)]
        last = max((line['date'] for line in cartola), default=False)
        return len(cartola), last

    @api.model
    def find_settlement_partner(self, source_id, external_ref, subscription_id=None):
        """Detecta el contacto/empresa de una transacción MP desde la ORDEN DE VENTA
        (contrato) usando los identificadores MP, cuando no hay factura/boleta
        matcheada. Devuelve el res.partner o False.

        Orden de confianza:
          1) SOURCE_ID (id de pago MP) -> x_bo_mp_operation_id / numero de operacion.
          2) EXTERNAL_REFERENCE pelado (UUID checkout / ULID suscripcion de Medusa)
             -> x_bo_subscription_id (y fallback por nombre de orden para refs
             internas tipo OULAPLAN-.../LIQ...).
          3) preapproval_id del METADATA -> x_bo_mp_operation_id (donde lo guarda
             la rama de Suscriptores del sync).
        Todas las órdenes de una misma suscripción comparten el mismo partner, así
        que para detectar el contacto cualquiera sirve.
        """
        # active_test=False: un contrato archivado (p.ej. duplicado de suscripcion
        # consolidado) sigue teniendo el partner correcto, asi que debe resolver.
        Order = self.env['sale.order'].with_context(active_test=False)
        company_id = self.env.company.id
        source_str = str(source_id or '').strip()
        ext_str = str(external_ref or '').strip().strip('"')
        sub_str = str(subscription_id or '').strip()

        def _partner_from(clauses):
            clauses = [c for c in clauses if c]
            if not clauses:
                return False
            domain = [('company_id', '=', company_id)]
            if len(clauses) > 1:
                domain += ['|'] * (len(clauses) - 1) + clauses
            else:
                domain += clauses
            order = Order.search(domain, limit=1)
            return order.partner_id if order and order.partner_id else False

        if source_str:
            clauses = []
            for f in ('x_bo_mp_payment_id', 'x_bo_mp_operation_id',
                      'x_studio_payment_id', 'x_studio_numero_de_operacion'):
                if f in Order._fields:
                    clauses.append((f, '=', source_str))
            partner = _partner_from(clauses)
            if partner:
                return partner

        if ext_str and ext_str.lower() not in ('venta presencial', '1234567890'):
            # El settlement de MP trae EXTERNAL_REFERENCE PELADO (UUID de checkout o
            # ULID de suscripcion de Medusa), que en Odoo vive en x_bo_subscription_id.
            # Los campos *_external_ref guardan la forma prefijada
            # ('checkout:<uuid>:<ts>' / 'mp-recurring:<id>:<n>'), por eso tambien
            # extraemos el nucleo del id por si alguna fila viniera prefijada.
            ext_core = ext_str
            m = re.match(r'(?:checkout|mp-recurring|medusa:subscription_payment):([^:]+)', ext_str)
            if m:
                ext_core = m.group(1)
            # Algunas refs vienen como '<uuid>-<timestamp>' sin prefijo; el id de BO
            # es el uuid sin ese sufijo numerico.
            ext_core2 = re.sub(r'-\d{10,}$', '', ext_core)
            ext_candidates = [ext_str]
            for _c in (ext_core, ext_core2):
                if _c and _c not in ext_candidates:
                    ext_candidates.append(_c)
            # x_bo_last_payment_id: un cobro Book The Look trae como referencia el ID del pago
            # en BO, que el sync guarda en la orden BTL de la reserva.
            clauses = []
            for f in ('x_bo_subscription_id', 'x_bo_order_code', 'x_bo_mp_external_ref',
                      'x_studio_referencia_externa_mercado_pago', 'x_bo_last_payment_id'):
                if f in Order._fields:
                    for val in ext_candidates:
                        clauses.append((f, '=', val))
            partner = _partner_from(clauses)
            if partner:
                return partner
            # Respaldo: referencias internas (OULAPLAN-..., LIQVTA-..., LIQSUB-...)
            # calzan con el nombre/referencia del cliente de la orden. Se omite para
            # ids tipo UUID/ULID, que nunca son nombres de orden.
            is_uuid = bool(re.fullmatch(r'[0-9a-fA-F]{8}-[0-9a-fA-F-]{27}', ext_str))
            is_ulid = bool(re.fullmatch(r'[0-9A-Za-z]{26}', ext_str))
            if not is_uuid and not is_ulid:
                order = Order.search(
                    ['&', ('company_id', '=', company_id),
                     '|', ('name', '=ilike', ext_str),
                          ('client_order_ref', '=ilike', ext_str)],
                    limit=1)
                if order and order.partner_id:
                    return order.partner_id

        if sub_str:
            # El preapproval_id (hex de 32) del METADATA aterriza en Odoo en
            # x_bo_mp_operation_id (rama de Suscriptores: op_num = row['id']).
            # x_bo_subscription_id guarda el ULID/UUID de BO (no el preapproval) y
            # x_studio_suscripcion_id es un Many2one, por lo que ninguno de esos dos
            # calza contra un preapproval en texto.
            clauses = []
            for f in ('x_bo_mp_operation_id', 'x_studio_numero_operacion_mercado_pago'):
                if f in Order._fields:
                    clauses.append((f, '=', sub_str))
            partner = _partner_from(clauses)
            if partner:
                return partner

        return False

    def create_bank_statement_lines(self, journal, row_data, matched_move=False, split_fee=True):
        """
        Crea líneas de extracto bancario (account.bank.statement.line) en el diario de Mercado Pago
        para facilitar la conciliación bancaria en Contabilidad.
        Si split_fee=True y hay comisión (FEE_AMOUNT != 0):
          - Línea 1: TRANSACTION_AMOUNT (bruto, para conciliar 1:1 con la factura/boleta)
          - Línea 2: FEE_AMOUNT (comisión MP, para conciliar contra gasto/factura de Mercado Pago)
        Retorna (created_lines, skipped_duplicates).
        """
        StatementLine = self.env['account.bank.statement.line']
        created = StatementLine.browse()
        skipped = 0

        source_id = row_data.get('source_id', '')
        tx_type = row_data.get('tx_type', 'SETTLEMENT')
        settle_date = row_data.get('settlement_date')
        settle_ts = row_data.get('settlement_ts', str(settle_date))
        ext_ref = row_data.get('external_ref', '')
        sale_detail = row_data.get('sale_detail', '')
        method_label = row_data.get('payment_method_label', '')
        gross = row_data.get('gross_amount', 0.0)
        fee = row_data.get('fee_amount', 0.0)
        real_amount = row_data.get('real_amount', 0.0)

        # Partner: primero desde la factura/boleta matcheada; si no hay, se detecta
        # desde la orden de venta por los identificadores MP (pago/operación/
        # referencia externa/suscripción).
        if matched_move and matched_move.partner_id:
            partner = matched_move.partner_id
        else:
            partner = self.find_settlement_partner(
                source_id, ext_ref, row_data.get('subscription_id'),
            )
        partner_id = partner.id if partner else False
        base_uid = f'MP-{source_id}-{tx_type}-{settle_ts}'

        lines_to_create = []
        if split_fee and fee != 0.0:
            if gross != 0.0:
                lines_to_create.append((
                    f'{base_uid}-GROSS',
                    gross,
                    f'MP {tx_type} #{source_id} | {sale_detail or ext_ref} ({method_label})'.strip(),
                    partner_id,
                ))
            lines_to_create.append((
                f'{base_uid}-FEE',
                fee,
                f'Comisión Mercado Pago #{source_id} ({tx_type}) | {method_label}'.strip(),
                False,
            ))
        else:
            if real_amount != 0.0:
                lines_to_create.append((
                    f'{base_uid}-NET',
                    real_amount,
                    f'MP {tx_type} #{source_id} | {sale_detail or ext_ref} (Neto, Com: {fee:.0f})'.strip(),
                    partner_id,
                ))

        for unique_id, amount, payment_ref, p_id in lines_to_create:
            # Control de duplicados
            if 'unique_import_id' in StatementLine._fields:
                exists = StatementLine.search([
                    ('journal_id', '=', journal.id),
                    ('unique_import_id', '=', unique_id),
                ], limit=1)
            else:
                exists = StatementLine.search([
                    ('journal_id', '=', journal.id),
                    ('date', '=', settle_date),
                    ('amount', '=', amount),
                    ('payment_ref', '=', payment_ref),
                ], limit=1)

            if exists:
                skipped += 1
                continue

            vals = {
                'journal_id': journal.id,
                'date': settle_date,
                'payment_ref': payment_ref[:255],
                'amount': amount,
                'partner_id': p_id,
            }
            if 'unique_import_id' in StatementLine._fields:
                vals['unique_import_id'] = unique_id
            if 'transaction_type' in StatementLine._fields:
                vals['transaction_type'] = tx_type
            if 'account_number' in StatementLine._fields and ext_ref:
                vals['account_number'] = ext_ref[:64]

            created |= StatementLine.create(vals)

        return created, skipped
