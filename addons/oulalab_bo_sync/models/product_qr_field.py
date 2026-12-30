# -*- coding: utf-8 -*-
import base64
from odoo import api, fields, models


class ProductTemplateQR(models.Model):
    _inherit = 'product.template'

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
        for tmpl in self:
            code = (tmpl.default_code or tmpl.barcode or '').strip()
            if code:
                try:
                    png_bytes = Report.barcode('QR', code, width=128, height=128)
                    tmpl.x_bo_qr_image = base64.b64encode(png_bytes)
                except Exception:
                    tmpl.x_bo_qr_image = False
            else:
                tmpl.x_bo_qr_image = False


class SaleOrderLineQR(models.Model):
    _inherit = 'sale.order.line'

    x_bo_product_qr = fields.Image(
        related='product_id.product_tmpl_id.x_bo_qr_image',
        string='QR',
        readonly=True,
    )


class StockMoveQR(models.Model):
    _inherit = 'stock.move'

    x_bo_product_qr = fields.Image(
        related='product_id.product_tmpl_id.x_bo_qr_image',
        string='QR',
        readonly=True,
    )
