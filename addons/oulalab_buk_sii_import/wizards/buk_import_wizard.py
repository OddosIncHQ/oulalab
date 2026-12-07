import base64
import io
from collections import defaultdict
import openpyxl

from odoo import Command, fields, models, _
from odoo.exceptions import UserError


class BukImportWizard(models.TransientModel):
    _name = 'buk.import.wizard'
    _description = 'Asistente de Importación de Remuneraciones BUK'

    file_data = fields.Binary(string='Archivo Excel BUK (.xlsx)', required=True)
    file_name = fields.Char(string='Nombre de Archivo')
    accounting_date = fields.Date(
        string='Fecha Contable',
        required=True,
        default=fields.Date.context_today,
        help='Habitualmente el último día del mes de remuneración (ej: 30/11/2026).',
    )
    reference_label = fields.Char(
        string='Referencia del Asiento',
        required=True,
        default='Remuneracion ',
        help='Ejemplo: Remuneracion nov-2026',
    )
    journal_id = fields.Many2one(
        'account.journal',
        string='Diario',
        required=True,
        domain="[('type', '=', 'general')]",
        default=lambda self: self.env.company.buk_salary_journal_id,
    )
    auto_post = fields.Boolean(
        string='Publicar Asientos Automáticamente',
        default=False,
        help='Si está desmarcado, los asientos se crearán en estado Borrador para revisión.',
    )

    def _find_header_row(self, ws):
        """Localiza dinámicamente la fila que contiene RUT y CUENTA CONTABLE."""
        for row_idx in range(1, min(20, ws.max_row + 1)):
            values = [str(cell.value or '').strip().upper() for cell in ws[row_idx]]
            if 'RUT' in values and 'CUENTA CONTABLE' in values:
                return row_idx, {val: idx for idx, val in enumerate(values)}
        raise UserError(
            _('No se encontró la fila de encabezados (RUT, CUENTA CONTABLE) en el Excel de BUK.')
        )

    def _resolve_account_mapping(self, buk_code, concept_desc):
        Mapping = self.env['buk.account.mapping']
        company_id = self.env.company.id
        code_str = str(buk_code).strip()
        desc_lower = (concept_desc or '').lower()

        candidates = Mapping.search([
            ('company_id', '=', company_id),
            ('buk_account_code', '=', code_str),
        ])
        if not candidates:
            raise UserError(
                _(
                    'Falta configurar el mapeo para la Cuenta Contable BUK "%s" (Concepto: %s). '
                    'Configúrelo en Contabilidad > Configuración > BUK / SII > Mapeo Cuentas BUK.'
                ) % (code_str, concept_desc or '-')
            )
        # Priorizar coincidencia por patrón de concepto si existe
        for m in candidates:
            if m.concept_pattern and m.concept_pattern.lower() in desc_lower:
                return m
        # Devolver mapeo genérico (sin patrón) o el primero encontrado
        generic = candidates.filtered(lambda m: not m.concept_pattern)
        return generic[0] if generic else candidates[0]

    def _resolve_analytic_and_partner(self, rut, full_name, cost_center):
        svc = self.env['sii.import.service']
        norm_rut = svc.normalize_rut(rut)
        AnalyticMap = self.env['buk.analytic.mapping']
        company_id = self.env.company.id

        # 1. Buscar por RUT trabajador
        amap = AnalyticMap.search([('company_id', '=', company_id), ('employee_rut', '!=', False)])
        matched_map = amap.filtered(lambda r: svc.normalize_rut(r.employee_rut) == norm_rut)[:1]

        # 2. Fallback por Centro de Costos
        if not matched_map and cost_center:
            matched_map = AnalyticMap.search([
                ('company_id', '=', company_id),
                ('cost_center', '=ilike', str(cost_center).strip()),
                ('employee_rut', '=', False),
            ], limit=1)

        partner = matched_map.partner_id if matched_map and matched_map.partner_id else False
        if not partner:
            partner = svc.find_or_create_partner(norm_rut, full_name, is_supplier=False)

        analytic_dist = False
        if matched_map and matched_map.analytic_account_id:
            analytic_dist = {str(matched_map.analytic_account_id.id): 100.0}

        return partner, analytic_dist

    def action_import_buk(self):
        self.ensure_one()
        raw_bytes = base64.b64decode(self.file_data)
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
        ws = wb.active

        header_row_idx, col_map = self._find_header_row(ws)
        required_cols = ['RUT', 'APELLIDOS', 'NOMBRES', 'CUENTA CONTABLE', 'VALOR DEBE', 'VALOR HABER', 'DESCRIPCIÓN CONCEPTO']
        missing = [c for c in required_cols if c not in col_map]
        if missing:
            raise UserError(_('Faltan columnas esperadas en el Excel de BUK: %s') % ', '.join(missing))

        # Agrupar filas por RUT de trabajador (1 asiento contable por trabajador)
        grouped = defaultdict(list)
        for row in ws.iter_rows(min_row=header_row_idx + 1, values_only=True):
            rut = row[col_map['RUT']]
            if not rut or str(rut).strip().upper() in ('TOTAL', 'TOTALES'):
                continue
            grouped[str(rut).strip()].append(row)

        if not grouped:
            raise UserError(_('No se encontraron registros de trabajadores en el archivo.'))

        created_moves = self.env['account.move']
        for rut, rows in grouped.items():
            first = rows[0]
            nombres = str(first[col_map['NOMBRES']] or '').strip()
            apellidos = str(first[col_map['APELLIDOS']] or '').strip()
            full_name = f'{nombres} {apellidos}'.strip()
            cost_center = first[col_map['CENTRO COSTOS']] if 'CENTRO COSTOS' in col_map else ''

            partner, analytic_dist = self._resolve_analytic_and_partner(rut, full_name, cost_center)

            line_cmds = []
            total_debit = 0.0
            total_credit = 0.0

            for r in rows:
                buk_code = r[col_map['CUENTA CONTABLE']]
                concept = str(r[col_map['DESCRIPCIÓN CONCEPTO']] or '').strip()
                debit = float(r[col_map['VALOR DEBE']] or 0.0)
                credit = float(r[col_map['VALOR HABER']] or 0.0)
                if debit == 0.0 and credit == 0.0:
                    continue

                mapping = self._resolve_account_mapping(buk_code, concept)
                total_debit += debit
                total_credit += credit

                line_vals = {
                    'account_id': mapping.account_id.id,
                    'partner_id': partner.id,
                    'name': concept or f'Cuenta BUK {buk_code}',
                    'debit': debit,
                    'credit': credit,
                }
                if mapping.apply_analytic and analytic_dist:
                    line_vals['analytic_distribution'] = analytic_dist

                line_cmds.append(Command.create(line_vals))

            if round(total_debit - total_credit, 2) != 0.0:
                raise UserError(
                    _(
                        'El asiento de %s (RUT %s) no cuadra: Debe = %.2f, Haber = %.2f.'
                    ) % (full_name, rut, total_debit, total_credit)
                )

            move = self.env['account.move'].create({
                'move_type': 'entry',
                'date': self.accounting_date,
                'journal_id': self.journal_id.id,
                'ref': self.reference_label,
                'line_ids': line_cmds,
            })
            if self.auto_post:
                move.action_post()
            created_moves |= move

        return {
            'type': 'ir.actions.act_window',
            'name': _('Asientos de Remuneraciones Importados'),
            'res_model': 'account.move',
            'view_mode': 'list,form',
            'domain': [('id', 'in', created_moves.ids)],
        }
