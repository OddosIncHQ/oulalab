from odoo import api, fields, models
from .bo_sync_rules import is_btl_sku
from .product_catalog import SIZE_TOKENS, UNIT_SUFFIX_RE, UUIDS_CATEGORIA_PARAGUAS

# Normalización hacia los valores del Selection x_studio_talla en product.template:
# XXL, XL, L, M, S, XS, XXS, UNQ.
STUDIO_TALLA_MAP = {
    'XXS': 'XXS',
    'XS': 'XS', 'XSML': 'XS', 'XSM': 'XS', '34': 'XS', '36': 'XS',
    'S': 'S', 'SML': 'S', '38': 'S',
    'M': 'M', 'MDM': 'M', '40': 'M',
    'L': 'L', 'LRG': 'L', '42': 'L',
    'XL': 'XL', 'XLRG': 'XL', 'XLG': 'XL', '44': 'XL',
    'XXL': 'XXL', '2XL': 'XXL',
    'UNQ': 'UNQ', 'TU': 'UNQ', 'U': 'UNQ', 'OS': 'UNQ', 'UNICA': 'UNQ',
}


def normalize_studio_talla(raw_size):
    if not raw_size:
        return False
    return STUDIO_TALLA_MAP.get(str(raw_size).strip().upper(), False)


