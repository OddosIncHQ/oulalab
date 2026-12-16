from markupsafe import Markup
from odoo import api, fields, models


class SaleOrderRentalOps(models.Model):
    _inherit = 'sale.order'

    x_rental_business_line = fields.Selection(
        [
            ('tcn', 'The Collection (TCN)'),
            ('btl', 'Book The Look (BTL)'),
            ('other', 'Otra Línea'),
        ],
        string='Línea de Negocio',
        compute='_compute_x_rental_ops',
        store=True,
        index=True,
    )
    x_rental_op_status = fields.Selection(
        [
            ('draft', 'Cotización'),
            ('picking', 'En Recolección'),
            ('packing', 'En Empaque'),
            ('ready_dispatch', 'Listo para Despacho'),
            ('active_rent', 'Arriendo Activo'),
            ('pickup_process', 'Proceso de Retiro'),
            ('qc', 'En Calidad (QC)'),
            ('laundry', 'En Lavandería / Sanitización'),
            ('repair', 'En Reparación'),
            ('returned', 'Devuelto / Disponible'),
            ('cancel', 'Cancelado'),
        ],
        string='Estado Operativo Alquiler',
        compute='_compute_x_rental_ops',
        store=True,
        index=True,
    )
    x_rental_today_task = fields.Char(
        string='Actividad Próxima',
        compute='_compute_x_rental_ops',
        store=True,
    )

    @api.depends(
        'name',
        'state',
        'rental_status',
        'rental_start_date',
        'rental_return_date',
        'x_bo_channel',
        'bo_channel',
        'picking_ids',
        'picking_ids.state',
        'picking_ids.location_id',
        'picking_ids.location_dest_id',
        'picking_ids.scheduled_date',
    )
    def _compute_x_rental_ops(self):
        today = fields.Date.context_today(self)
        for order in self:
            # 1. Clasificación estricta de línea de negocio (sin asumir TCN por descarte)
            ciclo = (getattr(order, 'x_studio_ciclo', '') or '').strip().upper()
            channel = (order.x_bo_channel or order.bo_channel or '').strip().lower()
            name_up = (order.name or '').strip().upper()
            has_sub = bool(getattr(order, 'x_studio_suscripcion_id', False))

            if (name_up.startswith('BTL-') or ciclo in ('BTL', 'BLT') or 'btl' in channel
                    or 'book_the_look' in channel or 'book the look' in channel):
                order.x_rental_business_line = 'btl'
            elif (
                has_sub
                or 'subscription' in channel
                or ciclo in ('ORDEN INICIAL', 'SWAP')
                or name_up.startswith('RO-')
            ):
                order.x_rental_business_line = 'tcn'
            else:
                order.x_rental_business_line = 'other'

            # 2. Estados terminales / borrador
            if order.state == 'cancel' or order.rental_status == 'cancel':
                order.x_rental_op_status = 'cancel'
                order.x_rental_today_task = 'Cancelado'
                continue

            if order.state in ('draft', 'sent'):
                order.x_rental_op_status = 'draft'
                order.x_rental_today_task = 'Por confirmar'
                continue

            active_pickings = order.picking_ids.filtered(lambda p: p.state != 'cancel')
            open_pickings = active_pickings.filtered(lambda p: p.state not in ('done', 'cancel'))

            def _has_loc(pks, keywords, dest=True):
                for pk in pks:
                    loc = pk.location_dest_id if dest else pk.location_id
                    cname = (loc.complete_name or '').lower()
                    if any(k in cname for k in keywords):
                        return pk
                return False

            # 3. Órdenes ya DEVUELTAS por la clienta: nunca pueden figurar como Arriendo Activo
            if order.rental_status == 'returned':
                if _has_loc(open_pickings, ('reparaciones',), dest=False) or _has_loc(open_pickings, ('reparaciones',), dest=True):
                    order.x_rental_op_status = 'repair'
                    order.x_rental_today_task = 'Seguimiento Reparación'
                elif _has_loc(open_pickings, ('5asec', 'sanitize', 'lavado'), dest=False) or _has_loc(open_pickings, ('5asec', 'sanitize', 'lavado'), dest=True):
                    order.x_rental_op_status = 'laundry'
                    order.x_rental_today_task = 'Seguimiento Lavandería / Sanitización'
                elif _has_loc(open_pickings, ('/qc', 'bod shw rm', 'racks', 'garmets btl'), dest=True):
                    order.x_rental_op_status = 'qc'
                    order.x_rental_today_task = 'Control de Calidad -> Disponible'
                else:
                    order.x_rental_op_status = 'returned'
                    order.x_rental_today_task = 'Completado en Showroom'
                continue

            # 4. Órdenes RESERVADAS (aún no entregadas a la clienta)
            if order.rental_status == 'pickup':
                if _has_loc(open_pickings, ('packing zone',), dest=True):
                    order.x_rental_op_status = 'packing'
                    order.x_rental_today_task = 'Empacar Oulabag'
                elif _has_loc(open_pickings, ('alquileres',), dest=True):
                    order.x_rental_op_status = 'ready_dispatch'
                    order.x_rental_today_task = 'Despachar pedido'
                else:
                    order.x_rental_op_status = 'picking'
                    order.x_rental_today_task = 'Recolectar en Showroom'
                continue

            # 5. Órdenes RECOLECTADAS (en poder de la clienta o en proceso de salida/retorno)
            status = 'active_rent'
            next_task = 'En poder del cliente'

            has_done_outbound = bool(
                active_pickings.filtered(
                    lambda p: p.state == 'done'
                    and 'alquileres' in (p.location_dest_id.complete_name or '').lower()
                )
            )

            if _has_loc(open_pickings, ('reparaciones',), dest=False) or _has_loc(open_pickings, ('reparaciones',), dest=True):
                status = 'repair'
                next_task = 'Seguimiento Reparación'
            elif _has_loc(open_pickings, ('5asec', 'sanitize', 'lavado'), dest=False) or _has_loc(open_pickings, ('5asec', 'sanitize', 'lavado'), dest=True):
                status = 'laundry'
                next_task = 'Seguimiento Lavandería / Sanitización'
            elif not has_done_outbound and _has_loc(open_pickings, ('prep. orders',), dest=True):
                status = 'picking'
                next_task = 'Recolectar en Showroom'
            elif not has_done_outbound and _has_loc(open_pickings, ('packing zone',), dest=True):
                status = 'packing'
                next_task = 'Empacar Oulabag'
            elif not has_done_outbound and _has_loc(open_pickings, ('alquileres',), dest=True):
                status = 'ready_dispatch'
                next_task = 'Despachar pedido'
            else:
                pickup_pk = _has_loc(open_pickings, ('pickup returns',), dest=True)
                qc_pk = _has_loc(open_pickings, ('/qc',), dest=True)
                restock_pk = _has_loc(open_pickings, ('bod shw rm', 'racks', 'garmets btl'), dest=True)

                if pickup_pk:
                    ret_date = (
                        pickup_pk.scheduled_date.date()
                        if pickup_pk.scheduled_date
                        else (order.rental_return_date.date() if order.rental_return_date else False)
                    )
                    if ret_date and ret_date <= today:
                        status = 'pickup_process'
                        next_task = 'Retirar hoy / Atrasado' if ret_date < today else 'Retirar hoy'
                    elif order.x_bo_return_order_id:
                        status = 'pickup_process'
                        next_task = 'Retiro solicitado en BO'
                    else:
                        status = 'active_rent'
                        next_task = f"Retiro prog. {ret_date.strftime('%d/%m')}" if ret_date else 'Arriendo activo'
                elif qc_pk:
                    status = 'pickup_process'
                    next_task = 'Ingresar a Calidad (QC)'
                elif restock_pk:
                    status = 'qc'
                    next_task = 'Control de Calidad -> Disponible'

            order.x_rental_op_status = status
            order.x_rental_today_task = next_task

    # -------------------------------------------------------------------------
    # BLOQUEO DE FACTURACIÓN Y BORRADORES EN ÓRDENES CUBIERTAS POR SUSCRIPCIÓN
    # -------------------------------------------------------------------------
    def _is_subscription_covered_rental(self):
        """
        True solo para órdenes de alquiler cubiertas por suscripción (OULAPLAN-*).
        Excluye los contratos OULAPLAN-* (is_subscription=True), BTL y cualquier línea nueva ('other').
        """
        self.ensure_one()
        if not self.is_rental_order or self.is_subscription:
            return False
        has_sub = bool(getattr(self, 'x_studio_suscripcion_id', False))
        ciclo = (getattr(self, 'x_studio_ciclo', '') or '').strip().upper()
        is_tcn_cycle = self.x_rental_business_line == 'tcn' and ciclo in ('ORDEN INICIAL', 'SWAP')
        return has_sub or is_tcn_cycle

    @api.depends('order_line.invoice_status', 'x_rental_business_line')
    def _compute_invoice_status(self):
        super()._compute_invoice_status()
        for order in self:
            if order._is_subscription_covered_rental():
                extra_to_invoice = order.order_line.filtered(
                    lambda l: not l.display_type
                    and not l.is_rental
                    and l.price_unit > 0
                    and l.invoice_status == 'to invoice'
                )
                if not extra_to_invoice and order.invoice_status == 'to invoice':
                    order.invoice_status = 'no'

    def _get_invoiceable_lines(self, final=False):
        """Excluye líneas de arriendo cubiertas por suscripción para que nunca sean facturables."""
        lines = super()._get_invoiceable_lines(final=final)
        return lines.filtered(
            lambda l: not (l.order_id._is_subscription_covered_rental() and l.is_rental)
        )

    def _create_invoices(self, grouped=False, final=False, date=None):
        """
        Impide la creación de borradores de factura en órdenes cubiertas por suscripción,
        salvo que tengan un cargo extra real (ej. compra de prenda o multa con precio > 0).
        """
        allowed_orders = self.filtered(
            lambda o: not o._is_subscription_covered_rental()
            or bool(o.order_line.filtered(
                lambda l: not l.display_type and not l.is_rental and l.price_unit > 0
            ))
        )
        if not allowed_orders:
            return self.env['account.move']
        return super(SaleOrderRentalOps, allowed_orders)._create_invoices(
            grouped=grouped, final=final, date=date
        )

    def _sync_rental_delivered_quantities(self):
        """Sincroniza qty_delivered ('Entregado') cuando el despacho a Alquileres está validado o ya tiene Devuelto > 0."""
        for order in self.filtered(lambda o: o.is_rental_order and o.state == 'sale'):
            done_outbound = order.picking_ids.filtered(
                lambda p: p.state == 'done'
                and 'alquileres' in (p.location_dest_id.complete_name or '').lower()
            )
            delivered_prod_ids = set(done_outbound.mapped('move_ids.product_id').ids)

            for line in order.order_line.filtered(lambda l: l.is_rental and l.product_id):
                if line.qty_delivered < line.product_uom_qty and (
                    line.qty_returned > 0 or line.product_id.id in delivered_prod_ids
                ):
                    line.with_context(skip_bo_outbound=True).write({
                        'qty_delivered': max(line.qty_returned, line.product_uom_qty),
                    })

    @api.model
    def cron_cleanup_stale_rental_operations(self):
        """
        1. Cancela traslados abiertos en órdenes ya canceladas o devueltas cuyas prendas
           ya están físicamente de vuelta en Bod Shw Rm o asignadas a una orden posterior.
        2. Sincroniza qty_delivered ('Entregado') en todas las órdenes de alquiler activas/devueltas.
        3. Recalcula el estado operativo (x_rental_op_status) y el estado de facturación en todas las órdenes.
        """
        ProductTmpl = self.env['product.template']
        avail_locs, _ = ProductTmpl._get_bo_rental_locations()
        Quant = self.env['stock.quant']
        SaleOrderLine = self.env['sale.order.line']

        # A. Cancelar traslados abiertos en órdenes canceladas
        cancelled_orders = self.search([
            ('is_rental_order', '=', True),
            ('state', '=', 'cancel'),
        ])
        for order in cancelled_orders:
            stale_pks = order.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel'))
            if stale_pks:
                stale_pks.action_cancel()

        # B. Cancelar traslados residuales en órdenes marcadas como Devuelto
        returned_orders = self.search([
            ('is_rental_order', '=', True),
            ('state', '=', 'sale'),
            ('rental_status', '=', 'returned'),
        ])
        for order in returned_orders:
            open_pks = order.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel'))
            if not open_pks:
                continue

            all_back_or_reused = True
            for line in order.order_line.filtered(lambda l: l.product_id and l.product_id.type == 'consu'):
                prod = line.product_id
                in_showroom = bool(Quant.search_count([
                    ('product_id', '=', prod.id),
                    ('location_id', 'in', avail_locs.ids),
                    ('quantity', '>', 0),
                ]))
                in_newer_order = bool(SaleOrderLine.search_count([
                    ('product_id', '=', prod.id),
                    ('order_id.is_rental_order', '=', True),
                    ('order_id.state', '=', 'sale'),
                    ('order_id.id', '>', order.id),
                ]))
                if not in_showroom and not in_newer_order:
                    all_back_or_reused = False
                    break

            if all_back_or_reused:
                open_pks.action_cancel()
                order.message_post(
                    body=Markup(
                        "<b>Limpieza automática:</b> Traslados residuales cancelados porque la orden ya figura "
                        "<b>Devuelta</b> y sus prendas están en Showroom (Bod Shw Rm) o en un arriendo posterior."
                    )
                )

        # C. Sincronizar campo Entregado (qty_delivered) en órdenes de alquiler
        rental_orders = self.search([
            ('is_rental_order', '=', True),
            ('state', '=', 'sale'),
        ])
        rental_orders._sync_rental_delivered_quantities()

        # D. Recalcular estado operativo y estado de facturación en todas las órdenes de alquiler
        all_rentals = self.search([('is_rental_order', '=', True)])
        all_rentals._compute_x_rental_ops()
        all_rentals.order_line._compute_qty_to_invoice()
        all_rentals.order_line._compute_invoice_status()
        all_rentals._compute_invoice_status()


