"""Borra el descuento 100% por defecto global de las líneas de venta.

El 01-dic-2026 se creó un ir.default "Descuento (%) de línea de venta = 100" sin
usuario ni condición. Odoo lo aplica a toda línea de venta nueva, también a los
contratos de suscripción (OULAPLAN-*) y a las órdenes BTL, cuyas facturas salían con
100% de descuento. Desde esta versión el 100% lo pone el código solo en los arriendos
de plan (models/sale_order_line_discount.py), así que el valor global sobra.

Solo se borran los valores globales (sin usuario ni condición) iguales a 100.
"""
import json
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def _as_float(raw):
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        value = raw
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    field = env['ir.model.fields']._get('sale.order.line', 'discount')
    if not field:
        return
    defaults = env['ir.default'].search([
        ('field_id', '=', field.id),
        ('user_id', '=', False),
        ('condition', '=', False),
    ])
    stale = defaults.filtered(lambda d: _as_float(d.json_value) == 100.0)
    if stale:
        _logger.info(
            "oulalab_bo_sync: se borra el descuento 100%% por defecto global de "
            "sale.order.line (ir.default %s); ahora solo aplica a arriendos de plan.",
            stale.ids,
        )
        stale.unlink()
