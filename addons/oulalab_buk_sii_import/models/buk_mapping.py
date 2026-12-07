from odoo import api, fields, models


class BukAccountMapping(models.Model):
    _name = 'buk.account.mapping'
    _description = 'Mapeo de Cuentas Contables BUK a Odoo'
    _order = 'buk_account_code, id'

    company_id = fields.Many2one(
        'res.company',
        string='Compañía',
        required=True,
        default=lambda self: self.env.company,
    )
    buk_account_code = fields.Char(
        string='Cuenta Contable BUK',
        required=True,
        help='Código numérico o texto de la columna CUENTA CONTABLE en el Excel de BUK (ej: 1, 2, 5, 8, 12, 30).',
    )
    concept_pattern = fields.Char(
        string='Patrón de Concepto (opcional)',
        help='Si se indica, se prioriza este mapeo cuando DESCRIPCIÓN CONCEPTO contiene este texto.',
    )
    account_id = fields.Many2one(
        'account.account',
        string='Cuenta Contable Odoo',
        required=True,
        domain="[('company_ids', 'in', company_id)]",
    )
    apply_analytic = fields.Boolean(
        string='Aplicar Distribución Analítica',
        default=True,
        help='Activar para cuentas de gasto (Debe) y desactivar para pasivos (Haber: Cotizaciones, Impuesto, Sueldo por Pagar).',
    )
    active = fields.Boolean(default=True)

    _sql_constraints = [
        (
            'unique_buk_code_pattern',
            'unique(company_id, buk_account_code, concept_pattern)',
            'Ya existe un mapeo para esta Cuenta Contable BUK y patrón de concepto en la compañía.',
        )
    ]


class BukAnalyticMapping(models.Model):
    _name = 'buk.analytic.mapping'
    _description = 'Mapeo Analítico por Trabajador / Centro de Costos BUK'
    _order = 'employee_rut, cost_center'

    company_id = fields.Many2one(
        'res.company',
        string='Compañía',
        required=True,
        default=lambda self: self.env.company,
    )
    employee_rut = fields.Char(
        string='RUT Trabajador (opcional)',
        help='RUT normalizado o con puntos/guion. Tiene prioridad sobre el Centro de Costos.',
    )
    partner_id = fields.Many2one(
        'res.partner',
        string='Contacto (Trabajador)',
        help='Opcional: si se vincula, se usará este contacto en las líneas del asiento.',
    )
    cost_center = fields.Char(
        string='Centro de Costos BUK',
        help='Valor de la columna CENTRO COSTOS en BUK (ej: Oficina Central). Se usa si no hay mapeo específico por RUT.',
    )
    analytic_account_id = fields.Many2one(
        'account.analytic.account',
        string='Cuenta Analítica Odoo',
        required=True,
    )
    active = fields.Boolean(default=True)
