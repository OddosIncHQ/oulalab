from odoo import fields, models


class AccountBankStatementLine(models.Model):
    _inherit = 'account.bank.statement.line'

    # EXTERNAL_REFERENCE del movimiento en el Reporte de Liberaciones de Mercado Pago (la carga
    # la guarda en los cobros y devoluciones). Un cobro Book The Look la trae con el ID del pago
    # en BO, que BO guarda en la reserva: con ella el panel de boletas calza el pago con su
    # reserva por referencia, no por monto.
    x_mp_external_ref = fields.Char(
        string='Referencia externa Mercado Pago', index='btree_not_null', copy=False, readonly=True)
