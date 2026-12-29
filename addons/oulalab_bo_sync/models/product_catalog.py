import re
import base64
import urllib.request
from markupsafe import Markup
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .bo_sync_rules import is_btl_sku

UUID_RE = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')
UNIT_SUFFIX_RE = re.compile(r'-\d{4,6}$')
SIZE_TOKENS = {
    'XXS', 'XS', 'S', 'M', 'L', 'XL', 'XXL',
    'UNQ', 'TU', 'U', 'OS', 'XSML', 'SML', 'MDM', 'LRG', 'XLRG',
    '34', '36', '38', '40', '42', '44',
}

# Categorías «paraguas» de BO: agrupan a otras (TOPS reúne Camisas, Blusas, Cárdigans…;
# Exterior reúne Parkas, Abrigos…). Una prenda suele traer una paraguas y una específica; se
# prefiere la específica para la categoría. Se identifican por su UUID de BO (estable), no por
# el nombre. Son hermanas de las específicas en el árbol, así que la profundidad no las separa.
UUIDS_CATEGORIA_PARAGUAS = {
    '21a0a409-0ccb-4832-bb52-42364ea62bdd',  # TOPS
    'cbc38ba9-66a0-4e3c-a122-149b17a0c8a1',  # Exterior
    '9c030a4c-65c5-4e62-ac0d-7f4ace48a056',  # Bottoms
    'eded5b33-09cd-4d87-8efc-a153bfcd7625',  # Poleras / tops
    '5014a2bf-5608-4a5b-972f-568b03c2e670',  # Vestidos y Enteritos
    '65d1fe09-f7dd-4d83-8607-b83b55cff110',  # Sweaters y Polerones
}


class ProductCategory(models.Model):
    _inherit = 'product.category'

    x_bo_category_uuid = fields.Char(string='UUID Categoría BO', index=True, copy=False)

    @api.model
    def _find_by_bo_uuid(self, cat_uuid):
        if not cat_uuid:
            return self.browse()
        domain = [('x_bo_category_uuid', '=', cat_uuid)]
        if 'x_studio_id_bo_categoria' in self._fields:
            domain = ['|', ('x_studio_id_bo_categoria', 'ilike', cat_uuid)] + domain
        return self.search(domain)

    @api.model
    def _bo_categ_in_branch(self, categ, is_btl):
        """La categoría equivalente (mismo nombre) en la rama pedida.

        En BO un solo UUID sirve para «Vestidos», etc., pero en Odoo las ramas Book The Look
        y The Collection se mantienen separadas (de ellas cuelgan rutas y listas de precios
        propias). Devuelve la categoría de la rama BTL si ``is_btl``, o la de The Collection
        si no; si no existe la equivalente, devuelve la misma categoría recibida."""
        if not categ:
            return categ
        rama = 'Book The Look' if is_btl else 'The Collection'
        if (rama.lower() in (categ.complete_name or '').lower()):
            return categ
        par = self.search([('name', '=', categ.name),
                           ('complete_name', 'ilike', rama)], limit=1)
        return par or categ

    @api.model
    def _find_category_by_bo_uuid(self, cat_uuid, is_btl):
        """Como _find_by_bo_uuid, pero cuando el UUID resuelve a las dos ramas devuelve una
        sola: la de Book The Look si ``is_btl``, la de The Collection si no. Nunca fusiona."""
        matched = self._find_by_bo_uuid(cat_uuid)
        if len(matched) <= 1:
            return matched
        rama = 'book the look' if is_btl else 'the collection'
        en_rama = matched.filtered(lambda c: rama in (c.complete_name or '').lower())
        return (en_rama or matched)[:1]

    @api.model
    def upsert_from_bo_category(self, row, dry_run=False):
        cat_uuid = (row.get('Id') or row.get('ID') or '').strip()
        name = (row.get('Nombre') or '').strip()
        if not name or UUID_RE.match(name):
            return 'skipped', self.browse(), 'Fila de categoría sin Nombre válido.'

        existing = self._find_by_bo_uuid(cat_uuid) if cat_uuid else self.browse()
        if not existing:
            existing = self.search(
                [('name', '=ilike', name), ('complete_name', 'ilike', 'BO Categories')], limit=1)

        # Es un TIPO de prenda solo si ya existe como categoría del árbol «BO Categories».
        # El resto de las filas de categoría de BO son estilos (Boho, Vintage, Punk…) y NO
        # crean product.category: se guardan como etiqueta de estilo. Así los tipos (hoy 32)
        # y los estilos (hoy 35) quedan separados sin fusionar las ramas BTL / The Collection.
        tipo_cats = existing.filtered(lambda c: 'BO Categories' in (c.complete_name or ''))
        if tipo_cats:
            if cat_uuid and 'x_studio_id_bo_categoria' in self._fields and not dry_run:
                # Consolidación N-a-1 dentro de cada rama: el UUID de BO se suma a la lista de
                # la categoría maestra (no se pisa el x_bo_category_uuid primario).
                for cat in tipo_cats:
                    uuids = [u for u in (cat.x_studio_id_bo_categoria or '').split(',') if u.strip()]
                    if cat_uuid not in uuids:
                        cat.with_context(skip_bo_outbound=True).write({
                            'x_studio_id_bo_categoria': ','.join(uuids + [cat_uuid]),
                            'x_bo_category_uuid': cat.x_bo_category_uuid or cat_uuid,
                        })
            return 'updated', tipo_cats[:1], f"Tipo de prenda vinculado ({name})"

        Tag = self.env['product.tag']
        style = Tag._find_bo_style(cat_uuid, name)
        if not dry_run:
            if style:
                if cat_uuid and style.x_bo_style_uuid != cat_uuid:
                    style.write({'x_bo_style_uuid': cat_uuid})
            else:
                style = Tag.create({'name': name, 'x_bo_style_uuid': cat_uuid or False})
        return 'skipped', self.browse(), f"Estilo (no es tipo de prenda): guardado como etiqueta ({name})"


