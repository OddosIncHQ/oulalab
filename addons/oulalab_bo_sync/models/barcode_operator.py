import base64
from odoo import api, fields, models
from odoo.exceptions import UserError


class OulalabBarcodeOperator(models.AbstractModel):
    _name = 'oulalab.barcode.operator'
    _description = 'Motor Móvil de Código de Barras y Unicidad de Inventario OulaLab'

    # -------------------------------------------------------------------------
    # HELPERS DE BÚSQUEDA Y UBICACIÓN ACTUAL
    # -------------------------------------------------------------------------
    @api.model
    def _clean_scanned_code(self, raw_code):
        code = (raw_code or '').strip()
        if '/' in code and code.lower().startswith('http'):
            code = code.rstrip('/').split('/')[-1].strip()
        return code

    @api.model
    def _find_product_by_scan(self, raw_code):
        code = self._clean_scanned_code(raw_code)
        if not code:
            return self.env['product.product']
        Product = self.env['product.product'].with_context(active_test=False)
        prod = Product.search([
            '|', ('barcode', '=ilike', code), ('default_code', '=ilike', code),
        ], limit=1)
        if not prod:
            lot = self.env['stock.lot'].search([('name', '=ilike', code)], limit=1)
            if lot:
                prod = lot.product_id
        return prod

    @api.model
    def _find_location_by_keywords(self, keywords):
        Location = self.env['stock.location']
        for kw in keywords:
            loc = Location.search([
                ('usage', '=', 'internal'),
                ('complete_name', 'ilike', kw),
            ], order='id asc', limit=1)
            if loc:
                return loc
        return Location.browse()

    @api.model
    def _find_picking_type_by_keywords(self, keywords, code=False, warehouse=False):
        """Primer tipo de operación cuyo nombre contenga alguna de las palabras clave.

        ``code`` limita a ese código (p. ej. 'internal'). Con ``warehouse`` busca primero
        en los tipos de esa bodega y luego en los de su compañía, para no tomar el tipo de
        otra compañía solo porque tiene menor secuencia.
        """
        PT = self.env['stock.picking.type']
        domain = [('code', '=', code)] if code else []
        if warehouse:
            scopes = [[('warehouse_id', '=', warehouse.id)], [('company_id', '=', warehouse.company_id.id)]]
        else:
            scopes = [[]]
        for scope in scopes:
            for kw in keywords:
                pt = PT.search(domain + scope + [('name', 'ilike', kw)], limit=1)
                if pt:
                    return pt
        return PT.browse()

    @api.model
    def _get_product_current_location(self, product):
        """
        Obtiene la ubicación física real priorizando el último movimiento completado
        (sin importar si tiene Contacto o no e ignorando salidas a Ajustes de Inventario).
        """
        if not product:
            return self.env['stock.location'].browse()

        variants = product.product_tmpl_id.with_context(active_test=False).product_variant_ids
        variant_ids = variants.ids or [product.id]

        last_move = self.env['stock.move.line'].sudo().search([
            ('product_id', 'in', variant_ids),
            ('state', '=', 'done'),
            ('quantity', '>', 0),
            ('location_dest_id.usage', 'in', ('internal', 'transit', 'customer')),
        ], order='date desc, id desc', limit=1)
        if last_move:
            return last_move.location_dest_id

        quant = self.env['stock.quant'].sudo().search([
            ('product_id', 'in', variant_ids),
            ('quantity', '>', 0),
            ('location_id.usage', 'in', ('internal', 'transit', 'customer')),
        ], order='write_date desc, id desc', limit=1)
        if quant:
            return quant.location_id

        studio_loc = getattr(product.product_tmpl_id, 'x_studio_ubicacion_actual_1', False)
        if studio_loc:
            return studio_loc
        return self.env['stock.location'].browse()

    @api.model
    def _get_product_display_meta(self, product):
        tmpl = product.product_tmpl_id
        return {
            'image_url': f"/web/image/product.template/{tmpl.id}/image_128",
            'size': (getattr(tmpl, 'x_studio_talla', '') or '').strip(),
        }

    @api.model
    def _get_picking_types_for_mode(self, op_mode='picking', line_filter='all'):
        if op_mode == 'delivery':
            pt_tcn = self._find_picking_type_by_keywords(['entrega pedido tcn'])
            pt_btl = self._find_picking_type_by_keywords(['entrega pedido btl'])
        elif op_mode == 'return':
            pt_tcn = self._find_picking_type_by_keywords(['retiro de arriendos en terreno'])
            pt_btl = self._find_picking_type_by_keywords(['prendas retiradas a calidad'])
        else:
            pt_tcn = self._find_picking_type_by_keywords(['recolectar pedidos the collection', 'recolectar pedidos tcn'])
            pt_btl = self._find_picking_type_by_keywords(['recolectar pedidos btl'])

        pt_ids = []
        if line_filter in ('all', 'tcn') and pt_tcn:
            pt_ids.append(pt_tcn.id)
        if line_filter in ('all', 'btl') and pt_btl:
            pt_ids.append(pt_btl.id)
        return pt_ids, pt_tcn, pt_btl

    @api.model
    def operator_lookup_location(self, raw_code):
        code = self._clean_scanned_code(raw_code)
        if not code:
            return {'ok': False, 'message': 'Código de ubicación vacío.'}
        loc = self.env['stock.location'].search([
            ('usage', '=', 'internal'),
            '|', ('barcode', '=ilike', code), ('complete_name', '=ilike', code),
        ], limit=1)
        if not loc:
            return {'ok': False, 'message': f"Ubicación no encontrada para '{code}'."}
        return {
            'ok': True,
            'location_id': loc.id,
            'location_name': loc.complete_name,
            'message': f"Ubicación seleccionada: {loc.complete_name}",
        }

    @api.model
    def operator_lookup_picking(self, raw_code):
        """Busca una transferencia por QR (WH/..., RO-..., BTL-RO-...) para abrirla en vivo."""
        code = self._clean_scanned_code(raw_code)
        if not code:
            return {'ok': False, 'message': 'Código de operación vacío.'}

        Picking = self.env['stock.picking'].sudo()
        picking = Picking.search([('name', '=ilike', code)], limit=1)
        if not picking:
            picking = Picking.search([
                ('origin', '=ilike', code),
                ('state', 'not in', ('done', 'cancel')),
            ], order='id desc', limit=1)
        if not picking:
            return {'ok': False, 'message': f"No se encontró transferencia para '{code}'."}

        pcode = picking.picking_type_code
        screen = 'return' if pcode == 'incoming' else ('delivery' if pcode == 'outgoing' else 'picking')
        lines = []
        for mv in picking.move_ids.filtered(lambda m: m.state != 'cancel'):
            qty_req = mv.product_uom_qty
            qty_done = sum(mv.move_line_ids.mapped('quantity'))
            curr_loc = self._get_product_current_location(mv.product_id)
            meta = self._get_product_display_meta(mv.product_id)
            lines.append({
                'move_id': mv.id,
                'product_id': mv.product_id.id,
                'sku': mv.product_id.default_code or '',
                'barcode': mv.product_id.barcode or '',
                'name': mv.product_id.name,
                'image_url': meta['image_url'],
                'size': meta['size'],
                'location': curr_loc.complete_name if curr_loc else mv.location_id.complete_name,
                'location_short': curr_loc.name if curr_loc else mv.location_id.name,
                'qty_req': qty_req,
                'qty_done': qty_done,
                'done': qty_done >= qty_req,
            })

        return {
            'ok': True,
            'picking_id': picking.id,
            'name': picking.name,
            'origin': picking.origin or '',
            'state': picking.state,
            'partner_name': picking.partner_id.name if picking.partner_id else '',
            'screen': screen,
            'lines': lines,
        }

    # -------------------------------------------------------------------------
    # VALIDACIONES DE INCOHERENCIA Y PREVISUALIZACIÓN VISUAL
    # -------------------------------------------------------------------------
    @api.model
    def _validate_flow_coherence(self, prod, flow_type, src_loc, dest_loc, explicit_src_loc=False):
        if not prod.active:
            return False, f"Operación bloqueada: '{prod.default_code or prod.name}' está archivado."
        if prod.type != 'consu' or not prod.is_storable:
            return False, f"Operación bloqueada: '{prod.name}' no es un producto almacenable (es Servicio o Consumible)."

        src_name = (src_loc.complete_name or '').lower() if src_loc else ''
        in_rental = ('alquileres' in src_name) or (src_loc and src_loc.usage == 'customer')
        in_5asec = any(k in src_name for k in ('5asec', 'lavado'))
        in_repair = any(k in src_name for k in ('reparaciones', 'reparacion'))

        if flow_type == 'inventory':
            if not dest_loc:
                return False, "Selecciona o escanea un Rack destino antes de escanear prendas."
            return True, ''

        if not dest_loc:
            return False, "Selecciona o escanea la ubicación destino."

        if in_rental:
            return False, (
                f"Operación no permitida: {prod.default_code or prod.name} figura en '{src_loc.complete_name}' "
                f"(en poder de cliente). Debes registrar primero su Devolución de Cliente."
            )

        if src_loc and dest_loc and src_loc.id == dest_loc.id:
            return False, f"Movimiento redundante: {prod.default_code or prod.name} ya se encuentra en '{dest_loc.complete_name}'."

        if flow_type == 'internal_rack':
            if explicit_src_loc and src_loc and src_loc.id != explicit_src_loc.id:
                return False, (
                    f"Origen no coincide: indicaste '{explicit_src_loc.name}', pero {prod.default_code or prod.name} "
                    f"figura actualmente en '{src_loc.complete_name}'."
                )
            if explicit_src_loc and dest_loc and explicit_src_loc.id == dest_loc.id:
                return False, "El Rack de Origen y el Rack de Destino no pueden ser el mismo."

        elif flow_type == 'to_5asec':
            if in_5asec:
                return False, f"{prod.default_code or prod.name} ya se encuentra en 5asec ({src_loc.complete_name})."

        elif flow_type == 'from_5asec':
            if not in_5asec:
                return False, (
                    f"Operación no permitida: {prod.default_code or prod.name} NO está en 5asec "
                    f"(ubicación actual: '{src_loc.complete_name if src_loc else 'Sin stock'}')."
                )

        elif flow_type == 'to_repair':
            if in_repair:
                return False, f"{prod.default_code or prod.name} ya se encuentra en Reparaciones ({src_loc.complete_name})."

        return True, ''

    @api.model
    def operator_preview_garment(self, raw_code, flow_type, source_location_id=False, target_location_id=False):
        code = self._clean_scanned_code(raw_code)
        if not code:
            return {'ok': False, 'message': 'Código vacío.'}

        if flow_type in ('inventory', 'from_5asec', 'internal_rack'):
            scanned_loc = self.env['stock.location'].search([
                ('usage', '=', 'internal'),
                '|', ('barcode', '=ilike', code), ('complete_name', '=ilike', code),
            ], limit=1)
            if scanned_loc:
                return {
                    'ok': True,
                    'type': 'location',
                    'location_id': scanned_loc.id,
                    'location_name': scanned_loc.complete_name,
                    'message': f"Rack destino seleccionado: {scanned_loc.complete_name}",
                }

        prod = self._find_product_by_scan(code)
        if not prod:
            return {'ok': False, 'message': f"Prenda no encontrada para el código '{code}'."}

        curr_loc = self._get_product_current_location(prod)
        explicit_src_loc = self.env['stock.location'].browse(int(source_location_id)).exists() if source_location_id else False

        if flow_type == 'to_5asec':
            dest_loc = self._find_location_by_keywords(['5asec', 'lavado'])
        elif flow_type == 'to_repair':
            dest_loc = self._find_location_by_keywords(['reparaciones', 'reparacion'])
        else:
            dest_loc = self.env['stock.location'].browse(int(target_location_id)).exists() if target_location_id else False

        ok, err_msg = self._validate_flow_coherence(prod, flow_type, curr_loc, dest_loc, explicit_src_loc=explicit_src_loc)
        if not ok:
            return {'ok': False, 'message': err_msg}

        warning = ''
        if flow_type == 'inventory' and curr_loc and ('alquileres' in (curr_loc.complete_name or '').lower()):
            warning = 'Atención: figuraba en Alquileres (cliente). Al confirmar pasará a este Rack.'

        meta = self._get_product_display_meta(prod)
        return {
            'ok': True,
            'type': 'preview',
            'product_id': prod.id,
            'sku': prod.default_code or prod.barcode or '',
            'name': prod.name,
            'image_url': meta['image_url'],
            'size': meta['size'],
            'current_location_id': curr_loc.id if curr_loc else False,
            'current_location_name': curr_loc.complete_name if curr_loc else 'Sin ubicación / Stock 0',
            'target_location_id': dest_loc.id if dest_loc else False,
            'target_location_name': dest_loc.complete_name if dest_loc else '',
            'warning': warning,
            'message': f"Prenda lista: {prod.default_code or prod.name}",
        }

    # -------------------------------------------------------------------------
    # REGLA DE UNICIDAD: QTY = 1, SIN NÚMERO DE SERIE, EN UNA SOLA UBICACIÓN
    # -------------------------------------------------------------------------
    @api.model
    def _client_rental_locations(self):
        Location = self.env['stock.location'].sudo()
        Company = self.env['res.company'].sudo()
        if 'rental_loc_id' not in Company._fields:
            return Location.browse()
        roots = Location.browse()
        for company in Company.search([]):
            loc = company.rental_loc_id
            if not loc:
                continue
            parent = loc.location_id
            roots |= parent if parent and parent.usage == 'internal' else loc
        return Location.search([('id', 'child_of', roots.ids)]) if roots else Location.browse()

    @api.model
    def _client_stock_explained(self, products):
        if 'sale.order.line' not in self.env:
            return False
        SOL = self.env['sale.order.line'].sudo()
        if 'qty_returned' not in SOL._fields or 'is_rental' not in SOL._fields:
            return False
        lines = SOL.search([
            ('product_id', 'in', products.ids),
            ('is_rental', '=', True),
            ('state', '=', 'sale'),
            ('qty_delivered', '>', 0),
        ])
        return any(line.qty_delivered > line.qty_returned for line in lines)

    @api.model
    def _consolidation_location_without_scan(self, product, related_products, positive):
        _, reserved_locs = self.env['product.template']._get_bo_rental_locations()
        client_locs = self._client_rental_locations()
        on_client = positive.filtered(lambda q: q.location_id in client_locs)
        phantom = positive.browse()
        if on_client and not self._client_stock_explained(related_products):
            phantom = on_client
        usable = positive - phantom
        in_use = usable.filtered(lambda q: q.location_id in reserved_locs)
        if in_use:
            return in_use[0].location_id
        if usable:
            curr_loc = self._get_product_current_location(product)
            same = usable.filtered(lambda q: q.location_id == curr_loc)
            return (same or usable)[0].location_id
        return phantom[0].location_id

    @api.model
    def enforce_single_unit_no_serial(self, product, target_location=False):
        if not product or product.type != 'consu' or not product.is_storable:
            return {'adjusted_serials': 0, 'adjusted_others': 0, 'location': ''}

        Quant = self.env['stock.quant'].sudo()
        Product = self.env['product.product'].sudo()

        dom_parts = [('id', '=', product.id)]
        if product.default_code:
            dom_parts = ['|', ('default_code', '=', product.default_code)] + dom_parts
        if product.barcode:
            dom_parts = ['|', ('barcode', '=', product.barcode)] + dom_parts
        related_products = Product.search(dom_parts)

        positive = Quant.search([
            ('product_id', 'in', related_products.ids),
            ('location_id.usage', '=', 'internal'),
            ('quantity', '>', 0),
        ], order='write_date desc, id desc')

        if target_location:
            inside = positive.filtered(
                lambda q: (q.location_id.parent_path or '').startswith(target_location.parent_path or '/'))
            if inside:
                target_location = inside[0].location_id
        elif positive:
            target_location = self._consolidation_location_without_scan(product, related_products, positive)

        if not target_location:
            curr_loc = self._get_product_current_location(product)
            if curr_loc and curr_loc.usage == 'internal':
                target_location = curr_loc
            else:
                any_pos = Quant.search([
                    ('product_id', 'in', related_products.ids),
                    ('location_id.usage', '=', 'internal'),
                    ('quantity', '>', 0),
                ], order='write_date desc, id desc', limit=1)
                if any_pos:
                    target_location = any_pos.location_id
                else:
                    target_location = self._find_location_by_keywords(['bod shw rm', 'racks', 'garmets btl'])

        if not target_location:
            raise UserError(f"No se pudo determinar una ubicación interna válida para {product.display_name}.")

        adjusted_serials = 0
        adjusted_others = 0

        serial_quants = Quant.search([
            ('product_id', 'in', related_products.ids),
            ('location_id.usage', '=', 'internal'),
            ('lot_id', '!=', False),
            ('quantity', '!=', 0),
        ])
        for sq in serial_quants:
            sq.with_context(inventory_mode=True).write({'inventory_quantity': 0.0})
            sq.with_context(inventory_name=f"Limpieza serie duplicada ({product.default_code or product.name})").action_apply_inventory()
            adjusted_serials += 1

        if product.product_tmpl_id.tracking != 'none':
            product.product_tmpl_id.sudo().write({'tracking': 'none'})

        other_quants = Quant.search([
            ('product_id', 'in', related_products.ids),
            ('location_id.usage', '=', 'internal'),
            ('lot_id', '=', False),
            ('quantity', '!=', 0),
        ]).filtered(lambda q: q.product_id.id != product.id or q.location_id.id != target_location.id)

        for oq in other_quants:
            oq.with_context(inventory_mode=True).write({'inventory_quantity': 0.0})
            oq.with_context(inventory_name=f"Consolidación ubicación única ({product.default_code or product.name})").action_apply_inventory()
            adjusted_others += 1

        target_quant = Quant.search([
            ('product_id', '=', product.id),
            ('location_id', '=', target_location.id),
            ('lot_id', '=', False),
            ('package_id', '=', False),
            ('owner_id', '=', False),
        ], limit=1)

        if not target_quant:
            target_quant = Quant.with_context(inventory_mode=True).create({
                'product_id': product.id,
                'location_id': target_location.id,
                'inventory_quantity': 1.0,
            })
            target_quant.with_context(inventory_name=f"Inventario unitario ({product.default_code or product.name})").action_apply_inventory()
        elif target_quant.quantity != 1.0:
            target_quant.with_context(inventory_mode=True).write({'inventory_quantity': 1.0})
            target_quant.with_context(inventory_name=f"Ajuste unitario a 1 ({product.default_code or product.name})").action_apply_inventory()

        return {
            'adjusted_serials': adjusted_serials,
            'adjusted_others': adjusted_others,
            'location': target_location.complete_name,
        }

    @api.model
    def operator_inventory_confirm(self, location_id, product_ids):
        if not location_id:
            return {'ok': False, 'message': 'Debe seleccionar un Rack destino.'}
        if not product_ids:
            return {'ok': False, 'message': 'No hay prendas escaneadas para validar.'}

        target_loc = self.env['stock.location'].browse(int(location_id)).exists()
        if not target_loc:
            return {'ok': False, 'message': 'Ubicación destino no encontrada.'}

        products = self.env['product.product'].browse([int(pid) for pid in set(product_ids)]).exists()
        total_serials = 0
        total_others = 0
        count = 0
        for prod in products:
            if prod.type != 'consu' or not prod.is_storable:
                continue
            res = self.enforce_single_unit_no_serial(prod, target_location=target_loc)
            total_serials += res['adjusted_serials']
            total_others += res['adjusted_others']
            count += 1

        return {
            'ok': True,
            'message': (
                f"Inventario validado: {count} prenda(s) en {target_loc.name} "
                f"({total_serials} series a 0, {total_others} ubicaciones previas limpiadas)."
            ),
        }

    @api.model
    def action_sanitize_all_garments_stock(self):
        garments = self.env['product.product'].search([
            ('active', '=', True),
            ('rent_ok', '=', True),
            ('type', '=', 'consu'),
            ('is_storable', '=', True),
            ('default_code', '!=', 'OULABAGRENT'),
        ])
        Quant = self.env['stock.quant'].sudo()
        total_serials = 0
        total_others = 0
        fixed_products = 0

        for prod in garments:
            quants = Quant.search([
                ('product_id', '=', prod.id),
                ('location_id.usage', '=', 'internal'),
                ('quantity', '!=', 0),
            ])
            has_serial = any(q.lot_id for q in quants)
            multi_loc = len(quants) != 1 or (quants and quants[0].quantity != 1.0)
            if has_serial or multi_loc:
                res = self.enforce_single_unit_no_serial(prod)
                total_serials += res['adjusted_serials']
                total_others += res['adjusted_others']
                fixed_products += 1

        return {
            'fixed_products': fixed_products,
            'adjusted_serials': total_serials,
            'adjusted_others': total_others,
        }

    # -------------------------------------------------------------------------
    # DATOS INICIALES PARA LA CONSOLA MÓVIL
    # -------------------------------------------------------------------------
    @api.model
    def get_operator_dashboard_data(self):
        Picking = self.env['stock.picking']
        Location = self.env['stock.location']
        Quant = self.env['stock.quant'].sudo()

        pick_ids, _, _ = self._get_picking_types_for_mode('picking', 'all')
        del_ids, _, _ = self._get_picking_types_for_mode('delivery', 'all')
        ret_ids, _, _ = self._get_picking_types_for_mode('return', 'all')

        open_states = ('assigned', 'confirmed', 'waiting')
        pick_count = Picking.search_count([('picking_type_id', 'in', pick_ids), ('state', 'in', open_states)]) if pick_ids else 0
        del_count = Picking.search_count([('picking_type_id', 'in', del_ids), ('state', 'in', open_states)]) if del_ids else 0
        ret_count = Picking.search_count([('picking_type_id', 'in', ret_ids), ('state', 'in', open_states)]) if ret_ids else 0

        loc_5asec = self._find_location_by_keywords(['5asec', 'lavado'])
        loc_repair = self._find_location_by_keywords(['reparaciones', 'reparacion'])

        in_5asec_count = Quant.search_count([('location_id', 'child_of', loc_5asec.id), ('quantity', '>', 0)]) if loc_5asec else 0
        in_repair_count = Quant.search_count([('location_id', 'child_of', loc_repair.id), ('quantity', '>', 0)]) if loc_repair else 0

        racks = Location.search([
            ('usage', '=', 'internal'),
            '|', '|', '|',
            ('complete_name', 'ilike', 'rack'),
            ('complete_name', 'ilike', 'garmets btl'),
            ('complete_name', 'ilike', 'bod shw rm'),
            ('complete_name', 'ilike', '/qc'),
        ], order='complete_name asc')

        return {
            'counts': {
                'picking': pick_count,
                'delivery': del_count,
                'returns': ret_count,
                'in_5asec': in_5asec_count,
                'in_repair': in_repair_count,
            },
            'racks': [
                {'id': l.id, 'name': l.complete_name, 'barcode': l.barcode or ''}
                for l in racks
            ],
            'loc_5asec_name': loc_5asec.complete_name if loc_5asec else 'No encontrada (5asec)',
            'loc_repair_name': loc_repair.complete_name if loc_repair else 'No encontrada (Reparaciones)',
        }

    # -------------------------------------------------------------------------
    # MODOS POR PEDIDO: PICKING / ENTREGAS A CLIENTES / DEVOLUCIONES
    # -------------------------------------------------------------------------
    @api.model
    def get_pending_picking_orders(self, line_filter='all', op_mode='picking'):
        Picking = self.env['stock.picking']
        pt_ids, pt_tcn, pt_btl = self._get_picking_types_for_mode(op_mode, line_filter)
        if not pt_ids:
            return []

        pickings = Picking.search([
            ('picking_type_id', 'in', pt_ids),
            ('state', 'in', ('assigned', 'confirmed', 'waiting')),
        ], order='scheduled_date asc, id asc')

        result = []
        for pk in pickings:
            if op_mode == 'return':
                tag = 'QC' if (pt_btl and pk.picking_type_id.id == pt_btl.id) else 'RETIRO'
            else:
                tag = 'BTL' if (pt_btl and pk.picking_type_id.id == pt_btl.id) else 'TCN'

            lines = []
            for mv in pk.move_ids.filtered(lambda m: m.state != 'cancel'):
                qty_req = mv.product_uom_qty
                qty_done = sum(mv.move_line_ids.mapped('quantity'))
                curr_loc = self._get_product_current_location(mv.product_id)
                loc_label = curr_loc.complete_name if curr_loc else mv.location_id.complete_name
                loc_short = curr_loc.name if curr_loc else mv.location_id.name
                meta = self._get_product_display_meta(mv.product_id)
                lines.append({
                    'move_id': mv.id,
                    'product_id': mv.product_id.id,
                    'sku': mv.product_id.default_code or '',
                    'barcode': mv.product_id.barcode or '',
                    'name': mv.product_id.name,
                    'image_url': meta['image_url'],
                    'size': meta['size'],
                    'location': loc_label,
                    'location_short': loc_short,
                    'qty_req': qty_req,
                    'qty_done': qty_done,
                    'done': qty_done >= qty_req,
                })

            lines.sort(key=lambda l: ((l['location_short'] or 'zzz').lower(), (l['location'] or 'zzz').lower(), (l['sku'] or '').lower()))

            result.append({
                'id': pk.id,
                'name': pk.name,
                'origin': pk.origin or '',
                'partner': pk.partner_id.name if pk.partner_id else '',
                'line_type': tag,
                'scheduled_date': pk.scheduled_date.strftime('%d/%m %H:%M') if pk.scheduled_date else '',
                'done_count': sum(1 for l in lines if l['done']),
                'total_count': len(lines),
                'lines': lines,
            })
        return result

    @api.model
    def operator_toggle_move_check(self, move_id):
        """Marca o desmarca manualmente una prenda (checkbox en pantalla)."""
        move = self.env['stock.move'].sudo().browse(int(move_id))
        if not move.exists() or move.picking_id.state in ('done', 'cancel'):
            return {'ok': False, 'message': 'Movimiento no disponible o ya validado.'}

        target_qty = 0.0 if sum(move.move_line_ids.mapped('quantity')) >= move.product_uom_qty else move.product_uom_qty
        pk = move.picking_id
        if move.move_line_ids:
            ml = move.move_line_ids[0]
            (move.move_line_ids - ml).unlink()
            ml.write({'quantity': target_qty, 'lot_id': False})
        else:
            self.env['stock.move.line'].create({
                'picking_id': pk.id,
                'move_id': move.id,
                'product_id': move.product_id.id,
                'product_uom_id': move.product_uom.id,
                'location_id': move.location_id.id,
                'location_dest_id': move.location_dest_id.id,
                'quantity': target_qty,
                'lot_id': False,
            })
        if 'picked' in move._fields:
            move.write({'picked': target_qty > 0})
        return {
            'ok': True,
            'checked': target_qty > 0,
            'message': f"{'Marcada' if target_qty > 0 else 'Desmarcada'}: {move.product_id.display_name}",
        }

    @api.model
    def operator_picking_scan(self, picking_id, raw_code):
        pk = self.env['stock.picking'].browse(int(picking_id)).exists()
        if not pk or pk.state in ('done', 'cancel'):
            return {'ok': False, 'message': 'Este traslado ya fue validado o cancelado.'}

        prod = self._find_product_by_scan(raw_code)
        if not prod:
            return {'ok': False, 'message': f"Código '{raw_code}' no corresponde a ninguna prenda."}

        move = pk.move_ids.filtered(lambda m: m.state != 'cancel' and m.product_id.id == prod.id)[:1]
        if not move:
            return {'ok': False, 'message': f"La prenda {prod.default_code or prod.name} NO pertenece a este pedido ({pk.origin or pk.name})."}

        qty_done = sum(move.move_line_ids.mapped('quantity'))
        if qty_done >= move.product_uom_qty:
            return {'ok': False, 'message': f"{prod.default_code or prod.name} ya fue escaneada en este pedido."}

        origin = move.location_id if move.location_id.usage == 'internal' else False
        self.enforce_single_unit_no_serial(prod, target_location=origin)

        if move.move_line_ids:
            ml = move.move_line_ids[0]
            ml.write({'quantity': move.product_uom_qty, 'lot_id': False})
        else:
            self.env['stock.move.line'].create({
                'picking_id': pk.id,
                'move_id': move.id,
                'product_id': prod.id,
                'product_uom_id': move.product_uom.id,
                'location_id': move.location_id.id,
                'location_dest_id': move.location_dest_id.id,
                'quantity': move.product_uom_qty,
                'lot_id': False,
            })

        return {'ok': True, 'message': f"Escaneada: {prod.default_code or prod.name}"}

    @api.model
    def operator_picking_validate(self, picking_id):
        pk = self.env['stock.picking'].browse(int(picking_id)).exists()
        if not pk:
            return {'ok': False, 'message': 'Traslado no encontrado.'}
        if pk.state == 'done':
            return {'ok': True, 'message': f"{pk.name} ya estaba validado."}

        incomplete = []
        for mv in pk.move_ids.filtered(lambda m: m.state != 'cancel'):
            if sum(mv.move_line_ids.mapped('quantity')) < mv.product_uom_qty:
                incomplete.append(mv.product_id.default_code or mv.product_id.name)
        if incomplete:
            return {'ok': False, 'message': f"Faltan prendas por escanear: {', '.join(incomplete[:3])}"}

        res = pk.with_context(skip_backorder=True).button_validate()
        if isinstance(res, dict) and res.get('res_model') == 'stock.immediate.transfer':
            wiz = self.env[res['res_model']].browse(res['res_id'])
            wiz.process()
        return {'ok': True, 'message': f"Operación {pk.origin or pk.name} validada correctamente."}

    @api.model
    def operator_picking_validate_signed(self, picking_id, signature_b64=False):
        pk = self.env['stock.picking'].sudo().browse(int(picking_id)).exists()
        if not pk:
            return {'ok': False, 'message': 'Traslado no encontrado.'}
        if signature_b64 and 'signature' in pk._fields:
            pk.write({'signature': signature_b64})
        return self.operator_picking_validate(pk.id)

    @api.model
    def _get_receipt_report_xmlid(self, picking):
        if picking.picking_type_code == 'incoming':
            return 'stock.action_report_picking'
        return 'stock.action_report_delivery'

    @api.model
    def operator_print_receipt(self, picking_id):
        pk = self.env['stock.picking'].sudo().browse(int(picking_id)).exists()
        if not pk:
            return {'ok': False, 'message': 'Transferencia no encontrada.'}
        report = self.env.ref(self._get_receipt_report_xmlid(pk), raise_if_not_found=False)
        if not report:
            return {'ok': False, 'message': 'No se encontró el reporte configurado.'}
        return {'ok': True, 'action': report.report_action(pk)}

    @api.model
    def operator_send_receipt_email(self, picking_id):
        pk = self.env['stock.picking'].sudo().browse(int(picking_id)).exists()
        if not pk:
            return {'ok': False, 'message': 'Transferencia no encontrada.'}
        partner = pk.partner_id
        email_to = (partner.email or '').strip() if partner else ''
        if not email_to:
            return {'ok': False, 'message': 'El contacto no tiene correo registrado.'}

        pdf_bytes, _ = self.env['ir.actions.report'].sudo()._render_qweb_pdf(
            self._get_receipt_report_xmlid(pk), [pk.id]
        )
        attachment = self.env['ir.attachment'].sudo().create({
            'name': f"Comprobante_{pk.name.replace('/', '_')}.pdf",
            'type': 'binary',
            'datas': base64.b64encode(pdf_bytes),
            'res_model': 'stock.picking',
            'res_id': pk.id,
            'mimetype': 'application/pdf',
        })
        es_recepcion = pk.picking_type_code == 'incoming'
        mail = self.env['mail.mail'].sudo().create({
            'subject': f"OulaLab · Comprobante de {'Devolución / Recepción' if es_recepcion else 'Entrega'} ({pk.name})",
            'body_html': (
                f"<p>Hola <b>{partner.name}</b>,</p>"
                f"<p>Adjuntamos el comprobante de tu operación <b>{pk.name}</b>.</p>"
                f"<p>Saludos,<br/><b>Equipo OulaLab</b></p>"
            ),
            'email_to': email_to,
            'email_from': pk.company_id.email or self.env.company.email or False,
            'attachment_ids': [(4, attachment.id)],
        })
        mail.send()
        pk.message_post(
            body=f"Comprobante enviado por correo a <b>{email_to}</b> desde Operaciones QR.",
            attachment_ids=[attachment.id],
        )
        return {'ok': True, 'message': f"Comprobante enviado a {email_to}."}

    # -------------------------------------------------------------------------
    # EJECUCIÓN CONFIRMADA DE MOVIMIENTO: 5ASEC / REPARACIÓN / RACK A RACK
    # -------------------------------------------------------------------------
    @api.model
    def operator_move_garment_confirmed(self, product_id, flow_type, source_location_id=False, target_location_id=False, note=''):
        prod = self.env['product.product'].browse(int(product_id)).exists()
        if not prod:
            return {'ok': False, 'message': 'Prenda no encontrada.'}

        src_loc = self._get_product_current_location(prod)
        explicit_src_loc = self.env['stock.location'].browse(int(source_location_id)).exists() if source_location_id else False

        if flow_type == 'to_5asec':
            dest_loc = self._find_location_by_keywords(['5asec', 'lavado'])
            pt_keywords = ['entrega a servicio lavado 5asec', 'traslados internos']
            label = 'Enviada a 5asec'
        elif flow_type == 'from_5asec':
            dest_loc = self.env['stock.location'].browse(int(target_location_id)).exists() if target_location_id else False
            pt_keywords = ['recibo servicio lavado 5asec', 'traslados internos']
            label = f"Retornada de 5asec a {dest_loc.name}" if dest_loc else 'Retorno 5asec'
        elif flow_type == 'to_repair':
            dest_loc = self._find_location_by_keywords(['reparaciones', 'reparacion'])
            pt_keywords = ['reparaci', 'traslados internos']
            label = 'Enviada a Reparación'
        elif flow_type == 'internal_rack':
            dest_loc = self.env['stock.location'].browse(int(target_location_id)).exists() if target_location_id else False
            pt_keywords = ['traslados internos stock la dehesa', 'traslados internos']
            label = f"Movida de {src_loc.name if src_loc else 'Origen'} → {dest_loc.name if dest_loc else 'Destino'}"
        else:
            return {'ok': False, 'message': f"Flujo no reconocido: {flow_type}"}

        ok, err_msg = self._validate_flow_coherence(prod, flow_type, src_loc, dest_loc, explicit_src_loc=explicit_src_loc)
        if not ok:
            return {'ok': False, 'message': err_msg}

        self.enforce_single_unit_no_serial(prod, target_location=src_loc if src_loc and src_loc.usage == 'internal' else False)
        if not src_loc or src_loc.usage != 'internal':
            src_loc = self._find_location_by_keywords(['bod shw rm', 'racks'])
        pt = self._find_picking_type_by_keywords(
            pt_keywords, code='internal', warehouse=src_loc.warehouse_id or dest_loc.warehouse_id)
        if not pt:
            pt = self.env['stock.picking.type'].search([('code', '=', 'internal')], limit=1)

        picking = self.env['stock.picking'].create({
            'picking_type_id': pt.id,
            'location_id': src_loc.id,
            'location_dest_id': dest_loc.id,
            'origin': f"BARCODE-{flow_type.upper()}",
            'note': note or False,
        })
        move = self.env['stock.move'].create({
            'picking_id': picking.id,
            'product_id': prod.id,
            'product_uom_qty': 1.0,
            'product_uom': prod.uom_id.id,
            'location_id': src_loc.id,
            'location_dest_id': dest_loc.id,
        })
        picking.action_confirm()
        if move.move_line_ids:
            (move.move_line_ids - move.move_line_ids[0]).unlink()
            move.move_line_ids.write({'quantity': 1.0, 'lot_id': False})
        else:
            self.env['stock.move.line'].create({
                'picking_id': picking.id,
                'move_id': move.id,
                'product_id': prod.id,
                'product_uom_id': prod.uom_id.id,
                'location_id': src_loc.id,
                'location_dest_id': dest_loc.id,
                'quantity': 1.0,
                'lot_id': False,
            })
        picking.with_context(skip_backorder=True).button_validate()
        if picking.state != 'done':
            raise UserError(
                f"Odoo no completó el traslado de {prod.default_code or prod.name}; la prenda no se movió. "
                "Regístralo desde Inventario."
            )

        if note:
            prod.product_tmpl_id.message_post(body=f"<b>{label}:</b> {note} ({picking.name})")

        return {
            'ok': True,
            'message': f"{label}: {prod.default_code or prod.name} ({picking.name})",
        }
