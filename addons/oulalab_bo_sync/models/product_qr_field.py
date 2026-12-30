# -*- coding: utf-8 -*-
import base64
import logging
from odoo import api, fields, models

_logger = logging.getLogger(__name__)


class ProductProductQR(models.Model):
    _inherit = 'product.product'

    x_bo_qr_image = fields.Image(
        string='QR',
        compute='_compute_bo_qr_image',
        store=True,
        max_width=128,
        max_height=128,
    )

    @api.depends('default_code', 'barcode')
    def _compute_bo_qr_image(self):
        Report = self.env['ir.actions.report']
        for prod in self:
            code = (prod.default_code or prod.barcode or '').strip()
            if not code:
                prod.x_bo_qr_image = False
                continue
            try:
                png_bytes = Report.barcode('QR', code, width=128, height=128)
                prod.x_bo_qr_image = base64.b64encode(png_bytes)
            except Exception as exc:
                _logger.warning("No se pudo generar QR para %s (%s): %s", prod.id, code, exc)
                prod.x_bo_qr_image = False


class SaleOrderLineQR(models.Model):
    _inherit = 'sale.order.line'

    x_bo_product_qr = fields.Image(
        related='product_id.x_bo_qr_image',
        string='QR',
        readonly=True,
    )


class StockMoveQR(models.Model):
    _inherit = 'stock.move'

    x_bo_product_qr = fields.Image(
        related='product_id.x_bo_qr_image',
        string='QR',
        readonly=True,
    )
