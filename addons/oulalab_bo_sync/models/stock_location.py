from odoo import api, models


class StockLocation(models.Model):
    _inherit = 'stock.location'

    @api.depends('name', 'complete_name', 'usage')
    def _compute_display_name(self):
        for loc in self:
            if loc.usage == 'internal':
                loc.display_name = loc.name
            else:
                loc.display_name = loc.complete_name
