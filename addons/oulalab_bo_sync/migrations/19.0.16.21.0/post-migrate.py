"""Deja la categoría de cada prenda ligada por el ID de BO y rellena las huérfanas.

Dos pasos, ambos sin pisar lo ya cargado ni encolar nada hacia BO:

1. Guarda en ``x_bo_category_uuid`` de cada prenda que ya tiene categoría el ID de BO de esa
   categoría (de ``x_bo_category_uuid`` o de la lista ``x_studio_id_bo_categoria``). Así la
   prenda queda ligada por ID y el enlace sobrevive a cambios de SKU o a reclasificar las
   categorías en Odoo.

2. Rellena marca y categoría en las unidades que quedaron sin ellas, heredando de otra unidad
   de la misma prenda (``_bo_inferir_marca_categoria``), ligando la categoría por el ID de BO.
   Una prenda cuyas unidades estén TODAS sin categoría no tiene de dónde heredar en Odoo: esas
   las completa la próxima corrida del catálogo (``upsert_from_bo_garment``).
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def _bo_uuid_de_categoria(categ):
    if not categ:
        return ''
    if categ.x_bo_category_uuid:
        return categ.x_bo_category_uuid.strip()
    for u in (getattr(categ, 'x_studio_id_bo_categoria', '') or '').split(','):
        if u.strip():
            return u.strip()
    return ''


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    Tmpl = env['product.template']
    if 'x_bo_category_uuid' not in Tmpl._fields:
        return

    # 1. Guardar el ID de BO de la categoría y de la marca actuales en las prendas que aún no
    #    los tienen, para que queden ligadas por ID (sobrevive a cambios de SKU/sigla y a
    #    reclasificar en Odoo).
    ligadas = 0
    con_categoria = Tmpl.search([('categ_id', '!=', False), ('x_bo_category_uuid', 'in', (False, ''))])
    for t in con_categoria:
        uuid = _bo_uuid_de_categoria(t.categ_id)
        if uuid:
            t.with_context(skip_bo_outbound=True).write({'x_bo_category_uuid': uuid})
            ligadas += 1
    marcas_ligadas = 0
    if 'x_studio_nombre_marca_grupo_industrial' in Tmpl._fields:
        con_marca = Tmpl.search([
            ('x_studio_nombre_marca_grupo_industrial', '!=', False),
            ('x_bo_brand_uuid', 'in', (False, '')),
        ])
        for t in con_marca:
            partner = t.x_studio_nombre_marca_grupo_industrial
            uuid = partner.x_bo_brand_uuid if 'x_bo_brand_uuid' in partner._fields else False
            if uuid:
                t.with_context(skip_bo_outbound=True).write({'x_bo_brand_uuid': uuid})
                marcas_ligadas += 1

    # 2. Rellenar marca y categoría en las unidades sin dato, heredando de una unidad hermana.
    if 'x_studio_id_bo_prenda' not in Tmpl._fields:
        _logger.info(
            "oulalab_bo_sync: %s prendas ligadas por ID de categoría y %s por ID de marca",
            ligadas, marcas_ligadas)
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
        if inf.get('x_bo_category_uuid') and not t.x_bo_category_uuid:
            parche['x_bo_category_uuid'] = inf['x_bo_category_uuid']
        if inf.get('x_bo_brand_uuid') and not t.x_bo_brand_uuid:
            parche['x_bo_brand_uuid'] = inf['x_bo_brand_uuid']
        if inf.get('x_studio_marca') and not t.x_studio_marca:
            parche['x_studio_marca'] = inf['x_studio_marca']
        if (inf.get('x_studio_nombre_marca_grupo_industrial')
                and not t.x_studio_nombre_marca_grupo_industrial):
            parche['x_studio_nombre_marca_grupo_industrial'] = inf['x_studio_nombre_marca_grupo_industrial']
        if parche:
            t.with_context(skip_bo_outbound=True).write(parche)
            rellenadas += 1
    _logger.info(
        "oulalab_bo_sync: %s prendas ligadas por ID de categoría, %s por ID de marca; "
        "marca/categoría rellenada en %s de %s sin dato",
        ligadas, marcas_ligadas, rellenadas, len(huerfanas))
