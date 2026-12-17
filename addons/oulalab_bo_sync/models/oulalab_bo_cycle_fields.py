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

import re
from datetime import timedelta

from odoo import api, fields, models

from .bo_sync_rules import CYCLE_EARLY_DAYS, cycle_of_delivery, local_day


def _plan_month_depends(model):
    """Dependencias del Mes del Plan. El vínculo al contrato es un campo de Studio: solo se
    usa si existe (así el módulo también carga en una base sin las personalizaciones)."""
    deps = ['rental_start_date', 'partner_id', 'name', 'is_rental_order', 'is_subscription',
            'x_bo_cycle', 'x_bo_channel']
    f_sub = model._fields.get('x_studio_suscripcion_id')
    if f_sub is not None and f_sub.type == 'many2one' and f_sub.comodel_name == 'sale.order':
        deps += ['x_studio_suscripcion_id', 'x_studio_suscripcion_id.start_date',
                 'x_studio_suscripcion_id.name']
    if 'x_studio_ciclo' in model._fields:
        deps.append('x_studio_ciclo')
    return deps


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

    # --- Mes del contrato OULAPLAN al que pertenece la orden (17-dic-2026) -----
    # Código "SOP<n° del contrato>-M<mes>": SOP04087-M002 es el 2.º mes del OULAPLAN-...-04087.
    # Sale de la malla del contrato (su día de cobro), sin importar el estado de la orden: la
    # Inicial y el Swap de un mismo mes (y una orden cancelada de ese mes) llevan el mismo código.
    x_bo_plan_month = fields.Integer(
        string='N° Mes del Plan',
        compute='_compute_bo_plan_month', store=True, copy=False,
    )
    x_bo_plan_month_code = fields.Char(
        string='Mes del Plan',
        compute='_compute_bo_plan_month', store=True, copy=False, index=True,
        help='Mes del contrato OULAPLAN al que pertenece la orden (p. ej. SOP04087-M002 = 2.º mes '
             'del OULAPLAN-...-04087), según el día de cobro del contrato. Una entrega hasta 5 '
             'días antes del cobro cuenta para el mes que viene.',
    )

    def _bo_plan_contract(self, day):
        """Contrato OULAPLAN de la orden para numerar sus meses.

        Es el vinculado en la orden, salvo que parta más de 5 días después de la orden (quedó
        apuntando a un contrato posterior del cliente): entonces, el último contrato del cliente
        que ya había partido.
        """
        self.ensure_one()
        order = self.sudo()
        contract = order.x_studio_suscripcion_id if 'x_studio_suscripcion_id' in order._fields else order.browse()
        early = timedelta(days=CYCLE_EARLY_DAYS)
        if contract and contract.start_date and day and contract.start_date - day <= early:
            return contract
        if not order.partner_id or not day:
            return contract
        previous = order.search([
            ('name', '=ilike', 'OULAPLAN-%'),
            ('partner_id', '=', order.partner_id.id),
            ('start_date', '!=', False),
            ('start_date', '<=', day + early),
        ], order='start_date desc, id desc', limit=1)
        return previous or contract

    @api.depends(_plan_month_depends)
    def _compute_bo_plan_month(self):
        for order in self:
            month, code = 0, False
            day = local_day(order.rental_start_date)
            if order.is_rental_order and not order.is_subscription and day \
                    and not order._bo_is_btl_order(order):
                contract = order._bo_plan_contract(day)
                if contract and contract.start_date:
                    month = cycle_of_delivery(contract.start_date, day) + 1
                    found = re.search(r'(\d+)\s*$', contract.name or '')
                    number = found.group(1) if found else str(contract.id)
                    code = f"SOP{number}-M{month:03d}"
            order.x_bo_plan_month = month
            order.x_bo_plan_month_code = code
