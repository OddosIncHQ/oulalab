import base64
import csv
from datetime import datetime
import io
from odoo import fields, models
from odoo.exceptions import UserError


class OulalabBoCycleImportWizard(models.TransientModel):
    _name = 'oulalab.bo.cycle.import.wizard'
    _description = 'Asistente de Sincronización CSV BO (Ciclos OULAPLAN + BTL)'

    csv_file = fields.Binary(string='Archivo CSV de Pedidos BO', required=True)
    csv_filename = fields.Char(string='Nombre del archivo')
    filter_email = fields.Char(
        string='Filtrar por Email (Opcional)',
        help='Útil para probar con una sola clienta (ej. Andrea Byers) antes de correr todo el archivo.',
    )
    include_btl = fields.Boolean(
        string='Sincronizar órdenes BTL (sin exigir OULAPLAN)',
        default=True,
    )
    result_log = fields.Text(string='Resultado de la sincronización', readonly=True)

    def _parse_iso_datetime(self, raw_val):
        val = (raw_val or '').strip()
        if not val:
            return False
        val = val.replace('Z', '').split('.')[0].replace('T', ' ')
        for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
            try:
                return datetime.strptime(val, fmt)
            except ValueError:
                continue
        return False

    def _parse_float_list(self, raw_val, default_val=1.0):
        out = []
        for x in (raw_val or '').split(';'):
            x = x.strip()
            if not x:
                continue
            try:
                out.append(float(x))
            except ValueError:
                out.append(default_val)
        return out

    def action_run_sync(self):
        self.ensure_one()
        if not self.csv_file:
            raise UserError('Debes cargar un archivo CSV de pedidos de BO.')

        raw_bytes = base64.b64decode(self.csv_file)
        text = raw_bytes.decode('utf-8-sig', errors='replace')
        reader = csv.DictReader(io.StringIO(text))

        bo_rows = []
        for r in reader:
            bo_rows.append({
                'bo_order_ref': (r.get('Código del pedido') or '').strip(),
                'bo_internal_id': (r.get('ID interno') or '').strip(),
                'email': (r.get('Email del cliente') or '').strip().lower(),
                'customer_name': (r.get('Nombre del cliente') or '').strip(),
                'bo_channel': (r.get('Canal') or '').strip(),
                'date_created': self._parse_iso_datetime(r.get('Fecha de creación')),
                'skus': [s.strip() for s in (r.get('SKUs de ítems') or '').split(';') if s.strip()],
                'item_names': [n.strip() for n in (r.get('Nombres de ítems') or '').split(';') if n.strip()],
                'qtys': self._parse_float_list(r.get('Cantidades por ítem'), default_val=1.0),
                'prices': self._parse_float_list(r.get('Precio unitario por ítem (CLP)'), default_val=0.0),
            })

        summary = self.env['oulalab.bo.cycle.sync'].process_bo_csv_rows(
            bo_rows=bo_rows,
            filter_email=self.filter_email,
            include_btl=self.include_btl,
        )

        self.result_log = (
            f"Filas leídas del CSV: {summary['total_rows']}\n"
            f"Omitidas (Pruebas/Internos): {summary['skip_test']}\n"
            f"Omitidas (Sin OULAPLAN y no BTL): {summary['skip_no_plan']}\n"
            f"--- BTL (sin exigir plan) ---\n"
            f"  Vinculadas a manuales: {summary['btl_linked']}\n"
            f"  Creadas nuevas: {summary['btl_created']}\n"
            f"  Ya existentes: {summary['btl_kept']}\n"
            f"--- TCN / OULAPLAN ---\n"
            f"  Suscripciones procesadas: {summary['tcn_subs_processed']}\n"
            f"  Órdenes manuales vinculadas a BO: {summary['tcn_linked']}\n"
            f"  Órdenes ya existentes mantenidas: {summary['tcn_kept']}\n"
            f"  Extensiones de fecha aplicadas: {summary['tcn_extended']}\n"
            f"  Auxiliares EXTENSION-PERIODO creadas: {summary['tcn_aux_extension']}\n"
            f"  Auxiliares BENEFICIO-NO-USADO creadas: {summary['tcn_aux_unused']}\n"
        )

        return {
            'type': 'ir.actions.act_window',
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }
