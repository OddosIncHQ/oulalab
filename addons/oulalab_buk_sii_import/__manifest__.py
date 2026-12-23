{
    'name': 'Oulalab - Importador BUK, SII (RCV/BHE/DTE XML) y Mercado Pago',
    'version': '1.10.0',
    'category': 'Accounting/Localizations',
    'summary': 'Importa remuneraciones BUK (.xlsx), SII RCV (.csv) / BHE (.xls) / DTE recibidos (.xml/.zip) y Mercado Pago (settlement_v2.csv y cartola: Reporte de Liberaciones)',
    'description': '''
        Módulo para automatizar la contabilidad en Chile:
        - Importación de Centralización Contable exportada desde BUK (.xlsx), generando un asiento contable por trabajador.
        - Importación de Registros de Compra y Venta (RCV) del SII (.csv).
        - Importación del Informe Mensual de Boletas de Honorarios Recibidas del SII (.xls en formato HTML),
          omitiendo boletas anuladas y aplicando retención solo cuando Retenido > 0.
        - Recepción e importación de DTE recibidos en formato XML (EnvioDTE / DTE individual o .zip con múltiples XML),
          creando facturas/notas de crédito de proveedor con detalle línea por línea y adjuntando el XML original.
        - Importación de Reporte de Liquidaciones Mercado Pago (settlement_v2-*.csv) para complementar pagos y conciliar.
        - Cartola de Mercado Pago desde el Reporte de Liberaciones: crea en el diario bancario MP solo los movimientos que faltan (cobros con su comisión, devoluciones, pagos, préstamos, retiros) y cuadra el saldo.
          Guarda la referencia externa de Mercado Pago en cada cobro y devolución, también en los ya cargados.
        - Integración opcional vía API (SimpleAPI-RCV) con sincronización manual y automática (cron).
        - Boletas por emitir: lista de borradores de boleta y órdenes pagadas sin boleta, con los datos en el formato
          del portal de boletas de Mercado Pago listos para copiar, y el estado del pago de cada una según los
          pagos registrados en Odoo (cartola de Mercado Pago y banco), un pago por período y en orden.
          En Book The Look, el cobro de la reserva se busca por su referencia de pago (nunca por monto).
        - Emisión de boletas en el portal de Mercado Pago: las boletas listas se aprueban en Odoo; en modo
          asistido, el asistente del iPad (scripts/boletas_mp_robot/ipad) llena el formulario del portal, la
          persona emite y el folio vuelve a Odoo, que publica el borrador y le asocia el pago que le corresponde.
          (El robot de una VM queda para pruebas.)
        - Compatible con localización chilena (l10n_cl, l10n_cl_edi) y campos de oulalab_bo_sync / Odoo Studio.
    ''',
    'author': 'Oulalab Chile SpA',
    'license': 'LGPL-3',
    'depends': [
        'account',
        'analytic',
        'mail',
        'l10n_cl',
        'l10n_latam_invoice_document',
        'oulalab_bo_sync',  # define los campos x_bo_* de account.move que este módulo completa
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
        'views/dte_xml_import_wizard_views.xml',
        'views/mp_settlement_import_wizard_views.xml',
        'views/account_daily_import_wizard_views.xml',
        'views/menus.xml',
        'views/boleta_pendiente_views.xml',
        'views/boleta_robot_views.xml',
        'data/ir_cron_data.xml',
        'data/boleta_robot_data.xml',
    ],
    'installable': True,
    'application': False,
}
