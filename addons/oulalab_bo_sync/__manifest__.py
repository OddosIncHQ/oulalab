{
    'name': 'OulaLab BackOffice CSV & Webhook Sync',
    'version': '19.0.16.5.9',
    'category': 'Sales/CRM',
    'summary': 'Sincronización BO OulaLab <-> Odoo 19 con Staging, Operaciones TCN/BTL, Mapa de Rutas, Consola QR Móvil, Investor Dashboard y Auditoría Cross-Sistema',
    'description': '''
Módulo de integración para Odoo 19 Enterprise donde el BackOffice (BO) de OulaLab sincroniza datos (vía CSV/XLSX o Webhook)
con Bandeja de Revisión Previa (Staging), motor de validaciones e incongruencias, conciliación tributaria SII/MP y exportación
de disponibilidad/reservas de prendas individuales en base a su ubicación física real (Bod Shw Rm vs OPR/Alquileres).
Protege fechas de suscripción existentes en Odoo, filtra pagos de ajuste/no reales del BO, incorpora vistas operativas
separadas para TCN y BTL con estados de color, Gantt, Mapa interactivo con rutas óptimas (Mapbox/Google Maps) y Hub fijo,
Consola QR Móvil para operarios (Inventario unitario sin series duplicadas, Picking TCN/BTL, 5asec y Reparaciones),
agenda diaria, limpieza automática de operaciones residuales, bloqueo de facturación en arriendos cubiertos por suscripción,
productos de tarifas/multas, autocompletado de metadatos de catálogo, Investor Dashboard conectado a Contabilidad y
Auditoría Cross-Sistema (Odoo / BO / SII / Mercado Pago).
    ''',
    'author': 'OulaLab Tech',
    'website': 'https://www.oulalab.com',
    'license': 'LGPL-3',
    'depends': [
        'base',
        'base_geolocalize',
        'crm',
        'calendar',
        'appointment',
        'product',
        'stock',
        'stock_barcode',
        'account',
        'sale_management',
        'sale_subscription',
        'sale_renting',
        'sale_renting_crm',
        'web_gantt',
        'web_map',
        'spreadsheet_dashboard',
    ],
    'data': [
        'security/ir.model.access.csv',
        'data/oulalab_bo_mapping_data.xml',
        'data/ir_cron_data.xml',
        'data/rental_fee_products_data.xml',
        'views/oulalab_bo_mapping_views.xml',
        'views/oulalab_bo_outbound_views.xml',
        'views/oulalab_bo_staging_views.xml',
        'views/oulalab_bo_sync_log_views.xml',
        'views/appointment_calendar_views.xml',
        'views/bo_sync_views.xml',
        'views/res_partner_views.xml',
        'views/product_template_views.xml',
        'views/sale_order_views.xml',
        'views/account_move_views.xml',
        'views/rental_operations_views.xml',
        'views/rental_route_planner_views.xml',
        'views/barcode_operator_views.xml',
        'views/location_qr_report.xml',
        'views/investor_dashboard_views.xml',
        'views/audit_inconsistency_views.xml',
        'wizard/oulalab_bo_import_wizard_views.xml',
        'wizard/oulalab_bo_export_wizard_views.xml',
        'wizard/bo_cycle_import_wizard_views.xml'
        'views/menu_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'oulalab_bo_sync/static/src/route_planner/route_planner.js',
            'oulalab_bo_sync/static/src/route_planner/route_planner.xml',
            'oulalab_bo_sync/static/src/barcode_operator/barcode_operator.js',
            'oulalab_bo_sync/static/src/barcode_operator/barcode_operator.xml',
        ],
    },
    'installable': True,
    'application': True,
}
