"""Homologa el campo Marca (x_studio_marca) de las prendas existentes.

Aplica la misma regla que desde esta versión usa toda escritura del campo
(models/product_brand.py): nombre propio por palabra, siglas en mayúsculas y una sola
forma por marca. No encola actualizaciones hacia BO: solo cambia cómo se escribe la
marca en Odoo.
"""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['product.template'].action_oulalab_homologar_marcas()
