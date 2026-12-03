from odoo import api, fields, models
from odoo.exceptions import UserError


class OulalabBarcodeOperator(models.AbstractModel):
    _name = 'oulalab.barcode.operator'
    _description = 'Motor Móvil de Código de Barras y Unicidad de Inventario OulaLab'

    # -------------------------------------------------------------------------
    # HELPERS DE BÚSQUEDA (PRENDA / UBICACIÓN / TIPO DE OPERACIÓN)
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
        Product = self.env['product.product']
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
    def _find_picking_type_by_keywords(self, keywords):
        PT = self.env['stock.picking.type']
        for kw in keywords:
            pt = PT.search([('name', 'ilike', kw)], limit=1)
            if pt:
                return pt
        return PT.browse()

    @api.model
    def _get_picking_types_for_mode(self, op_mode='picking', line_filter='all'):
        """Retorna los stock.picking.type según el modo: picking, delivery o return."""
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

    # -------------------------------------------------------------------------
    # REGLA DE UNICIDAD: QTY = 1, SIN NÚMERO DE SERIE, EN UNA SOLA UBICACIÓN
    # -------------------------------------------------------------------------
    @api.model
    def enforce_single_unit_no_serial(self, product, target_location=False):
        if not product or product.type != 'consu':
            return {'adjusted_serials': 0, 'adjusted_others': 0, 'location': ''}

        Quant = self.env['stock.quant'].sudo()
        Product = self.env['product.product'].sudo()

        dom_parts = [('id', '=', product.id)]
        if product.default_code:
            dom_parts = ['|', ('default_code', '=', product.default_code)] + dom_parts
        if product.barcode:
            dom_parts = ['|', ('barcode', '=', product.barcode)] + dom_parts
        related_products = Product.search(dom_parts)

        if not target_location:
            no_lot_pos = Quant.search([
                ('product_id', '=', product.id),
                ('location_id.usage', '=', 'internal'),
                ('lot_id', '=', False),
                ('quantity', '>', 0),
            ], order='in_date desc, id desc', limit=1)
            if no_lot_pos:
                target_location = no_lot_pos.location_id
            else:
                any_pos = Quant.search([
                    ('product_id', 'in', related_products.ids),
                    ('location_id.usage', '=', 'internal'),
                    ('quantity', '>', 0),
                ], order='in_date desc, id desc', limit=1)
                if any_pos:
                    target_location = any_pos.location_id
                else:
                    target_location = self._find_location_by_keywords(['bod shw rm', 'racks', 'garmets btl'])

        if not target_location:
            raise UserError(f"No se pudo determinar una ubicación interna válida para {product.display_name}.")

        adjusted_serials = 0
        adjusted_others = 0

        # 1. Ajustar a 0 todos los quants con número de serie (quantity > 0 o < 0)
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

        # 2. Ajustar a 0 quants sin serie en ubicaciones distintas a target_location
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

        # 3. Garantizar quantity = 1 sin número de serie en target_location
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
    def action_sanitize_all_garments_stock(self):
        garments = self.env['product.product'].search([
            ('active', '=', True),
            ('rent_ok', '=', True),
            ('type', '=', 'consu'),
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
    # 1. MODO INVENTARIO RÁPIDO
    # -------------------------------------------------------------------------
    @api.model
    def operator_inventory_scan(self, raw_code, location_id=False):
        code = self._clean_scanned_code(raw_code)
        if not code:
            return {'ok': False, 'message': 'Código vacío.'}

        loc = self.env['stock.location'].search([
            ('usage', '=', 'internal'),
            '|', ('barcode', '=ilike', code), ('complete_name', '=ilike', code),
        ], limit=1)
        if loc:
            return {
                'ok': True,
                'type': 'location',
                'location_id': loc.id,
                'location_name': loc.complete_name,
                'message': f"Ubicación activa: {loc.complete_name}",
            }

        if not location_id:
            return {'ok': False, 'message': 'Primero selecciona o escanea el Rack / Ubicación.'}

        target_loc = self.env['stock.location'].browse(int(location_id)).exists()
        if not target_loc:
            return {'ok': False, 'message': 'Ubicación no encontrada.'}

        prod = self._find_product_by_scan(code)
        if not prod:
            return {'ok': False, 'message': f"Prenda no encontrada para el código '{code}'."}

        res = self.enforce_single_unit_no_serial(prod, target_location=target_loc)
        extra = []
        if res['adjusted_serials']:
            extra.append(f"{res['adjusted_serials']} serie(s) ajustadas a 0")
        if res['adjusted_others']:
            extra.append(f"{res['adjusted_others']} ubicación(es) previa(s) limpiada(s)")
        detail = f" ({', '.join(extra)})" if extra else ""

        return {
            'ok': True,
            'type': 'product',
            'product_id': prod.id,
            'sku': prod.default_code or prod.barcode or '',
            'name': prod.name,
            'location_name': target_loc.complete_name,
            'message': f"OK: {prod.default_code or prod.name} = 1 en {target_loc.name}{detail}",
        }

    # -------------------------------------------------------------------------
    # 2. MODOS POR PEDIDO: PICKING / ENTREGAS A CLIENTES / DEVOLUCIONES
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
                curr_loc = getattr(mv.product_id.product_tmpl_id, 'x_studio_ubicacion_actual_1', False)
                loc_label = curr_loc.complete_name if curr_loc else mv.location_id.complete_name
                lines.append({
                    'move_id': mv.id,
                    'product_id': mv.product_id.id,
                    'sku': mv.product_id.default_code or '',
                    'barcode': mv.product_id.barcode or '',
                    'name': mv.product_id.name,
                    'location': loc_label,
                    'qty_req': qty_req,
                    'qty_done': qty_done,
                    'done': qty_done >= qty_req,
                })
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

        self.enforce_single_unit_no_serial(prod)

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

    # -------------------------------------------------------------------------
    # 3. MOVIMIENTOS DIRECTOS: 5ASEC / REPARACIÓN / TRANSFERENCIA RACK A RACK
    # -------------------------------------------------------------------------
    @api.model
    def operator_move_garment(self, raw_code, flow_type, target_location_id=False, note=''):
        """
        flow_type:
          - 'to_5asec': mueve la prenda a 5asec
          - 'from_5asec': retorna la prenda desde 5asec al Rack destino
          - 'to_repair': mueve la prenda a Reparaciones
          - 'internal_rack': transfiere la prenda desde su ubicación actual al Rack destino (Rack X -> Rack Y)
        """
        code = self._clean_scanned_code(raw_code)
        if not code:
            return {'ok': False, 'message': 'Código vacío.'}

        # Permitir escanear etiqueta de Rack para cambiar el destino en 'from_5asec' o 'internal_rack'
        if flow_type in ('from_5asec', 'internal_rack'):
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
            return {'ok': False, 'message': f"Prenda no encontrada para '{code}'."}

        self.enforce_single_unit_no_serial(prod)
        curr_quant = self.env['stock.quant'].sudo().search([
            ('product_id', '=', prod.id),
            ('location_id.usage', '=', 'internal'),
            ('lot_id', '=', False),
            ('quantity', '>', 0),
        ], limit=1)
        src_loc = curr_quant.location_id if curr_quant else self._find_location_by_keywords(['bod shw rm', 'racks'])

        if flow_type == 'to_5asec':
            dest_loc = self._find_location_by_keywords(['5asec', 'lavado'])
            pt = self._find_picking_type_by_keywords(['entrega a servicio lavado 5asec', 'traslados internos'])
            label = 'Enviada a 5asec'
        elif flow_type == 'from_5asec':
            if not target_location_id:
                return {'ok': False, 'message': 'Selecciona o escanea el Rack destino antes de escanear la prenda.'}
            dest_loc = self.env['stock.location'].browse(int(target_location_id)).exists()
            pt = self._find_picking_type_by_keywords(['recibo servicio lavado 5asec', 'traslados internos'])
            label = f"Retornada de 5asec a {dest_loc.name}"
        elif flow_type == 'to_repair':
            dest_loc = self._find_location_by_keywords(['reparaciones', 'reparacion'])
            pt = self._find_picking_type_by_keywords(['reparaci', 'traslados internos'])
            label = 'Enviada a Reparación'
        elif flow_type == 'internal_rack':
            if not target_location_id:
                return {'ok': False, 'message': 'Selecciona o escanea el Rack destino antes de escanear la prenda.'}
            dest_loc = self.env['stock.location'].browse(int(target_location_id)).exists()
            pt = self._find_picking_type_by_keywords(['traslados internos stock la dehesa', 'traslados internos'])
            label = f"Movida de {src_loc.name} → {dest_loc.name}"
        else:
            return {'ok': False, 'message': f"Flujo no reconocido: {flow_type}"}

        if not dest_loc:
            return {'ok': False, 'message': f"No se encontró la ubicación destino para '{flow_type}'."}
        if not pt:
            pt = self.env['stock.picking.type'].search([('code', '=', 'internal')], limit=1)

        if src_loc.id == dest_loc.id:
            return {
                'ok': True,
                'type': 'product',
                'sku': prod.default_code or '',
                'name': prod.name,
                'message': f"{prod.default_code or prod.name} ya se encontraba en {dest_loc.name}.",
            }

        picking = self.env['stock.picking'].create({
            'picking_type_id': pt.id,
            'location_id': src_loc.id,
            'location_dest_id': dest_loc.id,
            'origin': f"BARCODE-{flow_type.upper()}",
            'note': note or False,
        })
        move = self.env['stock.move'].create({
            'name': prod.display_name,
            'picking_id': picking.id,
            'product_id': prod.id,
            'product_uom_qty': 1.0,
            'product_uom': prod.uom_id.id,
            'location_id': src_loc.id,
            'location_dest_id': dest_loc.id,
        })
        picking.action_confirm()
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

        if note:
            prod.product_tmpl_id.message_post(body=f"<b>{label}:</b> {note} ({picking.name})")

        return {
            'ok': True,
            'type': 'product',
            'sku': prod.default_code or prod.barcode or '',
            'name': prod.name,
            'picking_name': picking.name,
            'message': f"{label}: {prod.default_code or prod.name} ({picking.name})",
        }
