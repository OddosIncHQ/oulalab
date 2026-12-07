import base64
import io
import logging
import os
import zipfile

from odoo import fields, models, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = ('.csv', '.xls', '.xlsx', '.gz')


class AccountDailyImportWizard(models.TransientModel):
    """Carga diaria contable: toma el MISMO .zip que produce el GitHub Action
    (export diario) y extrae solo los archivos de la capa contable —
    settlement de Mercado Pago y RCV del SII— ruteándolos a sus importadores
    existentes. Los CSV operativos de BO que vengan en el zip se ignoran aquí
    (esos van por la Sincronización Diaria de oulalab_bo_sync).
    """

    _name = 'account.daily.import.wizard'
    _description = 'Carga Diaria Contable (SII RCV + MP Settlement desde ZIP)'

    attachment_ids = fields.Many2many(
        'ir.attachment',
        'account_daily_import_att_rel',
        'wizard_id',
        'attachment_id',
        string='Archivos del Día (.zip del Action o .csv sueltos)',
        required=True,
        help='Sube el .zip descargado del GitHub Action (bo-csvs-...). El asistente '
             'extrae automáticamente el settlement de Mercado Pago (settlement_v2) y '
             'los RCV del SII (RCV_COMPRA / RCV_VENTA), y los importa a contabilidad. '
             'Los CSV de BackOffice se ignoran aquí.',
    )
    auto_post = fields.Boolean(
        string='Publicar documentos automáticamente',
        default=False,
        help='Si se activa, los documentos SII creados se publican (post) automáticamente.',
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
        if 'informemensualrec' in n or 'honorario' in n:
            return 'bhe'
        return None

    # ------------------------------------------------------------------ #
    def action_run(self):
        self.ensure_one()
        files = self._expand_attachments()
        if not files:
            raise UserError(_('No se encontraron archivos .csv / .xls / .gz válidos en lo adjunto.'))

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
            parts.append('El zip no contenía archivos contables (settlement MP / RCV SII).')
        self.result_log = '\n\n'.join(parts)

        return {
            'type': 'ir.actions.act_window',
            'name': _('Resultado Carga Diaria Contable'),
            'res_model': 'account.daily.import.wizard',
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }
