import base64
import io
import logging
import os
import zipfile
from odoo import fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

ENTITY_PRIORITY = {
    'plans': 10,
    'categories': 20,
    'brands': 30,
    'collections': 40,
    'colors': 50,
    'occasions': 60,
    'garments': 70,
    'inventory': 80,
    'customers': 90,
    'leads': 100,
    'appointments': 110,
    # MP preapproval antes que suscripciones: el estado real de la baja en Mercado Pago
    # debe cargarse primero para que el cruce anti-falso-churn pueda confirmar cancelaciones.
    'mp_preapproval': 115,
    'subscriptions': 120,
    'payments': 130,
    'mercadopago_sales': 140,
    # Pedidos antes que arriendos: los pedidos BO de suscripción solo se guardan como referencia
    # (oulalab.bo.order.snapshot) y el importador de arriendos los usa vía "Arriendo vinculado".
    'orders': 145,
    'rentals': 150,
    # Reservas Book The Look: después de clientes (usa o crea el contacto) y de arriendos.
    'btl_bookings': 160,
    'inventory_reservations': 170,
    'return_orders': 180,
    # 'sii_rcv_sales' / 'mp_tax_documents' se importan en 'oulalab_buk_sii_import'.
}

SUPPORTED_EXTENSIONS = ('.csv', '.xlsx', '.gz')


class OulalabBoDailySyncWizard(models.TransientModel):
    _name = 'oulalab.bo.daily.sync.wizard'
    _description = 'Sincronización Diaria Ordenada (Carga Múltiple BO / MP)'

    attachment_ids = fields.Many2many(
        'ir.attachment',
        'oulalab_bo_daily_sync_attachment_rel',
        'wizard_id',
        'attachment_id',
        string='Archivos del Día (.zip / .csv / .xlsx)',
        required=True,
        help='Puedes subir el archivo .zip descargado desde GitHub Actions directamente, '
             'o seleccionar varios .csv / .xlsx juntos. Odoo descomprime y ordena todo automáticamente.',
    )
    execution_mode = fields.Selection(
        [
            ('review', 'Crear lotes en Bandeja de Revisión Previa (Recomendado)'),
            ('direct', 'Sincronizar directamente en Odoo en orden automático'),
        ],
        string='Modo de Ejecución',
        default='review',
        required=True,
    )
    only_update_existing = fields.Boolean(
        string='Solo actualizar existentes (No crear registros nuevos)',
        default=False,
    )
    garments_only_update = fields.Boolean(
        string='En Prendas (garments), solo actualizar existentes',
        default=True,
        help='Evita crear plantillas vacías para prendas del catálogo BO que no tienen unidad física en Odoo.',
    )

    def _expand_attachments(self):
        """Devuelve una lista de tuplas (file_name, b64_datas), descomprimiendo cualquier .zip."""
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
                            inner_name = os.path.basename(info.filename)
                            if not inner_name or inner_name.startswith('.') or '__MACOSX' in info.filename:
                                continue
                            if not inner_name.lower().endswith(SUPPORTED_EXTENSIONS):
                                continue
                            inner_bytes = zf.read(info.filename)
                            if inner_bytes:
                                expanded.append((inner_name, base64.b64encode(inner_bytes)))
                except zipfile.BadZipFile:
                    raise UserError(f"El archivo '{fname}' no es un ZIP válido.")
            else:
                if fname.lower().endswith(SUPPORTED_EXTENSIONS):
                    expanded.append((fname, att.datas))

        return expanded

    def action_run_daily_sync(self):
        self.ensure_one()
        if not self.attachment_ids:
            raise UserError('Debe adjuntar al menos un archivo (.zip, .csv o .xlsx) para sincronizar.')

        files_to_process = self._expand_attachments()
        if not files_to_process:
            raise UserError('No se encontraron archivos .csv o .xlsx válidos dentro de los archivos adjuntos.')

        ImportWiz = self.env['oulalab.bo.import.wizard']
        classified = []
        skipped_files = []

        # 1. Clasificar archivos por prioridad sin bloquear si uno no es reconocido
        for file_name, b64_datas in files_to_process:
            probe_wiz = ImportWiz.create({
                'csv_file': b64_datas,
                'file_name': file_name,
                'entity_type': 'auto',
                'execution_mode': self.execution_mode,
                'only_update_existing': self.only_update_existing,
            })
            try:
                headers, _rows = probe_wiz._decode_input_file()
                resolved_type = probe_wiz._detect_entity_type(headers)
            except Exception as exc:
                _logger.warning("OulaLab Daily Sync: archivo omitido '%s': %s", file_name, exc)
                skipped_files.append(f"{file_name}: {exc}")
                probe_wiz.unlink()
                continue

            priority = ENTITY_PRIORITY.get(resolved_type, 999)
            classified.append((priority, resolved_type, file_name, probe_wiz.id))

        classified.sort(key=lambda item: (item[0], item[2] or ''))

        created_batch_ids = []
        created_log_ids = []

        # 2. Procesar cada archivo en orden, haciendo commit individual para evitar timeouts/rollbacks
        for _prio, resolved_type, file_name, wiz_id in classified:
            wiz = ImportWiz.browse(wiz_id)
            if not wiz.exists():
                continue
            try:
                wiz.write({
                    'entity_type': resolved_type,
                    'only_update_existing': (
                        True if (resolved_type == 'garments' and self.garments_only_update)
                        else self.only_update_existing
                    ),
                })
                res = wiz.action_import_csv()
                if isinstance(res, dict) and res.get('res_id'):
                    if res.get('res_model') == 'oulalab.bo.staging.batch':
                        created_batch_ids.append(res['res_id'])
                    elif res.get('res_model') == 'oulalab.bo.sync.log':
                        created_log_ids.append(res['res_id'])
                self.env.cr.commit()
            except Exception as exc:
                self.env.cr.rollback()
                _logger.warning("OulaLab Daily Sync: error/omitido en '%s' (%s): %s", file_name, resolved_type, exc)
                skipped_files.append(f"{file_name}: {exc}")

        if self.execution_mode == 'review' and created_batch_ids:
            return {
                'type': 'ir.actions.act_window',
                'name': f'Lotes Diarios Generados ({len(created_batch_ids)})',
                'res_model': 'oulalab.bo.staging.batch',
                'view_mode': 'list,form',
                'domain': [('id', 'in', created_batch_ids)],
                'target': 'current',
            }

        if created_log_ids:
            return {
                'type': 'ir.actions.act_window',
                'name': f'Resultados Sincronización Diaria ({len(created_log_ids)})',
                'res_model': 'oulalab.bo.sync.log',
                'view_mode': 'list,form',
                'domain': [('id', 'in', created_log_ids)],
                'target': 'current',
            }

        if skipped_files:
            raise UserError(
                "No se generó ningún lote. Detalle de archivos omitidos:\n- "
                + "\n- ".join(skipped_files[:10])
            )

        return {'type': 'ir.actions.act_window_close'}