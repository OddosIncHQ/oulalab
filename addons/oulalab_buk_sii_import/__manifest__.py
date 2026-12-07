{
    'name': 'Oulalab - Importador BUK, SII y Mercado Pago',
    'version': '18.0.1.2.0',
    'category': 'Accounting/Localizations',
    'summary': 'Importa remuneraciones BUK (.xlsx), SII RCV (.csv) / BHE (.xls HTML) y Liquidaciones Mercado Pago (settlement_v2.csv)',
    'description': '''
        Módulo para automatizar la contabilidad en Chile:
        - Importación de Centralización Contable exportada desde BUK (.xlsx), generando un asiento contable por trabajador.
        - Importación de Registros de Compra y Venta (RCV) del SII (.csv).
        - Importación del Informe Mensual de Boletas de Honorarios Recibidas del SII (.xls en formato HTML),
          omitiendo boletas anuladas y aplicando retención solo cuando Retenido > 0.
        - Importación de Reporte de Liquidaciones Mercado Pago (settlement_v2-*.csv) para:
          * Complementar datos de pago en facturas/boletas (ID Pago MP, Medio de Pago, N° Operación, Referencia, Suscripción, POS).
          * Crear líneas de extracto bancario en el diario Mercado Pago (con opción de separar comisiones MP para conciliación 1:1).
        - Integración opcional vía API (SimpleAPI-RCV) con sincronización manual y automática (cron).
        - Compatible con localización chilena (l10n_cl, l10n_cl_edi) y campos de oulalab_bo_sync / Odoo Studio.
    ''',
    'author': 'Oulalab Chile SpA',
    'license': 'LGPL-3',
    'depends': [
        'account',
        'analytic',
        'l10n_cl',
        'l10n_latam_invoice_document',
    ],
    'external_dependencies': {
        'python': ['openpyxl', 'requests'],
    },
    'data': [
        'security/ir.model.access.csv',
        'views/buk_mapping_views.xml',
        'views/res_config_settings_views.xml',
        'views/buk_import_wizard_views.xml',
        'views/sii_rcv_import_wizard_views.xml',
        'views/mp_settlement_import_wizard_views.xml',
        'views/menus.xml',
        'data/ir_cron_data.xml',
    ],
    'installable': True,
    'application': False,
}
