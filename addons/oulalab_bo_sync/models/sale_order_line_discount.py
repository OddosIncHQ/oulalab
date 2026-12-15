"""Descuento por defecto de las líneas de venta de OulaLab.

Las órdenes de arriendo de plan (RO-*, línea TCN) valen $0: la suscripción OULAPLAN-*
ya cobra el servicio, así que sus líneas llevan 100% de descuento sobre el precio de
lista (se conserva el valor que la suscripción está cubriendo).

Hasta dic-2026 ese 100% venía de un valor por defecto global de Odoo (ir.default de
``sale.order.line.discount``), que también se aplicaba a los contratos de suscripción
y a las órdenes BTL, cuyas facturas salían con 100% de descuento. Esta regla lo
reemplaza y solo aplica a los arriendos de plan; la migración 19.0.16.16.16 borra el
valor por defecto global.
"""
import re

from odoo import models

PLAN_RENTAL_DISCOUNT = 100.0
_BTL_PREFIXES = ('BTL', 'BLT')
_BTL_TOKEN = re.compile(r'(?<![a-z])(btl|blt)(?![a-z])')


def _has_btl_token(value):
    return bool(_BTL_TOKEN.search(str(value or '').lower()))


class SaleOrderPlanRentalDiscount(models.Model):
    _inherit = 'sale.order'

    def _oulalab_is_btl_rental(self):
        """Orden Book The Look: arriendo puntual que se cobra (no lo cubre un plan)."""
        self.ensure_one()
        if (self.name or '').strip().upper().startswith(_BTL_PREFIXES):
            return True
        for fname in ('x_studio_ciclo', 'x_bo_cycle'):
            if fname in self._fields and str(self[fname] or '').strip().upper() in _BTL_PREFIXES:
                return True
        for fname in ('x_bo_channel', 'bo_channel'):
            if fname in self._fields and _has_btl_token(self[fname]):
                return True
        if 'sale_order_template_id' in self._fields and self.sale_order_template_id:
            return _has_btl_token(self.sale_order_template_id.name)
        return False

    def _oulalab_is_plan_rental(self):
        """Arriendo de plan: orden de alquiler que no es contrato de suscripción ni BTL."""
        self.ensure_one()
        if not ('is_rental_order' in self._fields and self.is_rental_order):
            return False
        if 'is_subscription' in self._fields and self.is_subscription:
            return False
        if 'plan_id' in self._fields and self.plan_id:
            return False
        return not self._oulalab_is_btl_rental()


class SaleOrderLinePlanRentalDiscount(models.Model):
    _inherit = 'sale.order.line'

    def _oulalab_gets_plan_rental_discount(self):
        self.ensure_one()
        if self.display_type or not self.product_id or not self.order_id:
            return False
        # Recompensas de fidelización y componentes de combo calculan su propio descuento.
        if 'reward_id' in self._fields and self.reward_id:
            return False
        if 'combo_item_id' in self._fields and self.combo_item_id:
            return False
        return self.order_id._oulalab_is_plan_rental()

    def _compute_discount(self):
        """Descuento estándar de Odoo; en arriendos de plan, 100% por defecto.

        Corre al crear la línea sin descuento explícito y al cambiar producto, unidad o
        cantidad, igual que el cálculo estándar. Un descuento escrito a mano o enviado
        al crear la línea se respeta.
        """
        super()._compute_discount()
        for line in self:
            if line._oulalab_gets_plan_rental_discount():
                line.discount = PLAN_RENTAL_DISCOUNT
