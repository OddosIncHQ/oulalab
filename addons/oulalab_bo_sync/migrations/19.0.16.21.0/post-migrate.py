"""Rellena marca y categoría en las unidades que quedaron sin ellas.

Las filas de inventario de BO no traen marca ni categoría, así que algunas unidades (sobre
todo altas recientes creadas por el sync de inventario) quedaron sin ellas aunque otra unidad
de la misma prenda sí las tiene. Esta migración las completa con la misma regla que ahora usa
el sync (models/product_catalog.py: _bo_inferir_marca_categoria): hereda del maestro de la
prenda y reapunta la categoría a su rama (Book The Look / The Collection) según el SKU. No pisa
lo ya cargado ni encola nada hacia BO.

No alcanza a una prenda cuyas unidades estén TODAS sin categoría (no hay de dónde heredar en
Odoo): esas las completa la próxima corrida del catálogo (upsert_from_bo_garment), que ya trae
la categoría y los estilos desde BackOffice.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    Tmpl = env['product.template']
    if 'x_studio_id_bo_prenda' not in Tmpl._fields:
        return
    huerfanas = Tmpl.search([
        ('rent_ok', '=', True),
        ('x_studio_id_bo_prenda', '!=', False),
        '|', ('categ_id', '=', False), ('x_studio_marca', 'in', (False, '')),
    ])
    rellenadas = 0
    for t in huerfanas:
        sku = t.x_bo_sku or t.default_code or ''
        inf = Tmpl._bo_inferir_marca_categoria(t.x_studio_id_bo_prenda, sku)
        parche = {}
        if inf.get('categ_id') and not t.categ_id:
            parche['categ_id'] = inf['categ_id']
        if inf.get('x_studio_marca') and not t.x_studio_marca:
            parche['x_studio_marca'] = inf['x_studio_marca']
        if (inf.get('x_studio_nombre_marca_grupo_industrial')
                and not t.x_studio_nombre_marca_grupo_industrial):
            parche['x_studio_nombre_marca_grupo_industrial'] = inf['x_studio_nombre_marca_grupo_industrial']
        if parche:
            t.with_context(skip_bo_outbound=True).write(parche)
            rellenadas += 1
    _logger.info("oulalab_bo_sync: marca/categoría rellenada en %s de %s unidades sin dato", rellenadas, len(huerfanas))