class SaleOrderLineRentalOps(models.Model):
    _inherit = 'sale.order.line'

    def _is_covered_subscription_rental_line(self):
        self.ensure_one()
        return bool(
            self.order_id
            and self.order_id._is_subscription_covered_rental()
            and self.is_rental
        )

    @api.depends('order_id.x_rental_business_line')
    def _compute_qty_to_invoice(self):
        super()._compute_qty_to_invoice()
        for line in self:
            if line._is_covered_subscription_rental_line():
                line.qty_to_invoice = 0.0

    @api.depends('order_id.x_rental_business_line')
    def _compute_invoice_status(self):
        super()._compute_invoice_status()
        for line in self:
            if line._is_covered_subscription_rental_line() and line.invoice_status == 'to invoice':
                line.invoice_status = 'no'


class StockPickingRentalOps(models.Model):
    _inherit = 'stock.picking'

    def button_validate(self):
        res = super().button_validate()
        # Al validar un despacho hacia Alquileres, sincronizar inmediatamente 'Entregado' en la RO-*
        rental_orders = self.filtered(
            lambda p: p.state == 'done'
            and p.sale_id
            and p.sale_id.is_rental_order
            and 'alquileres' in (p.location_dest_id.complete_name or '').lower()
        ).mapped('sale_id')
        if rental_orders:
            rental_orders._sync_rental_delivered_quantities()
        return res
