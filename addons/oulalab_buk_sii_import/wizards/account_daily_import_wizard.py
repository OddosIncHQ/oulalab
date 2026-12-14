import base64
import calendar
import datetime
import io
import logging
import os
import re
import zipfile

from odoo import fields, models, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = ('.csv', '.xls', '.xlsx', '.gz')

# Mes de remuneración en el nombre del Excel de BUK que deja el GitHub Action:
# buk_centralizacion_AAAA-MM.xlsx (también acepta AAAA_MM / AAAAMM).
BUK_PERIOD_RE = re.compile(r'(?<!\d)(20\d{2})[-_]?(0[1-9]|1[0-2])(?!\d)')
# Mismo formato de referencia que ya usa el diario de Salarios ("Remuneracion oct-2026").
MESES_ABREV = {
    1: 'ene', 2: 'feb', 3: 'mar', 4: 'abr', 5: 'may', 6: 'jun',
    7: 'jul', 8: 'ago', 9: 'sep', 10: 'oct', 11: 'nov', 12: 'dic',
}


class AccountDailyImportWizard(models.TransientModel):
    """Carga diaria contable: toma el .zip de Contabilidad que produce el GitHub
    Action (export diario) y rutea cada archivo de la capa contable a su
    importador existente: settlement de Mercado Pago, RCV del SII y la
    centralización de remuneraciones de BUK. Los CSV operativos de BO que
    vengan en el zip se ignoran aquí (esos van por la Sincronización Diaria de
    oulalab_bo_sync).
    """

    _name = 'account.daily.import.wizard'
    _description = 'Carga Diaria Contable (SII RCV + MP Settlement + BUK desde ZIP)'

    attachment_ids = fields.Many2many(
        'ir.attachment',
        'account_daily_import_att_rel',
        'wizard_id',
        'attachment_id',
        string='Archivos del Día (.zip del Action o archivos sueltos)',
        required=True,
        help='Sube el .zip de Contabilidad descargado del GitHub Action (contabilidad-...). '
             'El asistente importa el settlement de Mercado Pago (settlement_v2), los RCV '
             'del SII (RCV_COMPRA / RCV_VENTA) y la centralización de remuneraciones de BUK '
             '(buk_centralizacion_AAAA-MM.xlsx). Un mes de BUK ya importado se omite. '
             'Los CSV de BackOffice se ignoran aquí.',
    )
    auto_post = fields.Boolean(
        string='Publicar documentos automáticamente',
        default=False,
        help='Si se activa, los documentos SII y los asientos de remuneraciones BUK '
             'creados se publican (post) automáticamente. Si no, quedan en borrador.',
    )
    result_log = fields.Text(string='Resultado', readonly=True)

    # ------------------------------------------------------------------ #
    def _expand_attachments(self):
        """Devuelve [(file_name, b64_datas)], descomprimiendo cualquier .zip."""
        expanded = []
        for att in self.attachment_ids:
            fname = (att.name or '').strip()
            if not att.datas:
                continue
            if fname.lower().endswith('.zip'):
                raw_zip = base64.b64decode(att.datas)
                try:
                    with zipfile.ZipFile(io.BytesIO(raw_zip), 'r') as zf:
                        for info in zf.infolist():
                            if info.is_dir():
                                continue
                            inner = os.path.basename(info.filename)
                            if not inner or inner.startswith('.') or '__MACOSX' in info.filename:
                                continue
                            if not inner.lower().endswith(SUPPORTED_EXTENSIONS):
                                continue
                            data = zf.read(info.filename)
                            if data:
                                expanded.append((inner, base64.b64encode(data)))
                except zipfile.BadZipFile:
                    raise UserError(_("El archivo '%s' no es un ZIP válido.") % fname)
            elif fname.lower().endswith(SUPPORTED_EXTENSIONS):
                expanded.append((fname, att.datas))
        return expanded

    def _classify(self, fname):
        """Clasifica SOLO archivos de la capa contable. None = no es de este módulo."""
        n = (fname or '').lower()
        if 'settlement' in n:
            return 'mp_settlement'
        if n.startswith('rcv_compra') or ('rcv' in n and 'compra' in n):
            return 'rcv_purchase'
        if n.startswith('rcv_venta') or ('rcv' in n and 'venta' in n):
            return 'rcv_sale'
        # Centralización contable de BUK: el importador BUK lee solo .xlsx (openpyxl).
        if n.endswith('.xlsx') and ('buk' in n or 'centraliz' in n):
            return 'buk_payroll'
        if 'informemensualrec' in n or 'honorario' in n:
            return 'bhe'
        return None

    # ------------------------------------------------------------------ #
    def _import_buk_payroll(self, fname, b64):
        """Importa la centralización de BUK de UN mes vía buk.import.wizard.

        El mes sale del nombre del archivo (buk_centralizacion_AAAA-MM.xlsx). El
        asiento se fecha el último día de ese mes con referencia
        'Remuneracion <mes>-<año>', igual que las cargas históricas del diario de
        Salarios. Lanza UserError (=> 'sin novedad', sin tumbar el resto del zip)
        si el mes ya está importado, si falta el diario o si no se puede leer el mes.
        """
        match = BUK_PERIOD_RE.search(fname or '')
        if not match:
            raise UserError(_(
                'No se pudo determinar el mes de remuneración desde el nombre "%s" '
                '(se espera buk_centralizacion_AAAA-MM.xlsx). Cárgalo en el '
                'asistente de BUK indicando la fecha contable.'
            ) % fname)
        year, month = int(match.group(1)), int(match.group(2))
        accounting_date = datetime.date(year, month, calendar.monthrange(year, month)[1])
        reference = 'Remuneracion %s-%s' % (MESES_ABREV[month], year)

        journal = self.env.company.buk_salary_journal_id
        if not journal:
            raise UserError(_(
                'Falta configurar el Diario de Remuneraciones (BUK) de la compañía %s '
                '(Contabilidad > Configuración > Ajustes).'
            ) % self.env.company.name)

        # Freno anti-duplicados: el importador BUK crea 1 asiento por trabajador cada
        # vez que se ejecuta, y el zip se puede subir todos los días. Si en el diario
        # de remuneraciones ya hay asientos vigentes al cierre de ese mes con
        # referencia "Remuneraci..." (cualquier mayúscula: históricos manuales usan
        # "Nov-2026" y "oct-2026"), el mes se considera importado y se omite.
        already = self.env['account.move'].search_count([
            ('journal_id', '=', journal.id),
            ('date', '=', accounting_date),
            ('state', '!=', 'cancel'),
            ('ref', 'ilike', 'remuneraci'),
        ])
        if already:
            raise UserError(_(
                'Remuneraciones %(ref)s ya importadas (%(n)s asiento(s) en %(journal)s '
                'al %(date)s). Se omite para no duplicar.'
            ) % {
                'ref': reference,
                'n': already,
                'journal': journal.name,
                'date': accounting_date.strftime('%d-%m-%Y'),
            })

        wiz = self.env['buk.import.wizard'].create({
            'file_data': b64,
            'file_name': fname,
            'accounting_date': accounting_date,
            'reference_label': reference,
            'journal_id': journal.id,
            'auto_post': self.auto_post,
        })
        action = wiz.action_import_buk() or {}
        n_moves = 0
        for clause in action.get('domain') or []:
            if isinstance(clause, (list, tuple)) and len(clause) == 3 and clause[0] == 'id':
                n_moves = len(clause[2])
        estado = 'publicados' if self.auto_post else 'en borrador'
        return f'{fname}  ->  BUK {reference} ({n_moves} asiento(s) {estado})'

    # ------------------------------------------------------------------ #
    def action_run(self):
        self.ensure_one()
        files = self._expand_attachments()
        if not files:
            raise UserError(_('No se encontraron archivos .csv / .xls / .xlsx / .gz válidos en lo adjunto.'))

        done, soft, ignored = [], [], 0
        for fname, b64 in files:
            kind = self._classify(fname)
            if not kind:
                ignored += 1  # CSV de BO u otro: no es de la capa contable
                continue
            try:
                if kind == 'mp_settlement':
                    wiz = self.env['mp.settlement.import.wizard'].create({
                        'file_data': b64,
                        'file_name': fname,
                        'enrich_invoices': True,
                        'create_statement_lines': False,
                    })
                    wiz.action_import_mp_settlement()
                    done.append(f'{fname}  ->  settlement Mercado Pago')
                elif kind == 'buk_payroll':
                    done.append(self._import_buk_payroll(fname, b64))
                else:
                    import_type = {
                        'rcv_purchase': 'purchase',
                        'rcv_sale': 'sale',
                        'bhe': 'bhe',
                    }[kind]
                    wiz = self.env['sii.rcv.import.wizard'].create({
                        'source_mode': 'csv',
                        'import_type': import_type,
                        'file_data': b64,
                        'file_name': fname,
                        'auto_post': self.auto_post,
                    })
                    wiz.action_import_sii()
                    done.append(f'{fname}  ->  SII RCV ({import_type})')
                self.env.cr.commit()
            except UserError as ue:
                # Duplicados / sin novedad / validación: no es fallo técnico.
                self.env.cr.rollback()
                soft.append(f'{fname}: {ue}')
            except Exception as exc:  # noqa: BLE001
                self.env.cr.rollback()
                _logger.warning('Carga diaria contable: error en %s: %s', fname, exc)
                soft.append(f'{fname}: ERROR {exc}')

        parts = []
        if done:
            parts.append('IMPORTADOS:\n- ' + '\n- '.join(done))
        if soft:
            parts.append('SIN NOVEDAD / OMITIDOS:\n- ' + '\n- '.join(soft))
        if ignored:
            parts.append(f'({ignored} archivo(s) de BackOffice ignorados: van por la Sincronización Diaria de BO.)')
        if not done and not soft:
            parts.append('El zip no contenía archivos contables (settlement MP / RCV SII / BUK).')
        self.result_log = '\n\n'.join(parts)

        return {
            'type': 'ir.actions.act_window',
            'name': _('Resultado Carga Diaria Contable'),
            'res_model': 'account.daily.import.wizard',
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }
