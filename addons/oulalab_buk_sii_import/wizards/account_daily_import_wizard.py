import base64
import calendar
import datetime
import io
import logging
import os
import re
import unicodedata
import zipfile

from odoo import fields, models, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = ('.csv', '.xls', '.xlsx', '.gz')

# Mismo formato de referencia que ya usa el diario de Salarios ("Remuneracion oct-2026").
MESES_ABREV = {
    1: 'ene', 2: 'feb', 3: 'mar', 4: 'abr', 5: 'may', 6: 'jun',
    7: 'jul', 8: 'ago', 9: 'sep', 10: 'oct', 11: 'nov', 12: 'dic',
}
# Meses en español (sin tildes) para leer el periodo de la centralización de BUK.
MESES_NUM = {
    'enero': 1, 'febrero': 2, 'marzo': 3, 'abril': 4, 'mayo': 5, 'junio': 6,
    'julio': 7, 'agosto': 8, 'septiembre': 9, 'setiembre': 9, 'octubre': 10,
    'noviembre': 11, 'diciembre': 12,
}
# "<Mes> <AA|AAAA>": "Noviembre '26" (fila Periodo), "Noviembre_26" (nombre del archivo).
MES_ANIO_RE = re.compile(
    r'(' + '|'.join(sorted(MESES_NUM, key=len, reverse=True)) + r')[^0-9a-z]{0,3}(\d{4}|\d{2})(?!\d)'
)
# Respaldo numérico en el nombre: AAAA-MM / AAAA_MM / AAAAMM.
BUK_PERIOD_RE = re.compile(r'(?<!\d)(20\d{2})[-_]?(0[1-9]|1[0-2])(?!\d)')
# Encabezados que identifican la "Centralización Contable" de BUK (los mismos que exige
# buk.import.wizard para leerla).
BUK_HEADERS = ('RUT', 'CUENTA CONTABLE', 'VALOR DEBE', 'VALOR HABER')


def _sin_tildes(text):
    return unicodedata.normalize('NFKD', str(text or '')).encode('ascii', 'ignore').decode().lower()


def _rut_core(value):
    """'78.107.873-5' / '78107873-5' / 'CL781078735' -> '781078735' (para comparar RUTs)."""
    text = re.sub(r'^\s*CL', '', str(value or '').upper())
    return re.sub(r'[^0-9K]', '', text)


def _periodos_en_texto(text):
    """{(año, mes)} escritos como '<Mes> <AA|AAAA>' dentro de un texto."""
    found = set()
    for mes, anio in MES_ANIO_RE.findall(_sin_tildes(text)):
        year = int(anio)
        found.add((year + 2000 if year < 100 else year, MESES_NUM[mes]))
    return found


def _buk_info(raw):
    """Lee las primeras filas de un .xlsx y dice si es la Centralización Contable de BUK.

    BUK la entrega con metadatos sobre los encabezados (fila 6 en el archivo real):
        Libro: Centralización Contable
        Empresa: Oulalab Chile SpA (<RUT>)
        Periodo: Noviembre '26
    Devuelve {'es_buk', 'periodos', 'empresa_rut'}, o None si no es un .xlsx legible.
    """
    try:
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception:  # noqa: BLE001
        return None
    try:
        periodos, empresa_rut = set(), None
        for row in wb.active.iter_rows(min_row=1, max_row=20, values_only=True):
            cells = [str(v).strip() for v in row if v not in (None, '')]
            if all(h in [c.upper() for c in cells] for h in BUK_HEADERS):
                return {'es_buk': True, 'periodos': periodos, 'empresa_rut': empresa_rut}
            for cell in cells:
                low = _sin_tildes(cell)
                if low.startswith('periodo'):
                    periodos |= _periodos_en_texto(cell)
                elif low.startswith('empresa'):
                    match = re.search(r'\(([^)]*)\)', cell)
                    if match:
                        empresa_rut = match.group(1).strip()
        return {'es_buk': False, 'periodos': set(), 'empresa_rut': None}
    finally:
        wb.close()