class ProductTemplateBoDrift(models.Model):
    _inherit = 'product.template'

    bo_variant_id = fields.Char(
        string='ID Variante BO',
        index=True,
        copy=False,
        help='UUID oficial de la variante (SKU hasta talla) en BackOffice. '
             'Se espeja con x_studio_id_bo_variante durante la transición.',
    )

    x_bo_last_garment_uuid = fields.Char(string='Último ID Prenda BO', index=True, copy=False)
    x_bo_last_variant_uuid = fields.Char(string='Último ID Variante BO', index=True, copy=False)
    x_bo_last_sku = fields.Char(string='Último SKU BO (Hasta Talla)', index=True, copy=False)
    x_bo_last_category_uuid = fields.Char(string='Último UUID Categoría Primaria BO', copy=False)
    x_bo_last_category_uuids_raw = fields.Text(string='UUIDs Categorías/Estilos BO (Crudo)', copy=False)
    x_bo_last_category_names = fields.Char(string='Categorías BO Detectadas', copy=False)
    x_bo_last_categ_id = fields.Many2one('product.category', string='Categoría Odoo Sugerida por BO', copy=False)
    x_bo_last_brand_name = fields.Char(string='Marca Sugerida por BO', copy=False)
    x_bo_last_brand_uuid = fields.Char(string='Último UUID Marca BO', copy=False)
    x_bo_last_season = fields.Char(string='Temporada BO', copy=False)
    x_bo_last_stock_total = fields.Integer(string='Último Stock Total BO (Variante)', copy=False)
    x_bo_last_stock_available = fields.Integer(string='Último Disponible BO (Variante)', copy=False)
    x_bo_last_operational_status = fields.Char(string='Último Estado Operativo BO', copy=False)
    x_bo_last_sync_at = fields.Datetime(string='Última Sincronización BO', copy=False)
    x_bo_drift_pending = fields.Boolean(string='Diferencias BO Pendientes de Confirmar', default=False, index=True, copy=False)
    x_bo_drift_summary = fields.Text(string='Detalle Diferencias BO vs Odoo', copy=False)

    def init(self):
        super().init()
        cr = self.env.cr
        cr.execute("""
            SELECT column_name
              FROM information_schema.columns
             WHERE table_name = 'product_template'
               AND column_name IN (
                   'bo_variant_id', 'x_studio_id_bo_variante',
                   'bo_garment_id', 'x_studio_id_bo_prenda', 'x_bo_sku'
               )
        """)
        t_cols = {r[0] for r in cr.fetchall()}

        if {'bo_variant_id', 'x_studio_id_bo_variante'}.issubset(t_cols):
            cr.execute("""
                UPDATE product_template
                   SET bo_variant_id = BTRIM(x_studio_id_bo_variante)
                 WHERE (bo_variant_id IS NULL OR bo_variant_id = '')
                   AND x_studio_id_bo_variante IS NOT NULL
                   AND BTRIM(x_studio_id_bo_variante) != ''
            """)
        if {'bo_garment_id', 'x_studio_id_bo_prenda'}.issubset(t_cols):
            cr.execute("""
                UPDATE product_template
                   SET bo_garment_id = BTRIM(x_studio_id_bo_prenda)
                 WHERE (bo_garment_id IS NULL OR bo_garment_id = '')
                   AND x_studio_id_bo_prenda IS NOT NULL
                   AND BTRIM(x_studio_id_bo_prenda) != ''
            """)

        cr.execute("""
            SELECT column_name
              FROM information_schema.columns
             WHERE table_name = 'product_product'
               AND column_name = 'x_studio_sku_bo'
        """)
        if cr.fetchone() and 'x_bo_sku' in t_cols:
            cr.execute("""
                UPDATE product_product pp
                   SET x_studio_sku_bo = pt.x_bo_sku
                  FROM product_template pt
                 WHERE pp.product_tmpl_id = pt.id
                   AND pt.rent_ok IS TRUE
                   AND pt.x_bo_sku IS NOT NULL
                   AND BTRIM(pt.x_bo_sku) != ''
                   AND (pp.x_studio_sku_bo IS NULL OR pp.x_studio_sku_bo != pt.x_bo_sku)
            """)

    @api.model
    def _get_bo_target_company_id(self):
        param_val = self.env['ir.config_parameter'].sudo().get_param('oulalab_bo_sync.company_id', '2')
        try:
            cid = int(str(param_val).strip())
        except (ValueError, TypeError):
            cid = 2
        Company = self.env['res.company'].sudo()
        if cid and Company.browse(cid).exists():
            return cid
        chile_comp = Company.search([('name', 'ilike', 'Oulalab Chile')], limit=1)
        return chile_comp.id if chile_comp else self.env.company.id

    def _sync_bo_module_and_studio_ids(self, vals):
        patched = dict(vals)
        if 'bo_variant_id' in patched and 'x_studio_id_bo_variante' in self._fields:
            patched.setdefault('x_studio_id_bo_variante', patched['bo_variant_id'])
        elif 'x_studio_id_bo_variante' in patched and 'bo_variant_id' in self._fields:
            patched.setdefault('bo_variant_id', patched['x_studio_id_bo_variante'])

        if 'bo_garment_id' in patched and 'x_studio_id_bo_prenda' in self._fields:
            patched.setdefault('x_studio_id_bo_prenda', patched['bo_garment_id'])
        elif 'x_studio_id_bo_prenda' in patched and 'bo_garment_id' in self._fields:
            patched.setdefault('bo_garment_id', patched['x_studio_id_bo_prenda'])

        if 'x_studio_talla' in patched and patched['x_studio_talla']:
            norm_t = normalize_studio_talla(patched['x_studio_talla'])
            if norm_t:
                patched['x_studio_talla'] = norm_t
            else:
                patched.pop('x_studio_talla', None)
        return patched

    def _prepare_rental_mandatory_guards(self, vals):
        patched = self._sync_bo_module_and_studio_ids(vals)
        is_rental = bool(patched.get('rent_ok')) or bool(self.env.context.get('bo_sync_force_company2'))
        if not is_rental:
            return patched
        if not patched.get('company_id'):
            patched['company_id'] = self._get_bo_target_company_id()
        if patched.get('type', 'consu') == 'consu':
            patched['tracking'] = 'none'
            if 'lot_valuated' in self._fields:
                patched['lot_valuated'] = False
        return patched

    @api.model_create_multi
    def create(self, vals_list):
        guarded_list = [self._prepare_rental_mandatory_guards(v) for v in vals_list]
        records = super().create(guarded_list)
        records._mirror_bo_sku_to_variant()
        return records

    def write(self, vals):
        if not self.env.context.get('skip_bo_id_mirror'):
            vals = self._sync_bo_module_and_studio_ids(vals)
        res = super(ProductTemplateBoDrift, self.with_context(skip_bo_id_mirror=True)).write(vals)
        if 'x_bo_sku' in vals and not self.env.context.get('skip_variant_sku_mirror'):
            self._mirror_bo_sku_to_variant()
        return res

    def _mirror_bo_sku_to_variant(self):
        Product = self.env['product.product']
        if 'x_studio_sku_bo' not in Product._fields:
            return
        for tmpl in self.filtered(lambda t: t.rent_ok and t.x_bo_sku):
            variants = tmpl.with_context(active_test=False).product_variant_ids.filtered(
                lambda v: v.x_studio_sku_bo != tmpl.x_bo_sku
            )
            if variants:
                variants.with_context(skip_bo_outbound=True, skip_variant_sku_mirror=True).write(
                    {'x_studio_sku_bo': tmpl.x_bo_sku}
                )

    def copy(self, default=None):
        self.ensure_one()
        default = dict(default or {})
        is_rental = default.get('rent_ok', self.rent_ok) or bool(self.env.context.get('bo_sync_force_company2'))
        if is_rental:
            if not default.get('company_id'):
                default['company_id'] = self.company_id.id or self._get_bo_target_company_id()
            if default.get('type', self.type) == 'consu':
                default['tracking'] = 'none'
                if 'lot_valuated' in self._fields:
                    default['lot_valuated'] = False
        return super().copy(default=default)

    @api.model
    def _resolve_bo_categories_info(self, cats_raw, is_btl_garment, dry_run=False):
        cat_uuids = [c.strip() for c in (cats_raw or '').split(',') if c.strip()]
        primary_categ = self.env['product.category'].browse()
        primary_cat_uuid = ''
        primary_es_paraguas = False
        cat_names = []
        tag_ids = []
        estilo_ids = []

        if cat_uuids:
            Category = self.env['product.category']
            Tag = self.env['product.tag']
            for cu in cat_uuids:
                cat = Category._find_category_by_bo_uuid(cu, is_btl_garment)
                if cat:
                    cat_names.append(cat.name)
                    es_paraguas = cu in UUIDS_CATEGORIA_PARAGUAS
                    if not primary_categ or (primary_es_paraguas and not es_paraguas):
                        primary_categ = cat
                        primary_cat_uuid = cu
                        primary_es_paraguas = es_paraguas
                    tag = Tag.search([('name', '=ilike', cat.name)], limit=1)
                    if not tag and not dry_run:
                        tag = Tag.create({'name': cat.name})
                    if tag:
                        tag_ids.append(tag.id)
                else:
                    style = Tag._find_bo_style(cu)
                    if style:
                        cat_names.append(f"Estilo:{style.name}")
                        estilo_ids.append(style.id)

        return {
            'primary_categ': primary_categ,
            'primary_cat_uuid': primary_cat_uuid,
            'cat_names': cat_names,
            'tag_ids': tag_ids,
            'estilo_ids': estilo_ids,
        }

    @api.model
    def _find_style_sibling_donor(self, tmpl):
        style_code = (getattr(tmpl, 'x_studio_codigo_estilo', False) or '').strip()
        if not style_code:
            base_sku, _ = self._extract_bo_variant_sku_and_size(tmpl)
            if base_sku and '-' in base_sku:
                parts = base_sku.split('-')
                if parts[-1].upper() in SIZE_TOKENS:
                    style_code = '-'.join(parts[:-1])
        if not style_code or 'x_studio_codigo_estilo' not in self._fields:
            return self.browse()
        dom = [('id', '!=', tmpl.id), ('rent_ok', '=', True), ('x_studio_codigo_estilo', '=ilike', style_code)]
        donor = self.search(dom + [('bo_garment_id', '!=', False)], limit=1)
        if donor:
            return donor
        if 'x_studio_id_bo_prenda' in self._fields:
            donor = self.search(dom + [('x_studio_id_bo_prenda', '!=', False)], limit=1)
            if donor:
                return donor
        return self.search(dom, limit=1)

    @api.model
    def upsert_from_bo_garment(self, row, dry_run=False):
        garment_uuid = (row.get('Id') or row.get('ID') or '').strip()
        name = (row.get('Nombre') or '').strip()
        brand_name = (row.get('Marca') or '').strip()
        cats_raw = (row.get('Categorías') or '').strip()
        season_val = (row.get('Temporada') or row.get('season') or '').strip()
        sku_col = (row.get('SKU') or row.get('sku') or '').strip()

        if not name and not garment_uuid:
            return 'skipped', self.browse(), 'Fila de prenda sin Nombre ni Id.'

        existing = self.browse()
        if garment_uuid:
            uuid_terms = [(fn, '=', garment_uuid) for fn in ('bo_garment_id', 'x_studio_id_bo_prenda') if fn in self._fields]
            if uuid_terms:
                dom = (['|'] * (len(uuid_terms) - 1) + uuid_terms) if len(uuid_terms) > 1 else uuid_terms
                existing = self.search(dom)

        if not existing and sku_col:
            existing = self._get_candidate_units_for_bo_sku(
                bo_sku=sku_col, garment_name=name, allow_name_fallback=False,
            ).mapped('product_tmpl_id')

        if not existing:
            return (
                'skipped',
                self.browse(),
                f"Omitido (sin unidades físicas activas en Odoo; no se crean prendas en Stock 0): {name or garment_uuid}",
            )

        photo_slots = {}
        photos = []
        for i in range(1, 11):
            u = (row.get(f'foto_{i}') or '').strip()
            if i <= 9:
                photo_slots[f'x_bo_image_url_{i}'] = u or False
            if u:
                photos.append(u)
        prod_photos = [u for u in photos if 'dev-development' not in u.lower()]
        last_photo_url = prod_photos[-1] if prod_photos else (photos[-1] if photos else '')

        categ_actual = existing.filtered('categ_id')[:1].categ_id
        if categ_actual:
            is_btl_garment = 'book the look' in (categ_actual.complete_name or '').lower()
        elif sku_col:
            is_btl_garment = is_btl_sku(sku_col)
        else:
            is_btl_garment = any(is_btl_sku(u.default_code) for u in existing)

        cat_info = self._resolve_bo_categories_info(cats_raw, is_btl_garment, dry_run=dry_run)
        primary_categ = cat_info['primary_categ']
        primary_cat_uuid = cat_info['primary_cat_uuid']

        brand_partner = self.env['res.partner'].browse()
        if brand_name:
            brand_partner = self.env['res.partner'].search(
                [('name', '=ilike', brand_name), ('is_company', '=', True)], limit=1
            ) or self.env['res.partner']._oulalab_find_bo_brand(brand_name)
        bo_brand_uuid = (
            brand_partner.x_bo_brand_uuid
            if (brand_partner and 'x_bo_brand_uuid' in brand_partner._fields and brand_partner.x_bo_brand_uuid)
            else ''
        )

        now_dt = fields.Datetime.now()
        target_cid = self._get_bo_target_company_id()
        drift_units = 0

        for tmpl in existing:
            vals = {
                'x_bo_last_garment_uuid': garment_uuid or tmpl.x_bo_last_garment_uuid or False,
                'x_bo_last_category_uuid': primary_cat_uuid or False,
                'x_bo_last_category_uuids_raw': cats_raw or False,
                'x_bo_last_category_names': ' | '.join(cat_info['cat_names']) or False,
                'x_bo_last_categ_id': primary_categ.id if primary_categ else False,
                'x_bo_last_brand_name': brand_name or False,
                'x_bo_last_brand_uuid': bo_brand_uuid or False,
                'x_bo_last_sync_at': now_dt,
            }
            if season_val:
                vals['x_bo_last_season'] = season_val
            if not tmpl.company_id:
                vals['company_id'] = target_cid
            if tmpl.type == 'consu':
                vals['tracking'] = 'none'
                if 'lot_valuated' in tmpl._fields and tmpl.lot_valuated:
                    vals['lot_valuated'] = False

            diffs = []
            cur_gid = (tmpl.bo_garment_id or getattr(tmpl, 'x_studio_id_bo_prenda', False) or '').strip()
            if garment_uuid:
                if not cur_gid:
                    vals['bo_garment_id'] = garment_uuid
                elif cur_gid != garment_uuid:
                    diffs.append(f"ID Prenda BO: Odoo='{cur_gid}' vs BO='{garment_uuid}'")
                else:
                    vals['bo_garment_id'] = garment_uuid

            if primary_categ:
                if not tmpl.categ_id:
                    vals['categ_id'] = primary_categ.id
                elif tmpl.categ_id.id != primary_categ.id:
                    diffs.append(f"Categoría: Odoo='{tmpl.categ_id.complete_name}' vs BO='{primary_categ.complete_name}'")
            if primary_cat_uuid:
                if not tmpl.x_bo_category_uuid:
                    vals['x_bo_category_uuid'] = primary_cat_uuid
                elif tmpl.x_bo_category_uuid != primary_cat_uuid:
                    diffs.append(f"UUID Categoría BO: Odoo='{tmpl.x_bo_category_uuid}' vs BO='{primary_cat_uuid}'")

            if brand_name and 'x_studio_marca' in tmpl._fields:
                cur_brand = (tmpl.x_studio_marca or '').strip()
                if not cur_brand:
                    vals['x_studio_marca'] = brand_name
                elif cur_brand.lower() != brand_name.lower():
                    diffs.append(f"Marca: Odoo='{cur_brand}' vs BO='{brand_name}'")

            if brand_partner and 'x_studio_nombre_marca_grupo_industrial' in tmpl._fields and not tmpl.x_studio_nombre_marca_grupo_industrial:
                vals['x_studio_nombre_marca_grupo_industrial'] = brand_partner.id
            if bo_brand_uuid:
                if not tmpl.x_bo_brand_uuid:
                    vals['x_bo_brand_uuid'] = bo_brand_uuid
                elif tmpl.x_bo_brand_uuid != bo_brand_uuid:
                    diffs.append(f"UUID Marca BO: Odoo='{tmpl.x_bo_brand_uuid}' vs BO='{bo_brand_uuid}'")

            if name and 'x_studio_descripcion' in tmpl._fields and not tmpl.x_studio_descripcion:
                vals['x_studio_descripcion'] = name
            if cat_info['tag_ids'] and 'x_studio_clasificacion_de_la_prenda' in tmpl._fields and not tmpl.x_studio_clasificacion_de_la_prenda:
                vals['x_studio_clasificacion_de_la_prenda'] = [(4, tid) for tid in cat_info['tag_ids']]
            if cat_info['estilo_ids'] and 'x_studio_estilos' in tmpl._fields and not tmpl.x_studio_estilos:
                vals['x_studio_estilos'] = [(4, sid) for sid in cat_info['estilo_ids']]

            for k_slot, v_url in photo_slots.items():
                if v_url and not getattr(tmpl, k_slot, False):
                    vals[k_slot] = v_url
            if photos and not tmpl.x_bo_photo_urls:
                vals['x_bo_photo_urls'] = '\n'.join(photos)
            if last_photo_url and not tmpl.x_bo_main_image_url:
                vals['x_bo_main_image_url'] = last_photo_url

            vals['x_bo_drift_pending'] = bool(diffs)
            vals['x_bo_drift_summary'] = '\n'.join(diffs) if diffs else False
            if diffs:
                drift_units += 1

            if not dry_run:
                if last_photo_url and not tmpl.image_1920:
                    img_b64 = self._download_image_b64_from_url(last_photo_url)
                    if img_b64:
                        vals['image_1920'] = img_b64
                try:
                    tmpl.with_context(skip_bo_outbound=True).write(self._filter_existing_fields(vals))
                except Exception:
                    vals.pop('image_1920', None)
                    tmpl.with_context(skip_bo_outbound=True).write(self._filter_existing_fields(vals))

        drift_note = f" | {drift_units} unidad(es) con diferencias guardadas en campos auxiliares" if drift_units else ""
        return 'updated', existing[:1], f"Prenda BO registrada sin pisar Odoo en {len(existing)} unidad(es) ({name}){drift_note}"

    @api.model
    def upsert_from_bo_inventory(self, row, dry_run=False):
        sku = (row.get('SKU') or row.get('sku') or '').strip()
        garment_name = (row.get('Prenda') or row.get('garment_name') or '').strip()
        variant_size = (row.get('Variante') or row.get('variant_title') or '').strip().upper()
        garment_uuid = (row.get('ID de prenda') or '').strip()
        variant_uuid = (row.get('ID de variante') or '').strip()
        op_status = (row.get('Estado operativo') or '').strip()

        def _to_int(val):
            if val is None or str(val).strip() == '':
                return 0
            try:
                return int(float(str(val).strip().replace(',', '.')))
            except (ValueError, TypeError):
                return 0

        bo_stock_qty = _to_int(row.get('Stock') if row.get('Stock') not in (None, '') else row.get('stocked'))
        bo_avail_qty = _to_int(row.get('Disponible') if row.get('Disponible') not in (None, '') else row.get('in_stock'))

        if not sku and not garment_name:
            return 'skipped', self.browse(), 'Fila de inventario sin SKU ni nombre de prenda.'

        sku_base = UNIT_SUFFIX_RE.sub('', sku).strip().upper()
        existing_tmpls = self._get_candidate_units_for_bo_sku(
            bo_sku=sku_base, garment_name=garment_name,
            include_non_rental=True, allow_name_fallback=False,
        ).mapped('product_tmpl_id')
        if not existing_tmpls and variant_uuid:
            v_dom = [('bo_variant_id', '=', variant_uuid)]
            if 'x_studio_id_bo_variante' in self._fields:
                v_dom = ['|', ('bo_variant_id', '=', variant_uuid), ('x_studio_id_bo_variante', '=', variant_uuid)]
            existing_tmpls |= self.search(v_dom)

        if not existing_tmpls and bo_stock_qty <= 0 and bo_avail_qty <= 0:
            return 'skipped', self.browse(), f"Omitido (variante BO en Stock 0 sin unidad física en Odoo): {sku_base or garment_name}"

        if not existing_tmpls:
            status, created_tmpls, msg = super(
                ProductTemplateBoDrift, self.with_context(bo_sync_force_company2=True),
            ).upsert_from_bo_inventory(row, dry_run=dry_run)
            if not dry_run and created_tmpls:
                aux_init = {
                    'bo_variant_id': variant_uuid or False,
                    'bo_garment_id': garment_uuid or False,
                    'x_bo_last_sku': sku_base or False,
                    'x_bo_last_garment_uuid': garment_uuid or False,
                    'x_bo_last_variant_uuid': variant_uuid or False,
                    'x_bo_last_stock_total': bo_stock_qty,
                    'x_bo_last_stock_available': bo_avail_qty,
                    'x_bo_last_operational_status': op_status or False,
                    'x_bo_last_sync_at': fields.Datetime.now(),
                }
                created_tmpls.with_context(skip_bo_outbound=True).write(self._filter_existing_fields(aux_init))
            return status, created_tmpls, msg

        now_dt = fields.Datetime.now()
        target_cid = self._get_bo_target_company_id()
        inferidos = self._bo_inferir_marca_categoria(garment_uuid, sku_base)
        odoo_unit_count = len(existing_tmpls)
        drift_units = 0
        norm_size = normalize_studio_talla(variant_size)

        for tmpl in existing_tmpls:
            vals = {
                'x_bo_last_sku': sku_base or tmpl.x_bo_last_sku or False,
                'x_bo_last_garment_uuid': garment_uuid or tmpl.x_bo_last_garment_uuid or False,
                'x_bo_last_variant_uuid': variant_uuid or tmpl.x_bo_last_variant_uuid or False,
                'x_bo_last_stock_total': bo_stock_qty,
                'x_bo_last_stock_available': bo_avail_qty,
                'x_bo_last_operational_status': op_status or False,
                'x_bo_last_sync_at': now_dt,
            }
            if not tmpl.company_id:
                vals['company_id'] = target_cid
            if tmpl.type == 'consu':
                vals['tracking'] = 'none'
                if 'lot_valuated' in tmpl._fields and tmpl.lot_valuated:
                    vals['lot_valuated'] = False

            diffs = []
            code_base = UNIT_SUFFIX_RE.sub('', (tmpl.default_code or '')).strip().upper()
            if code_base and sku_base and code_base != sku_base:
                diffs.append(f"SKU/Talla desalineada: default_code='{tmpl.default_code}' vs SKU BO='{sku_base}'")

            if sku_base and not tmpl.x_bo_sku:
                vals['x_bo_sku'] = sku_base
            if sku_base and 'x_studio_medusa_sku' in tmpl._fields and not tmpl.x_studio_medusa_sku:
                vals['x_studio_medusa_sku'] = sku_base
            if norm_size and 'x_studio_talla' in tmpl._fields and not tmpl.x_studio_talla:
                vals['x_studio_talla'] = norm_size

            if garment_uuid:
                cur_gid = (tmpl.bo_garment_id or getattr(tmpl, 'x_studio_id_bo_prenda', False) or '').strip()
                if not cur_gid:
                    vals['bo_garment_id'] = garment_uuid
                elif cur_gid != garment_uuid:
                    diffs.append(f"ID Prenda BO: Odoo='{cur_gid}' vs BO='{garment_uuid}'")

            if variant_uuid:
                cur_vid = (tmpl.bo_variant_id or getattr(tmpl, 'x_studio_id_bo_variante', False) or '').strip()
                if not cur_vid:
                    vals['bo_variant_id'] = variant_uuid
                elif cur_vid != variant_uuid:
                    diffs.append(f"ID Variante BO: Odoo='{cur_vid}' vs BO='{variant_uuid}'")

            if odoo_unit_count != bo_stock_qty:
                diffs.append(f"Flota física: Odoo tiene {odoo_unit_count} unidad(es) vs Stock BO={bo_stock_qty}")

            for k_inf, v_inf in inferidos.items():
                if v_inf and k_inf in tmpl._fields and not getattr(tmpl, k_inf, False):
                    vals[k_inf] = v_inf

            if tmpl.x_bo_drift_summary and tmpl.x_bo_drift_pending:
                prev_lines = [
                    ln for ln in (tmpl.x_bo_drift_summary or '').splitlines()
                    if not ln.startswith(('Flota física:', 'ID Variante BO:', 'SKU/Talla desalineada:'))
                ]
                diffs = prev_lines + [d for d in diffs if d not in prev_lines]

            vals['x_bo_drift_pending'] = bool(diffs)
            vals['x_bo_drift_summary'] = '\n'.join(diffs) if diffs else False
            if diffs:
                drift_units += 1

            if not dry_run:
                tmpl.with_context(skip_bo_outbound=True).write(self._filter_existing_fields(vals))

        in_liquidation = any(getattr(t, 'liquidation_channel', 'none') not in (False, 'none') for t in existing_tmpls)
        extra_created = 0
        if bo_stock_qty > odoo_unit_count and not in_liquidation and not self.env.context.get('bo_no_autocreate_units'):
            extra_created = self.with_context(bo_sync_force_company2=True)._reconcile_bo_unit_count_and_stock(
                bo_sku=sku_base,
                target_stocked=bo_stock_qty,
                target_in_stock=bo_avail_qty,
                base_vals={
                    'company_id': target_cid,
                    'x_bo_sku': sku_base or False,
                    'bo_garment_id': garment_uuid or False,
                    'bo_variant_id': variant_uuid or False,
                    **inferidos,
                },
                garment_name=garment_name,
                dry_run=dry_run,
            )

        odoo_rows, _ = self._compute_bo_variant_inventory_rows(
            update_odoo_status=(not dry_run), filter_bo_skus=[sku_base] if sku_base else None,
        )
        snap = odoo_rows[0] if odoo_rows else {'stocked': odoo_unit_count + extra_created, 'in_stock': 0, 'reserved': 0}
        msg = f"SKU BO {sku_base}: Odoo Real [Unidades={snap['stocked']}, Disp={snap['in_stock']}, Reservado/OPR={snap['reserved']}]"
        if extra_created:
            msg += f" (+{extra_created} unid. creada en compañía 2)"
        if drift_units:
            msg += f" | {drift_units} unidad(es) con diferencias pendientes de confirmar"
        return 'updated', existing_tmpls[:1], msg

    def action_apply_bo_drift(self):
        target_cid = self._get_bo_target_company_id()
        for tmpl in self:
            vals = {'company_id': tmpl.company_id.id or target_cid}
            if tmpl.x_bo_last_categ_id:
                vals['categ_id'] = tmpl.x_bo_last_categ_id.id
            if tmpl.x_bo_last_category_uuid:
                vals['x_bo_category_uuid'] = tmpl.x_bo_last_category_uuid
            if tmpl.x_bo_last_brand_name and 'x_studio_marca' in tmpl._fields:
                vals['x_studio_marca'] = tmpl.x_bo_last_brand_name
                partner = self.env['res.partner'].search(
                    [('name', '=ilike', tmpl.x_bo_last_brand_name), ('is_company', '=', True)], limit=1
                ) or self.env['res.partner']._oulalab_find_bo_brand(tmpl.x_bo_last_brand_name)
                if partner and 'x_studio_nombre_marca_grupo_industrial' in tmpl._fields:
                    vals['x_studio_nombre_marca_grupo_industrial'] = partner.id
            if tmpl.x_bo_last_brand_uuid:
                vals['x_bo_brand_uuid'] = tmpl.x_bo_last_brand_uuid
            if tmpl.x_bo_last_garment_uuid:
                vals['bo_garment_id'] = tmpl.x_bo_last_garment_uuid
            if tmpl.x_bo_last_variant_uuid:
                vals['bo_variant_id'] = tmpl.x_bo_last_variant_uuid
            vals['x_bo_drift_pending'] = False
            vals['x_bo_drift_summary'] = False
            tmpl.with_context(skip_bo_outbound=True).write(self._filter_existing_fields(vals))
        return True

    def action_dismiss_bo_drift(self):
        now_str = fields.Datetime.to_string(fields.Datetime.now())
        for tmpl in self:
            prev = (tmpl.x_bo_drift_summary or '').strip()
            note = f"[Descartado en Odoo el {now_str}] {prev}" if prev else False
            tmpl.with_context(skip_bo_outbound=True).write({'x_bo_drift_pending': False, 'x_bo_drift_summary': note})
        return True

    def action_autofill_missing_from_bo_and_siblings(self):
        target_cid = self._get_bo_target_company_id()
        targets = self or self.search([('active', '=', True), ('rent_ok', '=', True)])

        for tmpl in targets.filtered(lambda t: t.rent_ok):
            vals = {}
            if not tmpl.company_id:
                vals['company_id'] = target_cid
            if tmpl.type == 'consu':
                if tmpl.tracking != 'none':
                    vals['tracking'] = 'none'
                if 'lot_valuated' in tmpl._fields and tmpl.lot_valuated:
                    vals['lot_valuated'] = False

            code = (tmpl.default_code or '').strip()
            derived_sku = UNIT_SUFFIX_RE.sub('', code).strip().upper() if code else ''
            if derived_sku and not tmpl.x_bo_sku:
                vals['x_bo_sku'] = derived_sku
            if derived_sku and 'x_studio_medusa_sku' in tmpl._fields and not tmpl.x_studio_medusa_sku:
                vals['x_studio_medusa_sku'] = derived_sku

            if derived_sku and '-' in derived_sku:
                parts = derived_sku.split('-')
                if parts[-1] in SIZE_TOKENS:
                    norm_t = normalize_studio_talla(parts[-1])
                    if norm_t and 'x_studio_talla' in tmpl._fields and not tmpl.x_studio_talla:
                        vals['x_studio_talla'] = norm_t
                    if 'x_studio_codigo_estilo' in tmpl._fields and not tmpl.x_studio_codigo_estilo:
                        vals['x_studio_codigo_estilo'] = '-'.join(parts[:-1])

            if tmpl.name and 'x_studio_descripcion' in tmpl._fields and not tmpl.x_studio_descripcion:
                vals['x_studio_descripcion'] = tmpl.name

            gid_any = (tmpl.bo_garment_id or getattr(tmpl, 'x_studio_id_bo_prenda', False) or '').strip()
            if gid_any and not tmpl.bo_garment_id:
                vals['bo_garment_id'] = gid_any
            vid_any = (tmpl.bo_variant_id or getattr(tmpl, 'x_studio_id_bo_variante', False) or '').strip()
            if vid_any and not tmpl.bo_variant_id:
                vals['bo_variant_id'] = vid_any

            donor = self._find_style_sibling_donor(tmpl)
            if donor:
                sibling_fields = [
                    'bo_garment_id', 'x_bo_category_uuid', 'x_bo_brand_uuid', 'x_studio_marca',
                    'x_bo_main_image_url', 'x_bo_photo_urls',
                    'x_bo_image_url_1', 'x_bo_image_url_2', 'x_bo_image_url_3',
                    'x_bo_image_url_4', 'x_bo_image_url_5', 'x_bo_image_url_6',
                    'x_bo_image_url_7', 'x_bo_image_url_8', 'x_bo_image_url_9',
                ]
                for sf in sibling_fields:
                    if sf in tmpl._fields and not getattr(tmpl, sf, False) and not vals.get(sf):
                        donor_val = getattr(donor, sf, False)
                        if donor_val:
                            vals[sf] = donor_val
                if not tmpl.categ_id and donor.categ_id:
                    vals['categ_id'] = donor.categ_id.id
                if 'x_studio_nombre_marca_grupo_industrial' in tmpl._fields and not tmpl.x_studio_nombre_marca_grupo_industrial and donor.x_studio_nombre_marca_grupo_industrial:
                    vals['x_studio_nombre_marca_grupo_industrial'] = donor.x_studio_nombre_marca_grupo_industrial.id
                if 'x_studio_es_premium' in tmpl._fields and not tmpl.x_studio_es_premium and getattr(donor, 'x_studio_es_premium', False):
                    vals['x_studio_es_premium'] = True

            if vals:
                tmpl.with_context(skip_bo_outbound=True).write(self._filter_existing_fields(vals))
            tmpl._mirror_bo_sku_to_variant()
        return True