class ProductTag(models.Model):
    _inherit = 'product.tag'

    x_bo_hex_color = fields.Char(string='Color Hex BO')
    x_bo_parent_color = fields.Char(string='Color Padre BO')
    x_bo_collection_uuid = fields.Char(string='UUID Colección BO', index=True)
    # Las filas de «categoría» de BO que son estilos (Boho, Vintage, Punk…) no crean una
    # product.category: se guardan como etiqueta de estilo con su UUID y la prenda las enlaza
    # en x_studio_estilos (ver upsert_from_bo_category y upsert_from_bo_garment).
    x_bo_style_uuid = fields.Char(string='UUID Estilo BO', index=True)

    @api.model
    def _find_bo_style(self, style_uuid, name=''):
        """Etiqueta de estilo por UUID de BO, o por nombre si aún no tiene UUID."""
        tag = self.browse()
        if style_uuid:
            tag = self.search([('x_bo_style_uuid', '=', style_uuid)], limit=1)
        if not tag and name:
            tag = self.search([('name', '=ilike', name)], limit=1)
        return tag

    @api.model
    def upsert_from_bo_color(self, row, dry_run=False):
        name = (row.get('Nombre') or '').strip()
        hex_val = (row.get('Hex') or '').strip()
        parent_color = (row.get('Color padre') or '').strip()
        if not name:
            return 'skipped', self.browse(), 'Fila de color sin Nombre (registro vacío en BO).'

        existing = self.search([('name', '=ilike', name)], limit=1)
        vals = {
            'name': name,
            'x_bo_hex_color': hex_val or False,
            'x_bo_parent_color': parent_color or False,
        }
        if existing:
            if not dry_run:
                existing.write(vals)
            return 'updated', existing, f"Color actualizado ({name})"

        if not dry_run:
            existing = self.create(vals)
        return 'created', existing, f"Color creado ({name})"

    @api.model
    def upsert_from_bo_occasion(self, row, dry_run=False):
        name = (row.get('Nombre') or '').strip()
        if not name:
            return 'skipped', self.browse(), 'Fila de ocasión sin Nombre (registro vacío en BO).'

        existing = self.search([('name', '=ilike', name)], limit=1)
        if existing:
            return 'updated', existing, f"Ocasión existente ({name})"

        if not dry_run:
            existing = self.create({'name': name})
        return 'created', existing, f"Ocasión creada ({name})"

    @api.model
    def upsert_from_bo_collection(self, row, dry_run=False):
        col_uuid = (row.get('Id') or row.get('ID') or '').strip()
        name = (row.get('Nombre') or '').strip()
        brand_name = (row.get('Marca') or '').strip()
        cats_raw = (row.get('Categorías') or '').strip()
        single_img = (row.get('Imagen') or '').strip()

        if not name or name == col_uuid or UUID_RE.match(name):
            return 'skipped', self.browse(), f"Fila de colección sin nombre descriptivo ({name or col_uuid})."

        if brand_name or cats_raw or single_img:
            garment_row = {
                'Id': col_uuid,
                'Nombre': name,
                'Marca': brand_name,
                'Categorías': cats_raw,
                'foto_1': single_img,
            }
            return self.env['product.template'].upsert_from_bo_garment(garment_row, dry_run=dry_run)

        domain = [('name', '=ilike', name)]
        if col_uuid:
            domain = ['|', ('x_bo_collection_uuid', '=', col_uuid)] + domain
        existing = self.search(domain, limit=1)
        vals = {'name': name}
        if col_uuid:
            vals['x_bo_collection_uuid'] = col_uuid

        if existing:
            if not dry_run:
                existing.write(vals)
            return 'updated', existing, f"Colección actualizada ({name})"

        if not dry_run:
            existing = self.create(vals)
        return 'created', existing, f"Colección creada ({name})"


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    # IDs de BO con que la prenda se liga a su categoría y su marca reclasificadas en Odoo. El
    # SKU y las siglas pueden cambiar de nomenclatura (y las siglas tienen duplicados); estos
    # UUID no, así que los enlaces se rehacen por aquí y no por el SKU ni la sigla.
    x_bo_category_uuid = fields.Char(string='UUID Categoría BO', index=True, copy=False)
    x_bo_brand_uuid = fields.Char(string='UUID Marca BO', index=True, copy=False)

    @api.model
    def _bo_rama_btl(self, categ, sku):
        """¿La prenda es Book The Look? Rama estable: si ya tiene categoría, se respeta su
        rama (el SKU puede cambiar); si no, se decide por el SKU."""
        if categ:
            return 'book the look' in (categ.complete_name or '').lower()
        return is_btl_sku(sku)

    @api.constrains('categ_id', 'barcode', 'default_code', 'active')
    def _check_no_rental_sale_category_duplicate(self):
        """Regla OulaLab: una misma prenda (por barcode o referencia interna) no puede
        existir a la vez en una categoría de ARRIENDO (árbol 'Leaseback Products') y en
        la de VENTA ('Venta Directa y Subastas'). Arriendo y venta son excluyentes: al
        retirar una prenda a venta debe cambiar de categoría, no duplicarse."""
        Categ = self.env['product.category']
        rental_root = Categ.search([('name', '=', 'Leaseback Products')], limit=1)
        sale_root = Categ.search([('name', '=', 'Venta Directa y Subastas')], limit=1)
        if not rental_root or not sale_root:
            return
        rental_ids = set(Categ.search([('id', 'child_of', rental_root.id)]).ids)
        sale_ids = set(Categ.search([('id', 'child_of', sale_root.id)]).ids)
        for rec in self.filtered('active'):
            cat = rec.categ_id.id
            if cat in rental_ids:
                opposite = list(sale_ids)
            elif cat in sale_ids:
                opposite = list(rental_ids)
            else:
                continue
            keys = []
            if rec.barcode:
                keys.append(('barcode', '=', rec.barcode))
            if rec.default_code:
                keys.append(('default_code', '=', rec.default_code))
            if not keys:
                continue
            key_dom = (['|'] * (len(keys) - 1)) + keys
            conflict = self.sudo().search(
                [('id', '!=', rec.id), ('active', '=', True),
                 ('categ_id', 'in', opposite)] + key_dom, limit=1)
            if conflict:
                raise ValidationError(_(
                    "«%(code)s» no puede estar en arriendo y en venta a la vez: ya existe "
                    "«%(other)s» con el mismo código/barcode en la categoría opuesta. Una "
                    "prenda retirada a venta debe cambiar de categoría, no duplicarse."
                ) % {'code': rec.display_name, 'other': conflict.display_name})

    x_bo_operational_status = fields.Char(string='Estado Operativo BO', copy=False)
    x_bo_photo_urls = fields.Text(string='URLs Fotos BO', copy=False)
    x_bo_sku = fields.Char(string='Código SKU BO Sync', index=True, copy=False)
    x_bo_image_url_1 = fields.Char(string='URL Imagen 1 (BO)', copy=False)
    x_bo_image_url_2 = fields.Char(string='URL Imagen 2 (BO)', copy=False)
    x_bo_image_url_3 = fields.Char(string='URL Imagen 3 (BO)', copy=False)
    x_bo_image_url_4 = fields.Char(string='URL Imagen 4 (BO)', copy=False)
    x_bo_image_url_5 = fields.Char(string='URL Imagen 5 (BO)', copy=False)
    x_bo_image_url_6 = fields.Char(string='URL Imagen 6 (BO)', copy=False)
    x_bo_image_url_7 = fields.Char(string='URL Imagen 7 (BO)', copy=False)
    x_bo_image_url_8 = fields.Char(string='URL Imagen 8 (BO)', copy=False)
    x_bo_image_url_9 = fields.Char(string='URL Imagen 9 (BO)', copy=False)
    x_bo_main_image_url = fields.Char(string='URL Imagen Principal Ficha (Última Foto BO)', copy=False)
    x_bo_gallery_html = fields.Html(string='Galería Visual BO', compute='_compute_x_bo_gallery_html', sanitize=False)

    @api.depends(
        'x_bo_image_url_1', 'x_bo_image_url_2', 'x_bo_image_url_3',
        'x_bo_image_url_4', 'x_bo_image_url_5', 'x_bo_image_url_6',
        'x_bo_image_url_7', 'x_bo_image_url_8', 'x_bo_image_url_9',
        'x_bo_main_image_url',
    )
    def _compute_x_bo_gallery_html(self):
        for rec in self:
            urls = [
                rec.x_bo_image_url_1, rec.x_bo_image_url_2, rec.x_bo_image_url_3,
                rec.x_bo_image_url_4, rec.x_bo_image_url_5, rec.x_bo_image_url_6,
                rec.x_bo_image_url_7, rec.x_bo_image_url_8, rec.x_bo_image_url_9,
            ]
            clean_urls = [u.strip() for u in urls if u and u.strip()]
            if not clean_urls:
                rec.x_bo_gallery_html = Markup('<p class="text-muted">Sin imágenes BO registradas para esta prenda.</p>')
                continue
            main_url = (rec.x_bo_main_image_url or clean_urls[-1]).strip()
            cards = []
            for idx, u in enumerate(clean_urls, start=1):
                is_main = (u == main_url)
                border = '3px solid #714B67' if is_main else '1px solid #dee2e6'
                badge = (
                    '<div style="background:#714B67;color:#fff;font-size:11px;padding:2px 6px;'
                    'border-radius:3px;margin-top:4px;font-weight:600;">★ Ficha Odoo (Última)</div>'
                    if is_main
                    else f'<div style="color:#6c757d;font-size:11px;margin-top:4px;">Foto {idx}</div>'
                )
                cards.append(
                    f'<div style="display:inline-block;margin:6px;padding:6px;border:{border};'
                    f'border-radius:6px;text-align:center;vertical-align:top;background:#fff;width:155px;">'
                    f'<a href="{u}" target="_blank" rel="noopener noreferrer">'
                    f'<img src="{u}" style="width:140px;height:185px;object-fit:cover;border-radius:4px;" loading="lazy"/>'
                    f'</a>{badge}</div>'
                )
            rec.x_bo_gallery_html = Markup('<div>' + ''.join(cards) + '</div>')

    @api.model
    def _download_image_b64_from_url(self, url):
        if not url or not str(url).strip().startswith(('http://', 'https://')):
            return False
        try:
            req = urllib.request.Request(
                str(url).strip(),
                headers={'User-Agent': 'Odoo-19-OulaLab-Sync/1.0'},
                method='GET',
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                if resp.getcode() == 200:
                    ctype = (resp.headers.get('Content-Type') or '').lower()
                    if ctype and 'text/html' in ctype:
                        return False
                    raw = resp.read()
                    if raw and len(raw) > 100:
                        return base64.b64encode(raw)
        except Exception:
            return False
        return False

    def action_fetch_bo_main_image(self):
        for rec in self:
            urls = [
                rec.x_bo_image_url_1, rec.x_bo_image_url_2, rec.x_bo_image_url_3,
                rec.x_bo_image_url_4, rec.x_bo_image_url_5, rec.x_bo_image_url_6,
                rec.x_bo_image_url_7, rec.x_bo_image_url_8, rec.x_bo_image_url_9,
            ]
            clean = [u.strip() for u in urls if u and u.strip()]
            target_url = (rec.x_bo_main_image_url or (clean[-1] if clean else '')).strip()
            if not target_url:
                continue
            img_b64 = self._download_image_b64_from_url(target_url)
            if img_b64:
                rec.with_context(skip_bo_outbound=True).write({
                    'image_1920': img_b64,
                    'x_bo_main_image_url': target_url,
                })

    def action_autofill_rental_metadata(self):
        """
        Completa automáticamente campos vacíos derivables desde default_code / x_studio_medusa_sku
        y consolida bo_garment_id con x_studio_id_bo_prenda para evitar doble mantenimiento.
        """
        company = self.env.company
        targets = self or self.search([('active', '=', True), ('rent_ok', '=', True), ('type', '=', 'consu')])
        for tmpl in targets.filtered(lambda p: p.rent_ok and p.type == 'consu'):
            vals = {}
            code = (tmpl.default_code or '').strip()
            medusa_sku = (getattr(tmpl, 'x_studio_medusa_sku', '') or '').strip()
            derived_sku = UNIT_SUFFIX_RE.sub('', code).strip().upper() if code else ''

            # 1. Completar x_bo_sku y x_studio_medusa_sku
            if not tmpl.x_bo_sku and (medusa_sku or derived_sku):
                vals['x_bo_sku'] = (medusa_sku or derived_sku).upper()
            if 'x_studio_medusa_sku' in tmpl._fields and not medusa_sku and derived_sku:
                vals['x_studio_medusa_sku'] = derived_sku

            # 2. Derivar talla y código de estilo desde SKU base (ej. PV26-ADO-DRS-ORGANIC-L)
            sku_ref = (vals.get('x_bo_sku') or tmpl.x_bo_sku or derived_sku).upper()
            if sku_ref and '-' in sku_ref:
                parts = sku_ref.split('-')
                possible_size = parts[-1]
                if possible_size in SIZE_TOKENS:
                    if 'x_studio_talla' in tmpl._fields and not tmpl.x_studio_talla:
                        vals['x_studio_talla'] = possible_size
                    if 'x_studio_codigo_estilo' in tmpl._fields and not tmpl.x_studio_codigo_estilo:
                        vals['x_studio_codigo_estilo'] = '-'.join(parts[:-1])

            # 3. Compañía y consolidación de bo_garment_id
            if not tmpl.company_id:
                vals['company_id'] = company.id
            bo_prenda = getattr(tmpl, 'x_studio_id_bo_prenda', False)
            if bo_prenda and 'bo_garment_id' in tmpl._fields and tmpl.bo_garment_id != bo_prenda:
                vals['bo_garment_id'] = bo_prenda

            if vals:
                tmpl.with_context(skip_bo_outbound=True).write(self._filter_existing_fields(vals))
        return True

    @api.model
    def _filter_existing_fields(self, vals):
        return {k: v for k, v in vals.items() if k in self._fields}

    # -------------------------------------------------------------------------
    # MAPA DE UBICACIONES FÍSICAS (fuente: oulalab.bo.stock.config | Disponible vs Flota en uso)
    # -------------------------------------------------------------------------
    @api.model
    def _get_bo_rental_locations(self):
        """
        Fuente de verdad: oulalab.bo.stock.config (IDs de ubicación + child_of),
        robusto a renombres y re-parentings del árbol de stock (Odoo reorganizó
        la jerarquía: desapareció 'Bod Shw Rm', 'Oui' pasó a view, etc.).
        - avail_locs: árbol DISPONIBLE/booking (available_location_ids): Racks + Garmets BTL.
        - reserved_locs: resto de la flota EN USO/PROCESO (fleet - available):
          Alquiler TCN/BTL, Clutch Rentals, QC, Returns, Prep, Packing, 5àsec,
          Reparaciones, Sanitize, Repair, Repuestos, Sale Assets, y las showroom
          NO disponibles (Clutch BTL, Oulabags BTL, TCN Clutches, TCN Rental Packaging).
        Solo si el config quedara vacío (DB nueva) se cae a una heurística por nombre.
        """
        Location = self.env['stock.location']
        stock_cfg = self.env['oulalab.bo.stock.config'].get_active_config()
        avail_locs = stock_cfg.get_available_locations_tree()
        fleet_locs = stock_cfg.get_fleet_locations_tree()
        reserved_locs = fleet_locs - avail_locs

        # Fallback de seguridad (config sin ubicaciones): tolerante a la jerarquía.
        if not avail_locs:
            roots = Location.search([
                '|',
                ('complete_name', 'ilike', 'TCN Garments/Racks'),
                ('complete_name', 'ilike', 'Garmets BTL'),
            ])
            avail_locs = Location.search([('id', 'child_of', roots.ids)]) if roots else Location.browse()
        if not reserved_locs:
            fleet_internal = Location.search([('usage', 'in', ('internal', 'transit'))])
            reserved_locs = fleet_internal - avail_locs

        return avail_locs, (reserved_locs - avail_locs)

    @api.model
    def _get_default_showroom_rack_location(self, is_btl=False):
        Location = self.env['stock.location']
        avail_locs, _ = self._get_bo_rental_locations()
        if is_btl:
            btl_loc = avail_locs.filtered(lambda l: 'garmets btl' in (l.complete_name or '').lower() or '/btl' in (l.complete_name or '').lower())
            if btl_loc:
                return btl_loc[0]
        else:
            tcn_racks = avail_locs.filtered(lambda l: 'tcn garments/racks' in (l.complete_name or '').lower() or '/racks' in (l.complete_name or '').lower())
            if tcn_racks:
                return tcn_racks[0]
        return avail_locs[:1] or Location.browse()

    @api.model
    def _extract_bo_variant_sku_and_size(self, tmpl_or_prod):
        raw_bo_sku = (
            getattr(tmpl_or_prod, 'x_bo_sku', False)
            or getattr(tmpl_or_prod, 'x_studio_medusa_sku', False)
            or getattr(tmpl_or_prod, 'x_studio_sku_bo', False)
            or ''
        ).strip()
        def_code = (tmpl_or_prod.default_code or '').strip()

        base_sku = raw_bo_sku or UNIT_SUFFIX_RE.sub('', def_code).strip()
        base_sku = UNIT_SUFFIX_RE.sub('', base_sku).strip()

        size_val = (getattr(tmpl_or_prod, 'x_studio_talla', False) or '').strip()
        if not size_val and base_sku:
            parts = base_sku.split('-')
            if len(parts) >= 2 and parts[-1].upper() in SIZE_TOKENS:
                size_val = parts[-1].upper()
        return base_sku, size_val

    def _evaluate_unit_bo_availability(self, avail_locs=None, reserved_locs=None):
        """
        Evalúa la ubicación actual de UNA prenda física única (cantidad 1 en Odoo, sin usar lotes/series).
        Retorna: (state, primary_location, detail_label)
        - 'in_stock': físicamente en 'Bod Shw Rm' (o sububicaciones válidas) y sin reserva activa (free_qty >= 1).
        - 'reserved': en 'Bod Shw Rm' con reserva activa (ORDER/PICK), o en ubicaciones OPR / Alquileres.
        - 'excluded': fuera del circuito de arriendo (ej. Sale Assets, dada de baja o stock 0).
        """
        self.ensure_one()
        if avail_locs is None or reserved_locs is None:
            avail_locs, reserved_locs = self._get_bo_rental_locations()

        prod = self.product_variant_id
        if not prod or not self.active or not self.rent_ok:
            return 'excluded', self.env['stock.location'].browse(), 'Inactiva / No arrendable'

        fleet_locs = avail_locs | reserved_locs
        quants = self.env['stock.quant'].search([
            ('product_id', '=', prod.id),
            ('location_id', 'in', fleet_locs.ids),
            ('quantity', '>', 0),
        ])
        if not quants:
            return 'excluded', self.env['stock.location'].browse(), 'Sin stock en circuito de arriendo'

        # 1. Revisar si la unidad está físicamente en Bod Shw Rm (y libre de reserva de salida)
        shw_quants = quants.filtered(lambda q: q.location_id in avail_locs)
        if shw_quants:
            primary_loc = shw_quants[0].location_id
            free_qty = sum((q.quantity - q.reserved_quantity) for q in shw_quants)
            if free_qty >= 1.0:
                return 'in_stock', primary_loc, f"Disponible ({primary_loc.complete_name})"
            return 'reserved', primary_loc, f"Reservado en Showroom ({primary_loc.complete_name})"

        # 2. Está en una ubicación operativa (Prep. Orders, Packing, Alquileres, PickUp Returns, QC, Sanitize, 5aSec, Reparaciones)
        opr_quants = quants.filtered(lambda q: q.location_id in reserved_locs)
        primary_loc = (opr_quants or quants)[0].location_id
        loc_full = primary_loc.complete_name or primary_loc.name or 'OPR'
        if 'alquiler' in loc_full.lower():
            label = f"En arriendo ({loc_full})"
        elif 'qc' in loc_full.lower() or 'sanitize' in loc_full.lower() or '5asec' in loc_full.lower() or 'reparaciones' in loc_full.lower():
            label = f"Post-arriendo / QC ({loc_full})"
        elif 'pickup' in loc_full.lower():
            label = f"Retirada en tránsito ({loc_full})"
        else:
            label = f"En preparación / despacho ({loc_full})"
        return 'reserved', primary_loc, label

    @api.model
    def _compute_bo_variant_inventory_rows(self, update_odoo_status=True, filter_bo_skus=None):
        """
        Calcula la tabla consolidada por SKU de variante BO para sincronizar / exportar a BackOffice
        con las columnas exactas de inventory-import-template.csv:
            sku, garment_name, variant_title, stocked, reserved, in_stock
        Dado que múltiples prendas físicas iguales comparten el mismo código de variante BO (hasta talla),
        stocked, reserved e in_stock suman todas las unidades físicas activas de esa variante.
        """
        avail_locs, reserved_locs = self._get_bo_rental_locations()
        dom = [
            ('active', '=', True),
            ('rent_ok', '=', True),
            ('type', '=', 'consu'),
        ]
        if filter_bo_skus:
            sku_list = [s.strip() for s in filter_bo_skus if s and s.strip()]
            if sku_list:
                or_terms = []
                for s in sku_list:
                    or_terms.extend([
                        ('x_bo_sku', '=ilike', s),
                        ('default_code', '=ilike', s),
                        ('default_code', '=ilike', f'{s}-%'),
                    ])
                dom += (['|'] * (len(or_terms) - 1)) + or_terms

        templates = self.search(dom, order='default_code asc, id asc')
        grouped = {}
        updated_units = 0

        for tmpl in templates:
            variant_sku, variant_title = self._extract_bo_variant_sku_and_size(tmpl)
            if not variant_sku:
                continue

            state, primary_loc, status_label = tmpl._evaluate_unit_bo_availability(
                avail_locs=avail_locs,
                reserved_locs=reserved_locs,
            )
            if state == 'excluded':
                continue

            if update_odoo_status:
                upd_vals = {}
                if tmpl.x_bo_operational_status != status_label:
                    upd_vals['x_bo_operational_status'] = status_label
                if 'x_studio_estado_operativo_bo' in tmpl._fields and tmpl.x_studio_estado_operativo_bo != status_label:
                    upd_vals['x_studio_estado_operativo_bo'] = status_label
                if primary_loc and 'x_studio_ubicacion_actual_1' in tmpl._fields and tmpl.x_studio_ubicacion_actual_1 != primary_loc:
                    upd_vals['x_studio_ubicacion_actual_1'] = primary_loc.id
                if not tmpl.x_bo_sku:
                    upd_vals['x_bo_sku'] = variant_sku
                if upd_vals:
                    tmpl.with_context(skip_bo_outbound=True).write(upd_vals)
                    updated_units += 1

            garment_clean = (
                getattr(tmpl, 'x_studio_bo_prenda', False)
                or getattr(tmpl, 'x_studio_descripcion', False)
                or re.sub(r'\s+(XXS|XS|S|M|L|XL|XXL|XSML|SML|MDM|LRG|XLRG|T\d+|Talla\s+\S+)\s*$', '', tmpl.name or '', flags=re.I).strip()
                or tmpl.name
            )

            bucket = grouped.setdefault(variant_sku, {
                'sku': variant_sku,
                'garment_name': garment_clean,
                'variant_title': variant_title or 'UNQ',
                'stocked': 0,
                'reserved': 0,
                'in_stock': 0,
            })
            bucket['stocked'] += 1
            if state == 'in_stock':
                bucket['in_stock'] += 1
            else:
                bucket['reserved'] += 1

        return list(grouped.values()), updated_units

    @api.model
    def _get_candidate_units_for_bo_sku(self, bo_sku=None, garment_name=None, include_non_rental=False, allow_name_fallback=True):
        # include_non_rental=True: también considera productos con Alquiler desactivado
        # (rent_ok=False). Se usa SOLO para detectar que una ficha ya existe (y así
        # actualizarla en vez de duplicarla); la SELECCIÓN de unidades para arrendar
        # mantiene el filtro rent_ok=True (include_non_rental=False, por defecto).
        # allow_name_fallback=False: NO caer al match por nombre/descripción de prenda
        # cuando el SKU no encuentra unidad. El nombre de prenda es COMPARTIDO por todas
        # las tallas (p.ej. "Abrigo Balmoral" = M, S, XS, L, XL), así que el fallback
        # pega una talla vacía a la unidad de otra talla. En inventario el match debe ser
        # estricto por SKU/talla (allow_name_fallback=False) para evitar esas falsas
        # incongruencias y, peor, que el reconcile toque la unidad de otra talla.
        Product = self.env['product.product']
        rent_f = [] if include_non_rental else [('rent_ok', '=', True)]
        token = (bo_sku or '').strip()
        candidates = Product.browse()

        if token:
            if UUID_RE.match(token) and 'x_studio_id_bo_variante' in Product._fields:
                direct = Product.search([
                    ('active', '=', True),
                    *rent_f,
                    ('x_studio_id_bo_variante', '=ilike', token),
                ])
                if direct:
                    candidates |= direct
                    bo_skus = [s for s in direct.mapped('x_bo_sku') if s]
                    if bo_skus:
                        token = bo_skus[0]
                    elif direct[0].default_code:
                        token = UNIT_SUFFIX_RE.sub('', direct[0].default_code).strip()

            if token and not UUID_RE.match(token):
                base_token = UNIT_SUFFIX_RE.sub('', token).strip()
                domain = [
                    ('active', '=', True),
                    *rent_f,
                    '|',
                    ('x_bo_sku', '=ilike', base_token),
                    '|',
                    ('default_code', '=ilike', base_token),
                    ('default_code', '=ilike', f'{base_token}-%'),
                ]
                candidates |= Product.search(domain)

        if allow_name_fallback and not candidates and garment_name:
            name_clean = garment_name.strip()
            candidates |= Product.search([('name', '=ilike', name_clean), ('active', '=', True), *rent_f])
            if not candidates and 'x_studio_descripcion' in Product._fields:
                candidates |= Product.search([('x_studio_descripcion', '=ilike', name_clean), ('active', '=', True), *rent_f])

        return candidates.sorted(key=lambda p: (p.default_code or 'ZZZZ', p.id))

    @api.model
    def _select_available_unit_for_bo_sku(self, bo_sku=None, garment_name=None, qty_needed=1.0, preferred_product_ids=None):
        """
        Selecciona la unidad física específica (product.product único con su propio default_code y barcode)
        que esté físicamente libre dentro de 'Oui/Bod Shw Rm' (filtrando subárbol BTL o The Collection según el canal).
        """
        candidates = self._get_candidate_units_for_bo_sku(
            bo_sku=bo_sku,
            garment_name=garment_name,
        )
        if not candidates:
            return self.env['product.product'].browse(), False, (
                f"No se encontró ninguna unidad física de alquiler en Odoo para SKU '{bo_sku or garment_name}'."
            )

        if preferred_product_ids:
            already_assigned = candidates.filtered(lambda p: p.id in preferred_product_ids)
            if already_assigned:
                chosen = already_assigned[0]
                return chosen, True, (
                    f"Unidad ya asignada mantenida: {chosen.default_code or chosen.name} (Barcode: {chosen.barcode or 'N/A'})"
                )

        avail_locs, reserved_locs = self._get_bo_rental_locations()
        is_btl = is_btl_sku(bo_sku)

        if is_btl:
            channel_locs = avail_locs.filtered(lambda l: 'btl' in (l.complete_name or '').lower())
        else:
            channel_locs = avail_locs.filtered(lambda l: 'the collection' in (l.complete_name or '').lower())
        preferred_locs = channel_locs or avail_locs

        Quant = self.env['stock.quant']
        best_unit = self.env['product.product'].browse()
        best_loc_name = ''
        checked_details = []

        # 1. Buscar primero en la sububicación exacta del canal dentro de Bod Shw Rm (Racks TCN o Garmets BTL)
        for loc_pool in (preferred_locs, avail_locs):
            if best_unit or not loc_pool:
                break
            for unit in candidates:
                quants = Quant.search([
                    ('product_id', '=', unit.id),
                    ('location_id', 'in', loc_pool.ids),
                    ('quantity', '>', 0),
                ])
                avail_qty = sum((q.quantity - q.reserved_quantity) for q in quants)
                if loc_pool == preferred_locs:
                    loc_tag = quants[0].location_id.name if quants else 'Fuera ShwRm'
                    checked_details.append(f"{unit.default_code or unit.id}:{loc_tag}(disp={avail_qty:g})")
                if avail_qty >= qty_needed:
                    best_unit = unit
                    best_loc_name = quants[0].location_id.complete_name
                    break

        if best_unit:
            return best_unit, True, (
                f"Unidad disponible en Bod Shw Rm seleccionada: {best_unit.default_code or best_unit.name} "
                f"[{best_loc_name}] (Barcode: {best_unit.barcode or 'N/A'})"
            )

        fallback_unit = candidates[0]
        _, cur_loc, cur_label = fallback_unit.product_tmpl_id._evaluate_unit_bo_availability(
            avail_locs=avail_locs,
            reserved_locs=reserved_locs,
        )
        return fallback_unit, False, (
            f"Sin unidades libres en Bod Shw Rm para SKU '{bo_sku or garment_name}' "
            f"[{', '.join(checked_details[:6])}]. Asignado fallback: {fallback_unit.default_code or fallback_unit.name} ({cur_label})"
        )

    @api.model
    def upsert_from_bo_garment(self, row, dry_run=False):
        garment_uuid = (row.get('Id') or row.get('ID') or '').strip()
        name = (row.get('Nombre') or '').strip()
        brand_name = (row.get('Marca') or '').strip()
        cats_raw = (row.get('Categorías') or '').strip()

        if not name and not garment_uuid:
            return 'skipped', self.browse(), 'Fila de prenda sin Nombre ni Id.'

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

        # ¿La prenda es Book The Look? El row de catálogo no trae SKU. Rama estable: si sus
        # unidades ya tienen categoría, se respeta su rama (el SKU puede cambiar de
        # nomenclatura); si no, se decide por el SKU. Por defecto, The Collection (la mayoría).
        sku_col = (row.get('SKU') or row.get('sku') or '').strip()
        unidades = self.browse()
        if garment_uuid and 'x_studio_id_bo_prenda' in self._fields:
            unidades = self.search(
                [('x_studio_id_bo_prenda', '=', garment_uuid), ('default_code', '!=', False)], limit=20)
        categ_actual = unidades.filtered('categ_id')[:1].categ_id
        if categ_actual:
            is_btl_garment = 'book the look' in (categ_actual.complete_name or '').lower()
        elif sku_col:
            is_btl_garment = is_btl_sku(sku_col)
        else:
            is_btl_garment = any(is_btl_sku(u.default_code) for u in unidades)

        cat_uuids = [c.strip() for c in cats_raw.split(',') if c.strip()]
        primary_categ = self.env['product.category'].browse()
        primary_cat_uuid = ''  # el ID de BO de la categoría elegida, para guardarlo en la prenda
        primary_es_paraguas = False
        tag_ids = []       # tipos → x_studio_clasificacion_de_la_prenda
        estilo_ids = []    # estilos → x_studio_estilos
        if cat_uuids:
            Category = self.env['product.category']
            Tag = self.env['product.tag']
            for cu in cat_uuids:
                # La categoría se liga por su ID de BO (no por el SKU), en la rama correcta.
                cat = Category._find_category_by_bo_uuid(cu, is_btl_garment)
                if cat:
                    # Se prefiere la específica: una paraguas (TOPS, Exterior…) es desplazada
                    # por una específica (Camisas, Parkas…) si la prenda trae ambas.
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
                    # No resuelve a una categoría del árbol: es un estilo. La etiqueta de estilo
                    # la crea el sync de categorías (con su nombre); aquí solo se enlaza.
                    style = Tag._find_bo_style(cu)
                    if style:
                        estilo_ids.append(style.id)

        brand_partner = self.env['res.partner'].browse()
        if brand_name:
            brand_partner = self.env['res.partner'].search(
                [('name', '=ilike', brand_name), ('is_company', '=', True)], limit=1
            ) or self.env['res.partner']._oulalab_find_bo_brand(brand_name)

        existing = self.browse()
        if garment_uuid:
            uuid_terms = []
            for fname in ('x_studio_id_bo_prenda', 'bo_garment_id'):
                if fname in self._fields:
                    uuid_terms.append((fname, '=', garment_uuid))
            if uuid_terms:
                dom = (['|'] * (len(uuid_terms) - 1) + uuid_terms) if len(uuid_terms) > 1 else uuid_terms
                existing = self.search(dom)

        if not existing and sku_col:
            existing = self._get_candidate_units_for_bo_sku(bo_sku=sku_col, garment_name=name).mapped('product_tmpl_id')

        if not existing and name:
            domain = ['|', ('name', '=ilike', name), ('name', 'ilike', f' {name} ')]
            if 'x_studio_descripcion' in self._fields:
                domain = ['|', ('x_studio_descripcion', '=ilike', name)] + domain
            existing = self.search(domain)

        vals = {
            'rent_ok': True,
        }
        if garment_uuid:
            vals['x_studio_id_bo_prenda'] = garment_uuid
            vals['bo_garment_id'] = garment_uuid
        if brand_name:
            # La forma final (nombre propio, siglas, marca de BO) la fija product_brand.py.
            vals['x_studio_marca'] = brand_name
        if brand_partner:
            vals['x_studio_nombre_marca_grupo_industrial'] = brand_partner.id
            if 'x_bo_brand_uuid' in brand_partner._fields and brand_partner.x_bo_brand_uuid:
                vals['x_bo_brand_uuid'] = brand_partner.x_bo_brand_uuid
        if primary_categ:
            vals['categ_id'] = primary_categ.id
        if primary_cat_uuid:
            vals['x_bo_category_uuid'] = primary_cat_uuid
        vals.update(photo_slots)
        if photos:
            vals['x_bo_photo_urls'] = '\n'.join(photos)
            vals['x_bo_main_image_url'] = last_photo_url
        if tag_ids:
            vals['x_studio_clasificacion_de_la_prenda'] = [(4, tid) for tid in tag_ids]
        if estilo_ids and 'x_studio_estilos' in self._fields:
            vals['x_studio_estilos'] = [(4, sid) for sid in estilo_ids]

        if existing:
            if not dry_run:
                write_vals = dict(vals)
                if last_photo_url:
                    needs_img = existing.filtered(lambda t: not t.image_1920)
                    if needs_img:
                        img_b64 = self._download_image_b64_from_url(last_photo_url)
                        if img_b64:
                            try:
                                needs_img.with_context(skip_bo_outbound=True).write(
                                    self._filter_existing_fields({**write_vals, 'image_1920': img_b64})
                                )
                                rem = existing - needs_img
                                if rem:
                                    rem.with_context(skip_bo_outbound=True).write(self._filter_existing_fields(write_vals))
                            except Exception:
                                existing.with_context(skip_bo_outbound=True).write(self._filter_existing_fields(write_vals))
                        else:
                            existing.with_context(skip_bo_outbound=True).write(self._filter_existing_fields(write_vals))
                    else:
                        existing.with_context(skip_bo_outbound=True).write(self._filter_existing_fields(write_vals))
                else:
                    existing.with_context(skip_bo_outbound=True).write(self._filter_existing_fields(write_vals))
            return 'updated', existing[:1], f"Prenda maestra sincronizada en {len(existing)} unidad(es) ({name} | {len(photos)} foto(s))"

        create_vals = {
            'name': name or garment_uuid,
            'x_studio_descripcion': name or False,
            'type': 'consu',
            'tracking': 'none',
            'is_storable': True,
            # Prenda de catálogo = arriendo: NO marcar como venta. Pasa a venta solo
            # cuando se retira/liquida (regla OulaLab: alquiler y venta son excluyentes).
            'sale_ok': False,
            'rent_ok': True,
            **vals,
        }
        if not dry_run:
            if last_photo_url:
                img_b64 = self._download_image_b64_from_url(last_photo_url)
                if img_b64:
                    create_vals['image_1920'] = img_b64
            try:
                existing = self.with_context(skip_bo_outbound=True).create(self._filter_existing_fields(create_vals))
            except Exception:
                create_vals.pop('image_1920', None)
                existing = self.with_context(skip_bo_outbound=True).create(self._filter_existing_fields(create_vals))
        return 'created', existing, f"Prenda maestra creada ({name} | {len(photos)} foto(s))"

    @api.model
    def _next_unique_barcode(self, rep_barcode, bo_sku, seq_num):
        Product = self.env['product.product']
        candidate = ''
        if rep_barcode:
            m = re.match(r'^(.+?)(\d{5})$', rep_barcode.strip())
            if m:
                candidate = f"{m.group(1)}{seq_num:05d}"
        if not candidate:
            candidate = f"{bo_sku}-{seq_num:05d}".replace('-', '')
        while Product.with_context(active_test=False).search_count([('barcode', '=', candidate)]):
            seq_num += 1
            candidate = f"{bo_sku.replace('-', '')}{seq_num:05d}"
        return candidate

    @api.model
    def cron_archive_sold_garments(self):
        """Regla OulaLab: una prenda vendida por subasta o venta directa se archiva y
        sale de las vistas, aunque quede en cantidad 0 interna. Ambas ventas entregan la
        unidad a la ubicacion de cliente 'Cliente Venta Directa y Subastas'. Este cron
        archiva cualquier prenda activa con stock en esa ubicacion (catch-all para ventas
        directas y para lo que no cubra el hook inmediato de subastas). Excluye la bolsa
        de packaging (OULABAG), que no es una prenda vendida."""
        Loc = self.env['stock.location']
        locs = Loc.search([
            ('usage', '=', 'customer'),
            '|', ('name', 'ilike', 'Subasta'), ('name', 'ilike', 'Venta Directa'),
        ])
        if not locs:
            return 0
        quants = self.env['stock.quant'].search([
            ('location_id', 'in', locs.ids), ('quantity', '>', 0),
        ])
        tmpls = quants.mapped('product_id.product_tmpl_id').filtered(
            lambda t: t.active and t.type == 'consu'
            and 'OULABAG' not in (t.default_code or '').upper()
        )
        if tmpls:
            # Prenda vendida: queda como venta (sale_ok), deja de arrendarse (rent_ok) y se
            # archiva. Archivar también la(s) variante(s): el write sobre la plantilla no
            # siempre cascada a product.product, dejando variantes activas huérfanas.
            tmpls.with_context(skip_bo_outbound=True).write(
                {'active': False, 'rent_ok': False, 'sale_ok': True})
            variants = tmpls.with_context(active_test=False).mapped('product_variant_ids')
            variants.filtered(lambda v: v.active).with_context(skip_bo_outbound=True).write(
                {'active': False})
        return len(tmpls)

    def _reconcile_bo_unit_count_and_stock(self, bo_sku, target_stocked, target_in_stock, base_vals, garment_name, dry_run=False):
        """
        Garantiza que cada unidad de prenda tenga su propio product.template/product.product único
        con cantidad = 1 sin uso de números de serie/lote (tracking='none'), ubicando las unidades
        disponibles en 'Oui/Bod Shw Rm' (Racks TCN o Garmets BTL).
        """
        units = self._get_candidate_units_for_bo_sku(bo_sku=bo_sku, garment_name=garment_name, allow_name_fallback=False)
        tmpls = units.mapped('product_tmpl_id')
        avail_locs, reserved_locs = self._get_bo_rental_locations()
        fleet_locs = avail_locs | reserved_locs
        is_btl = is_btl_sku(bo_sku)
        target_loc = self._get_default_showroom_rack_location(is_btl=is_btl)
        Quant = self.env['stock.quant']

        created_extra = 0
        if target_stocked > len(tmpls) and bo_sku:
            existing_codes = set(tmpls.mapped('default_code'))
            max_seq = 0
            for code in existing_codes:
                m = re.search(r'-(\d{4,6})$', code or '')
                if m:
                    max_seq = max(max_seq, int(m.group(1)))

            rep = tmpls[:1]
            rep_barcode = rep.barcode if rep else ''
            needed = target_stocked - len(tmpls)
            for _ in range(needed):
                max_seq += 1
                new_code = f"{bo_sku}-{max_seq:05d}"
                new_barcode = self._next_unique_barcode(rep_barcode, bo_sku, max_seq)
                if dry_run:
                    created_extra += 1
                    continue
                unit_specific_vals = {
                    'default_code': new_code,
                    'barcode': new_barcode,
                    'tracking': 'none',
                    'is_storable': True,
                    **self._filter_existing_fields(base_vals),
                }
                if target_loc and 'x_studio_ubicacion_actual_1' in self._fields:
                    unit_specific_vals['x_studio_ubicacion_actual_1'] = target_loc.id

                if rep:
                    new_tmpl = rep.with_context(skip_bo_outbound=True).copy(unit_specific_vals)
                else:
                    create_vals = {
                        'name': garment_name or bo_sku,
                        'x_studio_descripcion': garment_name or False,
                        'type': 'consu',
                        # La unidad hereda el modo del maestro: si es arrendable (rent_ok),
                        # NO es de venta; si está retirada, sí. Alquiler y venta excluyentes.
                        'sale_ok': not base_vals.get('rent_ok', True),
                        'rent_ok': True,
                        **unit_specific_vals,
                    }
                    new_tmpl = self.with_context(skip_bo_outbound=True).create(create_vals)
                tmpls |= new_tmpl
                created_extra += 1

        if not dry_run and target_loc and bo_sku:
            units = self._get_candidate_units_for_bo_sku(bo_sku=bo_sku, garment_name=garment_name, allow_name_fallback=False)
            avail_quants = Quant.search([
                ('product_id', 'in', units.ids),
                ('location_id', 'in', avail_locs.ids),
                ('quantity', '>', 0),
            ])
            current_in_stock = int(round(sum(max(0.0, q.quantity - q.reserved_quantity) for q in avail_quants)))

            # Solo inicializar en Bod Shw Rm aquellas unidades nuevas/huérfanas que aún no tienen quant=1 en ninguna ubicación
            if target_in_stock > current_in_stock:
                missing_avail = target_in_stock - current_in_stock
                for unit in units:
                    if missing_avail <= 0:
                        break
                    u_fleet = Quant.search([
                        ('product_id', '=', unit.id),
                        ('location_id', 'in', fleet_locs.ids),
                        ('quantity', '>', 0),
                    ])
                    if sum(max(0.0, q.quantity) for q in u_fleet) < 1.0:
                        # No se pueden crear quants para consumibles no almacenables:
                        # asegurar que la ficha quede como almacenable (is_storable) antes
                        # de inicializar su stock. Evita "Quants cannot be created for
                        # consumables or services" en fichas recién creadas desde cero.
                        if not unit.is_storable:
                            unit.product_tmpl_id.with_context(skip_bo_outbound=True).write({'is_storable': True})
                            unit.product_tmpl_id.flush_recordset(['is_storable'])
                        Quant.with_context(skip_bo_outbound=True)._update_available_quantity(
                            unit, target_loc, 1.0
                        )
                        if 'x_studio_ubicacion_actual_1' in unit.product_tmpl_id._fields:
                            unit.product_tmpl_id.with_context(skip_bo_outbound=True).write({
                                'x_studio_ubicacion_actual_1': target_loc.id,
                            })
                        missing_avail -= 1

        # Enforcement "cada unidad = 1": tras reconciliar, garantizar que cada ficha de
        # este SKU quede con cantidad 1, sin serie y en una sola ubicacion. Corrige deriva
        # puntual (una unidad en 2, series sueltas, multi-ubicacion) SIN reducir la flota:
        # las fichas distintas se conservan, solo se normaliza cada unidad a 1. Es el guard
        # automatico de la regla de inventario (antes solo existia como saneo manual).
        if not dry_run and bo_sku:
            operator = self.env['oulalab.barcode.operator'].sudo()
            final_units = self._get_candidate_units_for_bo_sku(bo_sku=bo_sku, garment_name=garment_name, allow_name_fallback=False)
            for unit in final_units:
                try:
                    operator.enforce_single_unit_no_serial(unit)
                except Exception:
                    # No bloquear el import por una ficha puntual; queda para el saneo manual.
                    pass

        return created_extra

    @api.model
    def _bo_inferir_marca_categoria(self, garment_uuid, sku):
        """Marca y categoría para una unidad de inventario, tomadas del maestro de su prenda.

        Las filas de inventario de BO no traen marca ni categoría, pero el maestro (otra unidad
        de la misma prenda, por ``x_studio_id_bo_prenda``) sí. La categoría se liga por el ID de
        BO guardado en el maestro (``x_bo_category_uuid``), no por el SKU, que puede cambiar de
        nomenclatura; la rama (Book The Look / The Collection) se toma de la categoría del
        maestro y, si no tuviera, del SKU. Devuelve un dict solo con lo que haya."""
        out = {}
        if not garment_uuid or 'x_studio_id_bo_prenda' not in self._fields:
            return out
        master = self.search(
            ['&', ('x_studio_id_bo_prenda', '=', garment_uuid),
             '|', ('categ_id', '!=', False), ('x_bo_category_uuid', '!=', False)], limit=1)
        if not master:
            return out
        Category = self.env['product.category']
        is_btl = self._bo_rama_btl(master.categ_id, sku)
        categ = Category.browse()
        if master.x_bo_category_uuid:
            categ = Category._find_category_by_bo_uuid(master.x_bo_category_uuid, is_btl)
            out['x_bo_category_uuid'] = master.x_bo_category_uuid
        if not categ and master.categ_id:
            categ = Category._bo_categ_in_branch(master.categ_id, is_btl)
        if categ:
            out['categ_id'] = categ.id
        if 'x_studio_marca' in self._fields and master.x_studio_marca:
            out['x_studio_marca'] = master.x_studio_marca
        if ('x_studio_nombre_marca_grupo_industrial' in self._fields
                and master.x_studio_nombre_marca_grupo_industrial):
            out['x_studio_nombre_marca_grupo_industrial'] = master.x_studio_nombre_marca_grupo_industrial.id
        # La marca también se liga por su UUID de BO (las siglas del SKU tienen duplicados).
        if master.x_bo_brand_uuid:
            out['x_bo_brand_uuid'] = master.x_bo_brand_uuid
        return out

    @api.model
    def upsert_from_bo_inventory(self, row, dry_run=False):
        """
        Soporta tanto el CSV de exportación BO (SKU, Prenda, Variante, Stock, Disponible, Unidades sobrevendidas)
        como la plantilla inventory-import-template.csv (sku, garment_name, variant_title, stocked, reserved, in_stock).
        Corrige automáticamente los UUIDs de prenda y variante cuando estaban invertidos o duplicados en Odoo.
        """
        sku = (row.get('SKU') or row.get('sku') or '').strip()
        garment_name = (row.get('Prenda') or row.get('garment_name') or '').strip()
        variant_size = (row.get('Variante') or row.get('variant_title') or '').strip()
        garment_uuid = (row.get('ID de prenda') or '').strip()
        variant_uuid = (row.get('ID de variante') or '').strip()
        op_status = (row.get('Estado operativo') or '').strip()

        def _to_int(val):
            if val is None or str(val).strip() == '':
                return 0
            try:
                return int(float(str(val).strip()))
            except (ValueError, TypeError):
                return 0

        bo_stock_qty = _to_int(row.get('Stock') if row.get('Stock') not in (None, '') else row.get('stocked'))
        bo_avail_qty = _to_int(row.get('Disponible') if row.get('Disponible') not in (None, '') else row.get('in_stock'))
        oversold_qty = _to_int(row.get('Unidades sobrevendidas'))

        if not sku and not garment_name:
            return 'skipped', self.browse(), 'Fila de inventario sin SKU ni nombre de prenda.'

        sku_base = UNIT_SUFFIX_RE.sub('', sku).strip().upper()
        existing_tmpls = self._get_candidate_units_for_bo_sku(
            bo_sku=sku_base, garment_name=garment_name, include_non_rental=True, allow_name_fallback=False,
        ).mapped('product_tmpl_id')
        if not existing_tmpls and variant_uuid and 'x_studio_id_bo_variante' in self._fields:
            existing_tmpls |= self.search([('x_studio_id_bo_variante', '=', variant_uuid)])
        if not existing_tmpls and garment_uuid and 'x_studio_id_bo_prenda' in self._fields:
            existing_tmpls |= self.search([('x_studio_id_bo_prenda', '=', garment_uuid), ('default_code', '=', False)])

        # Validacion regla OulaLab: si BO reporta la prenda con cantidad >= 1 pero en Odoo
        # NO existe activa y SI existe ARCHIVADA (p.ej. ya se vendio por subasta/venta
        # directa), NO se crea una prenda nueva a ciegas. Se marca para validar: puede ser
        # un reingreso real (reactivar la ficha) o un dato stale de BO (una prenda vendida
        # no vuelve a estar disponible). Evita duplicar fichas de prendas ya dadas de baja.
        if not existing_tmpls and (bo_stock_qty >= 1 or bo_avail_qty >= 1):
            archived_tmpls = self.with_context(active_test=False)._get_candidate_units_for_bo_sku(
                bo_sku=sku_base, garment_name=garment_name, include_non_rental=True, allow_name_fallback=False,
            ).mapped('product_tmpl_id').filtered(lambda t: not t.active)
            if archived_tmpls:
                codes = ', '.join([c for c in archived_tmpls.mapped('default_code') if c][:5]) or \
                    ', '.join(archived_tmpls.mapped('display_name')[:3])
                return 'skipped', archived_tmpls[:1], (
                    f"[ALERTA] BO reporta '{sku_base or garment_name}' con stock "
                    f"({bo_stock_qty}/{bo_avail_qty}) pero en Odoo la prenda esta ARCHIVADA "
                    f"({codes}). No se crea una ficha nueva: validar si es un reingreso real "
                    f"(reactivar la ficha) o un dato stale (una prenda vendida no vuelve a estar "
                    f"disponible)."
                )

        is_retired = op_status.lower() in ('retirado', 'baja', 'inactivo', 'archived')
        vals = {
            'rent_ok': not is_retired,
            # Venta y arriendo excluyentes: una prenda retirada pasa a venta (sale_ok=True)
            # y deja de ser arrendable; una prenda en flota es arriendo y NO venta.
            'sale_ok': is_retired,
            'tracking': 'none',
            'x_bo_sku': sku_base or False,
        }
        if sku_base:
            vals['x_studio_medusa_sku'] = sku_base
            if '-' in sku_base:
                parts = sku_base.split('-')
                if parts[-1] in SIZE_TOKENS:
                    vals['x_studio_codigo_estilo'] = '-'.join(parts[:-1])
        if op_status:
            vals['x_bo_operational_status'] = op_status
        if garment_uuid:
            vals['x_studio_id_bo_prenda'] = garment_uuid
            vals['bo_garment_id'] = garment_uuid
        if variant_uuid:
            vals['x_studio_id_bo_variante'] = variant_uuid
        if variant_size.upper() in SIZE_TOKENS:
            vals['x_studio_talla'] = variant_size.upper()

        if is_btl_sku(sku_base):
            cfg = self.env['oulalab.bo.stock.config'].get_active_config()
            if 'preparation_time' in self._fields:
                vals['preparation_time'] = float(cfg.btl_prep_days * 24)
            if 'extra_daily' in self._fields:
                vals['extra_daily'] = cfg.btl_late_fee_daily

        # Marca y categoría a heredar del maestro de la prenda (la fila de inventario no las trae).
        inferidos = self._bo_inferir_marca_categoria(garment_uuid, sku_base)

        if existing_tmpls:
            if garment_uuid or variant_uuid:
                img_dom = [('x_bo_main_image_url', '!=', False)]
                u_terms = []
                if garment_uuid and 'x_studio_id_bo_prenda' in self._fields:
                    u_terms.append(('x_studio_id_bo_prenda', '=', garment_uuid))
                if variant_uuid and 'x_studio_id_bo_variante' in self._fields:
                    u_terms.append(('x_studio_id_bo_variante', '=', variant_uuid))
                if u_terms:
                    img_dom += (['|'] * (len(u_terms) - 1) + u_terms) if len(u_terms) > 1 else u_terms
                    donor = self.search(img_dom, limit=1)
                    if donor:
                        for idx_i in range(1, 10):
                            fn = f'x_bo_image_url_{idx_i}'
                            if donor[fn]:
                                vals[fn] = donor[fn]
                        if donor.x_bo_main_image_url:
                            vals['x_bo_main_image_url'] = donor.x_bo_main_image_url
                        if donor.x_bo_photo_urls:
                            vals['x_bo_photo_urls'] = donor.x_bo_photo_urls

            if not dry_run:
                existing_tmpls.with_context(skip_bo_outbound=True).write(self._filter_existing_fields(vals))
                # Completar marca y categoría solo en las unidades que no las tienen: no se pisa
                # lo ya cargado (que puede ser correcto), solo se rellena lo vacío de las huérfanas.
                for tmpl in existing_tmpls:
                    parche = {}
                    if inferidos.get('categ_id') and not tmpl.categ_id:
                        parche['categ_id'] = inferidos['categ_id']
                    if inferidos.get('x_bo_category_uuid') and not tmpl.x_bo_category_uuid:
                        parche['x_bo_category_uuid'] = inferidos['x_bo_category_uuid']
                    if inferidos.get('x_bo_brand_uuid') and not tmpl.x_bo_brand_uuid:
                        parche['x_bo_brand_uuid'] = inferidos['x_bo_brand_uuid']
                    if (inferidos.get('x_studio_marca') and 'x_studio_marca' in tmpl._fields
                            and not tmpl.x_studio_marca):
                        parche['x_studio_marca'] = inferidos['x_studio_marca']
                    if (inferidos.get('x_studio_nombre_marca_grupo_industrial')
                            and 'x_studio_nombre_marca_grupo_industrial' in tmpl._fields
                            and not tmpl.x_studio_nombre_marca_grupo_industrial):
                        parche['x_studio_nombre_marca_grupo_industrial'] = inferidos['x_studio_nombre_marca_grupo_industrial']
                    if parche:
                        tmpl.with_context(skip_bo_outbound=True).write(self._filter_existing_fields(parche))
                for tmpl in existing_tmpls.filtered(lambda t: not t.default_code and sku_base):
                    tmpl.with_context(skip_bo_outbound=True).write({'default_code': f'{sku_base}-00001'})

            extra_created = self._reconcile_bo_unit_count_and_stock(
                bo_sku=sku_base,
                target_stocked=bo_stock_qty,
                target_in_stock=bo_avail_qty,
                base_vals={**vals, **inferidos},
                garment_name=garment_name,
                dry_run=dry_run,
            )

            # Calcular estado real en Odoo según ubicación actual (Bod Shw Rm vs OPR/Alquileres) para mostrar congruencia
            odoo_rows, _ = self._compute_bo_variant_inventory_rows(
                update_odoo_status=(not dry_run),
                filter_bo_skus=[sku_base] if sku_base else None,
            )
            snap = odoo_rows[0] if odoo_rows else {'stocked': len(existing_tmpls) + extra_created, 'in_stock': 0, 'reserved': 0}
            msg = (
                f"SKU BO {sku_base}: Odoo Físico [Stocked={snap['stocked']}, "
                f"Bod Shw Rm Disp={snap['in_stock']}, Reservado/OPR={snap['reserved']}]"
            )
            if extra_created:
                msg += f" (+{extra_created} unid. creada)"
            if oversold_qty > 0:
                msg += f" | ⚠️ SOBREVENDIDO BO: {oversold_qty} unid."
            return 'updated', existing_tmpls[:1], msg

        create_vals = {
            'name': garment_name or sku_base,
            'x_studio_descripcion': garment_name or False,
            'default_code': f'{sku_base}-00001' if sku_base else False,
            'barcode': f'{sku_base}-00001'.replace('-', '') if sku_base else False,
            'type': 'consu',
            'tracking': 'none',
            'is_storable': True,
            'sale_ok': is_retired,
            'rent_ok': not is_retired,
            **vals,
            **inferidos,
        }
        if not dry_run:
            existing_tmpls = self.with_context(skip_bo_outbound=True).create(self._filter_existing_fields(create_vals))

        extra_created = self._reconcile_bo_unit_count_and_stock(
            bo_sku=sku_base,
            target_stocked=max(1, bo_stock_qty),
            target_in_stock=bo_avail_qty,
            base_vals={**vals, **inferidos},
            garment_name=garment_name,
            dry_run=dry_run,
        )
        total_units = 1 + extra_created
        oversold_suffix = f" | ⚠️ SOBREVENDIDO BO: {oversold_qty} unid." if oversold_qty > 0 else ""
        return 'created', existing_tmpls, f"SKU BO {sku_base}: {total_units} unidad(es) individual(es) creada(s) en Bod Shw Rm{oversold_suffix}"

    def write(self, vals):
        res = super().write(vals)
        watched = {'name', 'default_code', 'categ_id', 'x_bo_operational_status', 'x_studio_talla', 'x_studio_marca', 'active', 'rent_ok'}
        if watched.intersection(vals.keys()) and not self.env.context.get('skip_bo_outbound'):
            Queue = self.env['oulalab.bo.outbound.queue'].sudo()
            for tmpl in self.filtered(lambda t: t.rent_ok):
                bo_sku = (tmpl.x_bo_sku or UNIT_SUFFIX_RE.sub('', (tmpl.default_code or ''))).strip()
                if bo_sku:
                    Queue.enqueue_sku_stock_update(bo_sku, event_type='product.updated')
        return res


class StockQuant(models.Model):
    _inherit = 'stock.quant'

    def write(self, vals):
        res = super().write(vals)
        if ('quantity' in vals or 'reserved_quantity' in vals or 'location_id' in vals) and not self.env.context.get('skip_bo_outbound'):
            ProductTmpl = self.env['product.template'].sudo()
            avail_locs, reserved_locs = ProductTmpl._get_bo_rental_locations()
            Queue = self.env['oulalab.bo.outbound.queue'].sudo()
            affected_tmpls = self.mapped('product_id.product_tmpl_id').filtered(lambda t: t.active and t.rent_ok)
            seen_skus = set()
            for tmpl in affected_tmpls:
                bo_sku, _ = ProductTmpl._extract_bo_variant_sku_and_size(tmpl)
                _, primary_loc, status_label = tmpl._evaluate_unit_bo_availability(
                    avail_locs=avail_locs,
                    reserved_locs=reserved_locs,
                )
                upd = {'x_bo_operational_status': status_label}
                if 'x_studio_estado_operativo_bo' in tmpl._fields:
                    upd['x_studio_estado_operativo_bo'] = status_label
                if primary_loc and 'x_studio_ubicacion_actual_1' in tmpl._fields:
                    upd['x_studio_ubicacion_actual_1'] = primary_loc.id
                tmpl.with_context(skip_bo_outbound=True).write(ProductTmpl._filter_existing_fields(upd))
                if bo_sku and bo_sku not in seen_skus:
                    seen_skus.add(bo_sku)
                    if 'oulalab.bo.outbound.queue' in self.env:
                        Queue.enqueue_sku_stock_update(bo_sku, event_type='inventory.location_changed')
        return res


class ProductProduct(models.Model):
    _inherit = 'product.product'

    # El mismo ID de categoría de BO, también a nivel de variante/unidad, para poder ligar la
    # categoría reclasificada de Odoo por ID sin depender del SKU.
    x_bo_category_uuid = fields.Char(
        string='UUID Categoría BO', related='product_tmpl_id.x_bo_category_uuid',
        store=True, index=True, readonly=False)
    x_bo_brand_uuid = fields.Char(
        string='UUID Marca BO', related='product_tmpl_id.x_bo_brand_uuid',
        store=True, index=True, readonly=False)
