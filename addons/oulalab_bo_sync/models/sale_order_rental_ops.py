from odoo import api, fields, models


class SaleOrderRentalOps(models.Model):
    _inherit = 'sale.order'

    x_rental_business_line = fields.Selection(
        [
            ('tcn', 'The Collection (TCN)'),
            ('btl', 'Book The Look (BTL)'),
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
            # 1. Clasificación de línea de negocio (TCN vs BTL)
            ciclo = (getattr(order, 'x_studio_ciclo', '') or '').upper()
            channel = (order.x_bo_channel or order.bo_channel or '').lower()
            name_up = (order.name or '').upper()
            if 'BTL' in name_up or ciclo == 'BLT' or 'btl' in channel:
                order.x_rental_business_line = 'btl'
            else:
                order.x_rental_business_line = 'tcn'

            # 2. Estado operativo real basado en traslados de inventario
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
            done_pickings = active_pickings.filtered(lambda p: p.state == 'done')

            status = 'active_rent'
            next_task = ''

            def _has_loc(pks, keywords, dest=True):
                for pk in pks:
                    loc = pk.location_dest_id if dest else pk.location_id
                    cname = (loc.complete_name or '').lower()
                    if any(k in cname for k in keywords):
                        return pk
                return False

            # Evaluar etapa actual desde el final del circuito hacia atrás o por traslados abiertos
            if not open_pickings and done_pickings:
                # Todos los traslados terminados -> verificar si volvió a Bod Shw Rm
                if _has_loc(done_pickings, ('bod shw rm', 'racks', 'garmets btl'), dest=True):
                    status = 'returned'
                    next_task = 'Completado en Showroom'
                else:
                    status = 'active_rent'
                    next_task = 'En poder del cliente'
            else:
                # Revisar si hay prendas en Reparación o Lavandería/Sanitización
                if _has_loc(open_pickings, ('reparaciones',), dest=False) or _has_loc(open_pickings, ('reparaciones',), dest=True):
                    status = 'repair'
                    next_task = 'Seguimiento Reparación'
                elif _has_loc(open_pickings, ('5asec', 'sanitize', 'lavado'), dest=False) or _has_loc(open_pickings, ('5asec', 'sanitize', 'lavado'), dest=True):
                    status = 'laundry'
                    next_task = 'Seguimiento Lavandería / Sanitización'
                # Flujo de salida (antes de llegar a Alquileres)
                elif _has_loc(open_pickings, ('prep. orders',), dest=True):
                    status = 'picking'
                    next_task = 'Recolectar en Showroom'
                elif _has_loc(open_pickings, ('packing zone',), dest=True):
                    status = 'packing'
                    next_task = 'Empacar Oulabag'
                elif _has_loc(open_pickings, ('alquileres',), dest=True):
                    status = 'ready_dispatch'
                    next_task = 'Despachar pedido'
                # Flujo de retorno (ya entregado al cliente)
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
                    elif order.rental_status == 'returned':
                        status = 'returned'
                        next_task = 'Devuelto'

            order.x_rental_op_status = status
            order.x_rental_today_task = next_task
