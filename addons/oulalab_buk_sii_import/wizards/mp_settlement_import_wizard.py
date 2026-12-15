import base64
import csv
import io

from odoo import fields, models, _
from odoo.exceptions import UserError


class MpSettlementImportWizard(models.TransientModel):
    _name = 'mp.settlement.import.wizard'
    _description = 'Asistente de Importación Liquidación Mercado Pago (settlement_v2)'

    file_data = fields.Binary(string='Archivo CSV Mercado Pago (settlement_v2)', required=True)
    file_name = fields.Char(string='Nombre de Archivo')

    enrich_invoices = fields.Boolean(
        string='Complementar Datos de Pago en Facturas / Boletas',
        default=True,
        help='Busca facturas/boletas por SOURCE_ID o EXTERNAL_REFERENCE y completa Medio de Pago, N° Operación, ID Pago MP, POS y Suscripción.',
    )
    post_chatter_note = fields.Boolean(
        string='Registrar Desglose en el Chatter de la Factura',
        default=True,
        help='Agrega una nota interna en cada documento encontrado con el monto bruto, comisión MP y neto liberado.',
    )
    create_statement_lines = fields.Boolean(
        string='Crear Líneas de Extracto Bancario (Conciliación)',
        default=False,
        help='Crea los movimientos del settlement como líneas del diario bancario de Mercado Pago. '
             'Solo para un diario que NO se alimenta con la cartola (estado de cuenta) de Mercado Pago: '
             'el settlement no trae transferencias ni retiros, así que sobre una cartola la duplica.',
    )
    bank_journal_id = fields.Many2one(
        'account.journal',
        string='Diario Banco Mercado Pago',
        domain="[('type', '=', 'bank')]",
        default=lambda self: self.env.company.mp_bank_journal_id,
    )
    split_fee_lines = fields.Boolean(
        string='Separar Comisiones MP en Línea Independiente',
        default=True,
        help='Crea una línea por el Monto Bruto (para conciliar 1:1 con la venta) y otra línea por la Comisión MP (FEE_AMOUNT).',
    )

    def _decode_csv(self, raw_bytes):
        for enc in ('utf-8-sig', 'utf-8', 'latin-1', 'cp1252'):
            try:
                return raw_bytes.decode(enc)
            except UnicodeDecodeError:
                continue
        raise UserError(_('No se pudo decodificar el archivo CSV de Mercado Pago.'))

    def action_import_mp_settlement(self):
        self.ensure_one()
        if not self.enrich_invoices and not self.create_statement_lines:
            raise UserError(_('Debe activar al menos una acción: complementar facturas o crear líneas de extracto bancario.'))
        if self.create_statement_lines and not self.bank_journal_id:
            raise UserError(_('Debe seleccionar el Diario Banco Mercado Pago para crear las líneas de extracto.'))

        svc = self.env['mp.settlement.service']
        if self.create_statement_lines:
            cartola_count, cartola_last = svc.journal_cartola_summary(self.bank_journal_id)
            if cartola_count:
                raise UserError(_(
                    'El diario «%(journal)s» ya se alimenta con la cartola de Mercado Pago '
                    '(%(count)d movimientos, el último del %(last)s). El settlement no trae '
                    'transferencias ni retiros, así que crear líneas de extracto desde él duplica '
                    'la cartola y descuadra el saldo.\n\n'
                    'Importa el settlement solo para complementar las boletas (desmarca «Crear '
                    'Líneas de Extracto Bancario»). La cartola se carga con el Reporte de '
                    'Liberaciones de Mercado Pago en la Carga Diaria Contable.'
                ) % {
                    'journal': self.bank_journal_id.display_name,
                    'count': cartola_count,
                    'last': cartola_last and cartola_last.strftime('%d-%m-%Y') or '-',
                })
        text = self._decode_csv(base64.b64decode(self.file_data))

        # Detectar delimitador (settlement_v2 usa ';')
        first_line = text.splitlines()[0] if text.splitlines() else ''
        delimiter = ';' if first_line.count(';') >= first_line.count(',') else ','

        reader = csv.DictReader(io.StringIO(text, newline=''), delimiter=delimiter)
        if not reader.fieldnames or 'SOURCE_ID' not in [f.strip() for f in reader.fieldnames]:
            raise UserError(_('El archivo no tiene el formato esperado de Mercado Pago (falta columna SOURCE_ID).'))

        enriched_moves = self.env['account.move']
        created_st_lines = self.env['account.bank.statement.line']
        skipped_st_dups = 0
        total_rows = 0

        for raw_row in reader:
            row = {k.strip(): (v or '').strip() for k, v in raw_row.items() if k}
            source_id = row.get('SOURCE_ID', '')
            if not source_id:
                continue
            total_rows += 1

            metadata = row.get('METADATA', '')
            ext_ref = row.get('EXTERNAL_REFERENCE', '').strip('"')
            sale_detail = row.get('SALE_DETAIL', '').strip('"')
            pos_id = row.get('POS_ID', '').split('.')[0] if row.get('POS_ID') else ''
            pos_name = row.get('POS_NAME', '')
            method_label = svc.format_payment_method(
                row.get('PAYMENT_METHOD_TYPE', ''),
                row.get('PAYMENT_METHOD', ''),
                row.get('INSTALLMENTS', ''),
            )

            row_data = {
                'source_id': source_id,
                'tx_type': row.get('TRANSACTION_TYPE', 'SETTLEMENT'),
                'external_ref': ext_ref,
                'sale_detail': sale_detail,
                'auth_code': row.get('AUTHORIZATION_CODE', ''),
                'pos_id': pos_id,
                'pos_name': pos_name,
                'payment_method_label': method_label,
                'subscription_id': svc.extract_metadata_field(metadata, 'preapproval_id'),
                'settlement_date': svc.parse_mp_date(row.get('SETTLEMENT_DATE_SHORT') or row.get('SETTLEMENT_DATE')),
                'settlement_ts': row.get('SETTLEMENT_DATE') or row.get('SETTLEMENT_DATE_SHORT', ''),
                'gross_amount': svc.parse_float(row.get('TRANSACTION_AMOUNT')),
                'fee_amount': svc.parse_float(row.get('FEE_AMOUNT')),
                'real_amount': svc.parse_float(row.get('REAL_AMOUNT') or row.get('SETTLEMENT_NET_AMOUNT')),
            }

            matched_move = svc.find_matching_move(source_id, ext_ref)
            if self.enrich_invoices and matched_move:
                svc.enrich_move_payment_info(
                    matched_move, row_data, post_chatter_note=self.post_chatter_note
                )
                enriched_moves |= matched_move

            if self.create_statement_lines:
                lines, dups = svc.create_bank_statement_lines(
                    self.bank_journal_id,
                    row_data,
                    matched_move=matched_move,
                    split_fee=self.split_fee_lines,
                )
                created_st_lines |= lines
                skipped_st_dups += dups

        if not total_rows:
            raise UserError(_('No se encontraron transacciones válidas en el archivo CSV.'))

        # Mostrar las líneas de extracto creadas si se generaron, o las facturas complementadas
        if created_st_lines:
            return {
                'type': 'ir.actions.act_window',
                'name': _('Extracto MP Importado (%d líneas nuevas, %d duplicadas, %d facturas complementadas)') % (
                    len(created_st_lines), skipped_st_dups, len(enriched_moves)
                ),
                'res_model': 'account.bank.statement.line',
                'view_mode': 'list,form',
                'domain': [('id', 'in', created_st_lines.ids)],
            }

        if enriched_moves:
            return {
                'type': 'ir.actions.act_window',
                'name': _('Facturas Complementadas con Mercado Pago (%d)') % len(enriched_moves),
                'res_model': 'account.move',
                'view_mode': 'list,form',
                'domain': [('id', 'in', enriched_moves.ids)],
            }

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Importación Mercado Pago finalizada'),
                'message': _(
                    'Se procesaron %d filas. Líneas nuevas: 0 (duplicadas omitidas: %d). Facturas coincidentes: 0.'
                ) % (total_rows, skipped_st_dups),
                'type': 'warning',
                'sticky': False,
            },
        }