class ProductProductBoDrift(models.Model):
    _inherit = 'product.product'

    bo_variant_id = fields.Char(string='ID Variante BO', related='product_tmpl_id.bo_variant_id', store=True, index=True, readonly=False)
    x_bo_last_garment_uuid = fields.Char(related='product_tmpl_id.x_bo_last_garment_uuid', store=True, readonly=False)
    x_bo_last_variant_uuid = fields.Char(related='product_tmpl_id.x_bo_last_variant_uuid', store=True, readonly=False)
    x_bo_last_sku = fields.Char(related='product_tmpl_id.x_bo_last_sku', store=True, readonly=False)
    x_bo_last_category_uuid = fields.Char(related='product_tmpl_id.x_bo_last_category_uuid', store=True, readonly=False)
    x_bo_last_category_names = fields.Char(related='product_tmpl_id.x_bo_last_category_names', store=True, readonly=False)
    x_bo_last_season = fields.Char(related='product_tmpl_id.x_bo_last_season', store=True, readonly=False)
    x_bo_last_stock_total = fields.Integer(related='product_tmpl_id.x_bo_last_stock_total', store=True, readonly=False)
    x_bo_drift_pending = fields.Boolean(related='product_tmpl_id.x_bo_drift_pending', store=True, index=True, readonly=False)
    x_bo_drift_summary = fields.Text(related='product_tmpl_id.x_bo_drift_summary', readonly=False)


class SaleOrderBoFallbackCompany(models.Model):
    _inherit = 'sale.order'

    @api.model
    def _bo_fallback_product(self, create=False):
        prod = super()._bo_fallback_product(create=create)
        if prod and not prod.company_id:
            target_cid = self.env['product.template']._get_bo_target_company_id()
            try:
                with self.env.cr.savepoint():
                    prod.product_tmpl_id.sudo().with_context(skip_bo_outbound=True).write({'company_id': target_cid})
            except Exception:
                pass
        return prod
