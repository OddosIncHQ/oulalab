from odoo import fields, models
from odoo.exceptions import UserError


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
    'subscriptions': 120,
    'payments': 130,
    'mercadopago_sales': 140,
    'rentals': 150,
    'orders': 160,
    'inventory_reservations': 170,
    'return_orders': 180,
    'sii_rcv_sales': 190,
    'mp_tax_documents': 200,
}


class OulalabBoDailySyncWizard(models.TransientModel):
    _name = 'oulalab.bo.daily.sync.wizard'
    _description = 'Sincronización Diaria Ordenada (Carga Múltiple BO / MP)'

    attachment_ids = fields.Many2many(
        'ir.attachment',
        'oulalab_bo_daily_sync_attachment_rel',
        'wizard_id',
        'attachment_id',
        string='Archivos del Día (.csv / .xlsx)',
        required=True,
        help='Selecciona todos los archivos exportados del día en una sola carga. '
             'Odoo los ordenará y procesará automáticamente según sus dependencias.',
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

    def action_run_daily_sync(self):
        self.ensure_one()
        if not self.attachment_ids:
            raise UserError('Debe adjuntar al menos un archivo (.csv o .xlsx) para sincronizar.')

        ImportWiz = self.env['oulalab.bo.import.wizard']
        classified = []

        for att in self.attachment_ids:
            probe_wiz = ImportWiz.create({
                'csv_file': att.datas,
                'file_name': att.name,
                'entity_type': 'auto',
                'execution_mode': self.execution_mode,
                'only_update_existing': self.only_update_existing,
            })
            headers, _rows = probe_wiz._decode_input_file()
            resolved_type = probe_wiz._detect_entity_type(headers)
            priority = ENTITY_PRIORITY.get(resolved_type, 999)
            classified.append((priority, resolved_type, att, probe_wiz))

        classified.sort(key=lambda item: (item[0], item[2].name or ''))

        created_batch_ids = []
        created_log_ids = []

        for _prio, resolved_type, _att, wiz in classified:
            wiz.write({
                'entity_type': resolved_type,
                'only_update_existing': True if (resolved_type == 'garments' and self.garments_only_update) else self.only_update_existing,
            })
            res = wiz.action_import_csv()
            if isinstance(res, dict) and res.get('res_id'):
                if res.get('res_model') == 'oulalab.bo.staging.batch':
                    created_batch_ids.append(res['res_id'])
                elif res.get('res_model') == 'oulalab.bo.sync.log':
                    created_log_ids.append(res['res_id'])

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

        return {'type': 'ir.actions.act_window_close'}
