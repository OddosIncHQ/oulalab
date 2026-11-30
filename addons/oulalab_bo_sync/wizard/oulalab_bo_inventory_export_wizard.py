import base64
import csv
import io
from odoo import fields, models


class OulalabBoInventoryExportWizard(models.TransientModel):
    _name = 'oulalab.bo.inventory.export.wizard'
    _description = 'Exportar y Sincronizar Disponibilidad / Reservas hacia BackOffice'

    update_odoo_fields = fields.Boolean(
        string='Actualizar Estado Operativo BO en fichas de producto Odoo',
        default=True,
    )
    csv_data = fields.Binary(string='Archivo CSV para Importar en BO', readonly=True)
    csv_filename = fields.Char(string='Nombre Archivo', readonly=True)
    summary_text = fields.Text(string='Resumen de Sincronización', readonly=True)

    def action_generate_bo_inventory_csv(self):
        self.ensure_one()
        ProductTmpl = self.env['product.template']
        rows, updated_units = ProductTmpl._compute_bo_variant_inventory_rows(
            update_odoo_status=self.update_odoo_fields
        )

        buf = io.StringIO()
        writer = csv.DictWriter(
            buf,
            fieldnames=['sku', 'garment_name', 'variant_title', 'stocked', 'reserved', 'in_stock'],
            lineterminator='\n',
        )
        writer.writeheader()
        total_stocked = 0
        total_reserved = 0
        total_in_stock = 0

        for r in sorted(rows, key=lambda x: x['sku']):
            writer.writerow(r)
            total_stocked += r['stocked']
            total_reserved += r['reserved']
            total_in_stock += r['in_stock']

        today_str = fields.Date.context_today(self).strftime('%Y-%m-%d')
        fname = f"inventory-bo-sync-{today_str}.csv"
        b64 = base64.b64encode(buf.getvalue().encode('utf-8-sig'))

        summary = (
            f"Variantes BO exportadas: {len(rows)}\n"
            f"Total unidades físicas en circuito (stocked): {total_stocked}\n"
            f"Disponibles en Bod Shw Rm (in_stock): {total_in_stock}\n"
            f"Reservadas / En arriendo / En proceso (reserved): {total_reserved}\n"
            f"Fichas individuales actualizadas en Odoo: {updated_units}"
        )

        self.write({
            'csv_data': b64,
            'csv_filename': fname,
            'summary_text': summary,
        })
        return {
            'type': 'ir.actions.act_window',
            'name': 'Sincronizar Disponibilidad y Reservas BO',
            'res_model': 'oulalab.bo.inventory.export.wizard',
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }
