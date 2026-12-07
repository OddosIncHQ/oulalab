# -*- coding: utf-8 -*-
"""
Campos de módulo para la malla de ciclos y el ciclo de arriendo.

Se definen en el MÓDULO (no en Studio) para no depender de campos manuales.
Reemplazan a los equivalentes de Studio (ver CONSOLIDACION_CAMPOS_STUDIO.md):
    x_studio_rental_period   -> x_bo_malla_start / x_bo_malla_end
    x_studio_ciclo           -> x_bo_cycle
    x_studio_orden_anterior  -> x_bo_prev_order_id

El motor (oulalab.bo.cycle.sync) escribe en estos campos de módulo como fuente
de verdad y, durante la transición, refleja también en los x_studio_* si existen,
para no romper vistas/reportes heredados.

Agregar en models/__init__.py:
    from . import oulalab_bo_cycle_fields
"""

from odoo import fields, models


class SaleOrderBoCycle(models.Model):
    _inherit = 'sale.order'

    # --- Malla teórica del plan (rango calculado desde el primer pago) --------
    x_bo_malla_start = fields.Datetime(
        string='Inicio Malla Plan',
        help='Inicio TEÓRICO del bloque de la malla (primer pago + buffer, '
             'ajustado a día hábil). No es la fecha real del arriendo.',
        copy=False, index=True,
    )
    x_bo_malla_end = fields.Datetime(
        string='Fin Malla Plan',
        help='Fin TEÓRICO del bloque de la malla. Las fechas reales van en '
             'rental_start_date / rental_return_date.',
        copy=False,
    )

    # --- Ciclo de arriendo (reemplaza x_studio_ciclo) -------------------------
    x_bo_cycle = fields.Selection(
        selection=[
            ('Orden Inicial', 'Orden Inicial'),
            ('Swap', 'Swap'),
            ('BLT', 'BLT'),
        ],
        string='Ciclo (BO)',
        copy=False, index=True,
    )

    # --- Orden anterior del mismo ciclo (reemplaza x_studio_orden_anterior) ---
    x_bo_prev_order_id = fields.Many2one(
        'sale.order',
        string='Orden Anterior (BO)',
        ondelete='set null',
        copy=False,
    )