class AccountDailyImportWizard(models.TransientModel):
    """Carga diaria contable: toma el .zip de Contabilidad que produce el GitHub
    Action (export diario) y/o archivos sueltos, y rutea cada archivo de la capa
    contable a su importador existente: settlement de Mercado Pago, cartola de
    Mercado Pago (Reporte de Liberaciones), RCV del SII y la centralización de
    remuneraciones de BUK (Excel mensual que se descarga a mano de BUK; se
    reconoce por su contenido). Los CSV operativos de BO que
    vengan en el zip se ignoran aquí (esos van por la Sincronización Diaria de
    oulalab_bo_sync).
    """

    _name = 'account.daily.import.wizard'
    _description = 'Carga Diaria Contable (SII RCV + MP Settlement y Cartola + BUK desde ZIP)'

    attachment_ids = fields.Many2many(
        'ir.attachment',
        'account_daily_import_att_rel',
        'wizard_id',
        'attachment_id',
        string='Archivos del Día (.zip del Action o archivos sueltos)',
        required=True,
        help='Sube el .zip de Contabilidad descargado del GitHub Action (contabilidad-...) '
             'y/o el Excel de Centralización Contable descargado de BUK (mensual). El '
             'asistente importa el settlement de Mercado Pago (settlement_v2), la cartola de '
             'Mercado Pago (Reporte de Liberaciones: solo los movimientos que aún no están en '
             'el diario), los RCV del SII (RCV_COMPRA / RCV_VENTA) y la centralización de BUK '
             '(se reconoce por su contenido; el mes y la empresa se leen del archivo). Un mes '
             'de BUK ya importado se omite. Los CSV de BackOffice se ignoran aquí.',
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

    def _classify(self, fname, b64=None):
        """Clasifica SOLO archivos de la capa contable. None = no es de este módulo."""
        n = (fname or '').lower()
        # Cartola de Mercado Pago (Reporte de Liberaciones): por nombre o por sus
        # encabezados (BALANCE_AMOUNT / RECORD_TYPE), porque el prefijo del archivo
        # depende de la configuración del reporte en la cuenta MP.
        if n.endswith('.csv'):
            if 'release' in n:
                return 'mp_release'
            if 'settlement' not in n and b64 and \
                    self.env['mp.release.service'].is_release_report(base64.b64decode(b64)[:4000]):
                return 'mp_release'
        if 'settlement' in n:
            return 'mp_settlement'
        if n.startswith('rcv_compra') or ('rcv' in n and 'compra' in n):
            return 'rcv_purchase'
        if n.startswith('rcv_venta') or ('rcv' in n and 'venta' in n):
            return 'rcv_sale'
        # Centralización contable de BUK (el importador BUK lee solo .xlsx). BUK la
        # descarga con nombres como contabilidad_Oulalab_Noviembre_26_Noviembre_26.xlsx,
        # así que además del nombre se reconoce por CONTENIDO (sus encabezados).
        if n.endswith('.xlsx'):
            if 'buk' in n or 'centraliz' in n:
                return 'buk_payroll'
            if b64:
                info = _buk_info(base64.b64decode(b64))
                if info and info['es_buk']:
                    return 'buk_payroll'
        if 'informemensualrec' in n or 'honorario' in n:
            return 'bhe'
        return None

    # ------------------------------------------------------------------ #
    def _import_buk_payroll(self, fname, b64):
        """Importa la centralización de BUK de UN mes vía buk.import.wizard.

        El mes sale del CONTENIDO (fila "Periodo: Noviembre '26"); si no está, del
        nombre del archivo ("Noviembre_26" o AAAA-MM). Se rechaza un archivo que abarque
        varios meses o que sea de otra empresa (fila "Empresa: ... (<RUT>)" contra el RUT
        de la compañía activa). El asiento se fecha el último día del mes con referencia
        'Remuneracion <mes>-<año>', igual que las cargas históricas del diario de
        Salarios. Lanza UserError (=> 'sin novedad', sin tumbar el resto del zip) si el
        mes ya está importado, si falta el diario o si el mes/empresa no cuadran.
        """
        info = _buk_info(base64.b64decode(b64)) or {}
        periodos, origen = set(info.get('periodos') or ()), 'contenido del archivo'
        if not periodos:
            periodos, origen = _periodos_en_texto(fname), 'nombre del archivo'
        if not periodos:
            match = BUK_PERIOD_RE.search(fname or '')
            if match:
                periodos = {(int(match.group(1)), int(match.group(2)))}
        if not periodos:
            raise UserError(_(
                'No se pudo determinar el mes de remuneración de "%s" (ni en la fila '
                '"Periodo" ni en el nombre). Cárgalo en el asistente de BUK indicando '
                'la fecha contable.'
            ) % fname)
        if len(periodos) > 1:
            raise UserError(_(
                'El archivo "%(f)s" abarca varios meses (%(m)s). Descarga desde BUK la '
                'centralización de un solo mes.'
            ) % {
                'f': fname,
                'm': ', '.join('%s-%s' % (MESES_ABREV[m], y) for y, m in sorted(periodos)),
            })
        (year, month), = periodos

        empresa_rut = info.get('empresa_rut')
        company_vat = self.env.company.vat
        if empresa_rut and company_vat and _rut_core(empresa_rut) != _rut_core(company_vat):
            raise UserError(_(
                'El archivo "%(f)s" es de otra empresa (RUT %(rut)s) y la compañía activa es '
                '%(co)s (RUT %(vat)s). Cambia de compañía o revisa el archivo.'
            ) % {'f': fname, 'rut': empresa_rut, 'co': self.env.company.name, 'vat': company_vat})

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
                '%(ref)s ya está importada (%(n)s asiento(s) en %(journal)s '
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
        return f'{fname}  ->  BUK {reference} ({n_moves} asiento(s) {estado}; mes leído del {origen})'

    # ------------------------------------------------------------------ #
    def action_run(self):
        self.ensure_one()
        files = self._expand_attachments()
        if not files:
            raise UserError(_('No se encontraron archivos .csv / .xls / .xlsx / .gz válidos en lo adjunto.'))

        done, soft, ignored = [], [], 0
        classified = []
        for fname, b64 in files:
            kind = self._classify(fname, b64)
            if not kind:
                ignored += 1  # CSV de BO u otro: no es de la capa contable
                continue
            classified.append((fname, b64, kind))
        # La cartola va al final: el settlement del mismo zip completa antes el ID de
        # pago en las boletas, que es con lo que se reconoce al cliente de cada cobro.
        classified.sort(key=lambda item: item[2] == 'mp_release')
        for fname, b64, kind in classified:
            try:
                if kind == 'mp_release':
                    svc = self.env['mp.release.service']
                    res = svc.import_release_report(
                        self.env.company.mp_bank_journal_id, base64.b64decode(b64), fname)
                    line = f'{fname}  ->  cartola Mercado Pago: {svc.summary_text(res)}'
                    (done if res['created_count'] else soft).append(line)
                elif kind == 'mp_settlement':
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
            parts.append('El zip no contenía archivos contables (settlement o cartola MP / RCV SII / BUK).')
        self.result_log = '\n\n'.join(parts)

        return {
            'type': 'ir.actions.act_window',
            'name': _('Resultado Carga Diaria Contable'),
            'res_model': 'account.daily.import.wizard',
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }
