from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    buk_salary_journal_id = fields.Many2one(
        'account.journal',
        string='Diario de Remuneraciones (BUK)',
        domain="[('type', '=', 'general')]",
    )
    sii_purchase_journal_id = fields.Many2one(
        'account.journal',
        string='Diario de Compras SII',
        domain="[('type', '=', 'purchase')]",
    )
    sii_sale_journal_id = fields.Many2one(
        'account.journal',
        string='Diario de Ventas SII',
        domain="[('type', '=', 'sale')]",
    )
    sii_bhe_journal_id = fields.Many2one(
        'account.journal',
        string='Diario Boletas de Honorarios (BHE)',
        domain="[('type', '=', 'purchase')]",
    )
    sii_default_expense_account_id = fields.Many2one(
        'account.account',
        string='Cuenta de Gasto por Defecto (Compras SII)',
    )
    sii_default_income_account_id = fields.Many2one(
        'account.account',
        string='Cuenta de Ingreso por Defecto (Ventas SII)',
    )
    sii_default_bhe_account_id = fields.Many2one(
        'account.account',
        string='Cuenta de Gasto Honorarios (BHE)',
    )
    sii_purchase_vat_tax_id = fields.Many2one(
        'account.tax',
        string='Impuesto IVA Compras (19%)',
        domain="[('type_tax_use', '=', 'purchase')]",
    )
    sii_sale_vat_tax_id = fields.Many2one(
        'account.tax',
        string='Impuesto IVA Ventas (19%)',
        domain="[('type_tax_use', '=', 'sale')]",
    )
    sii_bhe_retention_tax_id = fields.Many2one(
        'account.tax',
        string='Impuesto Retención Honorarios (BHE)',
        domain="[('type_tax_use', '=', 'purchase')]",
    )
    # Mercado Pago Settlement
    mp_bank_journal_id = fields.Many2one(
        'account.journal',
        string='Diario Banco Mercado Pago',
        domain="[('type', '=', 'bank')]",
        help='Diario bancario donde se cargarán las líneas de extracto de settlement_v2 para conciliación.',
    )
    # Integración API externa (SimpleAPI-RCV)
    sii_api_provider = fields.Selection(
        [
            ('none', 'Solo importación manual CSV'),
            ('simpleapi', 'SimpleAPI-RCV (Clave SII)'),
        ],
        string='Proveedor API SII',
        default='none',
    )
    sii_api_base_url = fields.Char(
        string='URL Base API SII',
        default='https://servicios.simpleapi.cl',
    )
    sii_api_key = fields.Char(string='API Key (SimpleAPI)')
    sii_auth_rut = fields.Char(
        string='RUT Usuario Autorizado SII',
        help='RUT del representante o usuario autorizado ante el SII (ej: 12345678-9).',
    )
    sii_auth_password = fields.Char(string='Clave Tributaria SII')


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    buk_salary_journal_id = fields.Many2one(
        related='company_id.buk_salary_journal_id', readonly=False
    )
    sii_purchase_journal_id = fields.Many2one(
        related='company_id.sii_purchase_journal_id', readonly=False
    )
    sii_sale_journal_id = fields.Many2one(
        related='company_id.sii_sale_journal_id', readonly=False
    )
    sii_bhe_journal_id = fields.Many2one(
        related='company_id.sii_bhe_journal_id', readonly=False
    )
    sii_default_expense_account_id = fields.Many2one(
        related='company_id.sii_default_expense_account_id', readonly=False
    )
    sii_default_income_account_id = fields.Many2one(
        related='company_id.sii_default_income_account_id', readonly=False
    )
    sii_default_bhe_account_id = fields.Many2one(
        related='company_id.sii_default_bhe_account_id', readonly=False
    )
    sii_purchase_vat_tax_id = fields.Many2one(
        related='company_id.sii_purchase_vat_tax_id', readonly=False
    )
    sii_sale_vat_tax_id = fields.Many2one(
        related='company_id.sii_sale_vat_tax_id', readonly=False
    )
    sii_bhe_retention_tax_id = fields.Many2one(
        related='company_id.sii_bhe_retention_tax_id', readonly=False
    )
    mp_bank_journal_id = fields.Many2one(
        related='company_id.mp_bank_journal_id', readonly=False
    )
    sii_api_provider = fields.Selection(
        related='company_id.sii_api_provider', readonly=False
    )
    sii_api_base_url = fields.Char(
        related='company_id.sii_api_base_url', readonly=False
    )
    sii_api_key = fields.Char(
        related='company_id.sii_api_key', readonly=False
    )
    sii_auth_rut = fields.Char(
        related='company_id.sii_auth_rut', readonly=False
    )
    sii_auth_password = fields.Char(
        related='company_id.sii_auth_password', readonly=False
    )
