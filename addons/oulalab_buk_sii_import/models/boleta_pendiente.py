# -*- coding: utf-8 -*-
"""Boletas por emitir en el portal de boletas de Mercado Pago.

El portal no tiene API ni carga por archivo, así que la boleta se emite a mano. Esta lista
junta lo que falta emitir y deja cada dato en el formato del portal, listo para copiar
(ver boleta_formato.py):

* Borradores de factura con documento 39 (boleta electrónica). Los del plan los crea la
  suscripción de Odoo en cada período, con la glosa "1 mes DD-MM-AAAA hasta DD-MM-AAAA".
* Órdenes confirmadas sin factura: Book The Look, venta directa, subasta y contratos del plan
  que todavía no tienen el borrador del período.

Cada fila dice si el pago está confirmado, para no emitir una boleta que no se cobró:

* pago en línea realizado en Odoo (subastas y ventas directas);
* nota del pago BO en estado "paid" con la misma referencia de Mercado Pago que la factura
  del período (la escribe el sync en el contrato);
* liberación del pago en la cartola de Mercado Pago (cobros recurrentes).

También marca los borradores que ya tienen folio (falta publicarlos) y los que ya tienen una
boleta publicada para el mismo período u orden (para no duplicar). Una fila sale de la lista
cuando la factura se publica con su folio o la orden queda facturada.

Las filas "Lista para emitir" con borrador se pueden aprobar para que el robot del portal las
emita (ver boleta_robot.py).
"""
import logging
from datetime import timedelta

from odoo import _, api, fields, models

from . import boleta_formato as fmt
from .boleta_robot import ESTADOS_EMISION

_logger = logging.getLogger(__name__)

PORTAL_URL = 'https://gestion-boletas-mercadopago.qpos.cl/'
PREFIJOS_ORDEN = ('OULAPLAN-', 'BTL-RO-', 'LIQVTA-', 'LIQSUB-')
# Una boleta publicada del mismo cliente cuyo período parte a menos de estos días es del
# mismo mes (el día de cobro se corre de un mes a otro).
DIAS_MISMO_PERIODO = 10
ESTADOS = [
    ('lista', 'Lista para emitir'),
    ('folio', 'Folio ingresado: falta publicar'),
    ('revisar', 'Revisar el pago'),
    ('duplicada', 'Ya tiene boleta'),
    ('sin_pago', 'Sin pago confirmado'),
]
ORDEN_ESTADO = {clave: i for i, (clave, _nombre) in enumerate(ESTADOS)}
TIPOS = [
    ('plan', 'Plan'),
    ('btl', 'Book The Look'),
    ('venta', 'Venta directa / subasta'),
    ('otro', 'Otro'),
]


class OulalabBoletaPendiente(models.Model):
    _name = 'oulalab.boleta.pendiente'
    _description = 'Boleta por emitir en el portal de Mercado Pago'
    _order = 'estado_orden, fecha desc, id desc'
    _rec_name = 'origen'

    origen = fields.Char(string='Origen', readonly=True)
    tipo = fields.Selection(TIPOS, string='Tipo', readonly=True)
    estado = fields.Selection(ESTADOS, string='Estado', readonly=True)
    estado_orden = fields.Integer(readonly=True)
    move_id = fields.Many2one('account.move', string='Borrador de boleta', readonly=True,
                              ondelete='cascade', index=True)
    order_id = fields.Many2one('sale.order', string='Orden', readonly=True, ondelete='cascade',
                               index=True)
    partner_id = fields.Many2one('res.partner', string='Cliente', readonly=True)
    fecha = fields.Date(string='Fecha', readonly=True)
    rut = fields.Char(string='RUT', readonly=True)
    nombre = fields.Char(string='Nombre', readonly=True)
    direccion = fields.Char(string='Dirección', readonly=True)
    comuna = fields.Char(string='Comuna', readonly=True)
    email = fields.Char(string='Correo', readonly=True)
    doc_ref = fields.Char(string='Doc. Ref.', readonly=True)
    folio_ref = fields.Char(string='Folio (ref.)', readonly=True)
    cod_ref = fields.Char(string='Cod Ref', readonly=True)
    total = fields.Integer(string='Total', readonly=True)
    pago = fields.Char(string='Pago', readonly=True)
    aviso = fields.Char(string='Revisar', readonly=True)
    linea_ids = fields.One2many('oulalab.boleta.pendiente.linea', 'boleta_id', string='Detalle',
                                readonly=True)
    emision_id = fields.Many2one('oulalab.boleta.emision', string='Emisión del robot',
                                 compute='_compute_emision')
    emision_estado = fields.Selection(ESTADOS_EMISION, string='Robot', compute='_compute_emision')

    def _compute_emision(self):
        """Última emisión del robot para el borrador de cada fila."""
        ultima = {}
        moves = self.move_id
        if moves:
            for emision in self.env['oulalab.boleta.emision'].sudo().search(
                    [('move_id', 'in', moves.ids)], order='id desc'):
                ultima.setdefault(emision.move_id.id, emision)
        for fila in self:
            emision = ultima.get(fila.move_id.id) if fila.move_id else False
            fila.emision_id = emision or False
            fila.emision_estado = emision.estado if emision else False

    # ------------------------------------------------------------------
    # Acciones
    # ------------------------------------------------------------------
    def action_aprobar(self):
        """Aprueba las filas seleccionadas para que el robot las emita en el portal."""
        creadas, omitidas = self.env['oulalab.boleta.emision']._aprobar_filas(self)
        partes = []
        if creadas:
            partes.append(_('%s aprobada(s) para el robot.', len(creadas)))
        if omitidas:
            partes.append(_('No se aprobaron: %s', '; '.join(f'{o}: {m}' for o, m in omitidas)))
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Robot de boletas'),
                'message': ' '.join(partes) or _('Nada que aprobar.'),
                'type': 'warning' if omitidas else 'success',
                'sticky': bool(omitidas),
                'next': {'type': 'ir.actions.client', 'tag': 'reload'},
            },
        }

    def action_quitar_aprobacion(self):
        activas = self.emision_id.filtered(lambda e: e.estado in ('aprobada', 'ensayada'))
        activas.action_cancelar()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    @api.model
    def action_abrir(self):
        """Menú: actualiza la lista y la abre."""
        self._refrescar()
        return self.env['ir.actions.act_window']._for_xml_id(
            'oulalab_buk_sii_import.action_boleta_pendiente')

    def action_actualizar(self):
        self._refrescar()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_abrir_origen(self):
        self.ensure_one()
        destino = self.move_id or self.order_id
        if not destino:
            return False
        return {
            'type': 'ir.actions.act_window',
            'res_model': destino._name,
            'res_id': destino.id,
            'view_mode': 'form',
            'target': 'current',
        }

    def action_abrir_portal(self):
        return {'type': 'ir.actions.act_url', 'url': PORTAL_URL, 'target': 'new'}

    @api.model
    def _cron_refrescar(self):
        self._refrescar()

    # ------------------------------------------------------------------
    # Armado de la lista
    # ------------------------------------------------------------------
    @api.model
    def _refrescar(self):
        """Rehace la lista: crea, actualiza o quita filas según los borradores y órdenes."""
        move_model = self.env['account.move'].sudo()
        order_model = self.env['sale.order'].sudo()
        borradores = move_model.search([
            ('move_type', '=', 'out_invoice'),
            ('state', '=', 'draft'),
            ('l10n_latam_document_type_id.code', '=', '39'),
        ])
        dominio = [('state', '=', 'sale'), ('invoice_status', '=', 'to invoice')]
        dominio += ['|'] * (len(PREFIJOS_ORDEN) - 1)
        dominio += [('name', '=like', f'{prefijo}%') for prefijo in PREFIJOS_ORDEN]
        cubiertas = borradores.invoice_line_ids.sale_line_ids.order_id
        origenes = set(borradores.mapped('invoice_origin')) - {False}
        ordenes = order_model.search(dominio).filtered(
            lambda o: o not in cubiertas and o.name not in origenes)

        filas = {}
        for move in borradores:
            try:
                filas[('move', move.id)] = self._datos_borrador(move)
            except Exception:  # una fila rara no debe dejar la lista vacía
                _logger.exception('Boletas por emitir: no se pudo armar %s', move.display_name)
        for orden in ordenes:
            try:
                filas[('order', orden.id)] = self._datos_orden(orden)
            except Exception:
                _logger.exception('Boletas por emitir: no se pudo armar %s', orden.name)

        actuales = self.sudo().search([])
        por_clave, sobrantes = {}, self.sudo().browse()
        for rec in actuales:
            clave = ('move', rec.move_id.id) if rec.move_id else ('order', rec.order_id.id)
            if clave in por_clave or clave not in filas:
                sobrantes |= rec
            else:
                por_clave[clave] = rec
        for clave, vals in filas.items():
            vals.pop('portal_lineas', None)
            lineas = vals.pop('lineas')
            vals['linea_ids'] = [(5, 0, 0)] + [(0, 0, linea) for linea in lineas]
            if clave in por_clave:
                por_clave[clave].write(vals)
            else:
                self.sudo().create(vals)
        sobrantes.unlink()
        return len(filas)

    def _datos_borrador(self, move):
        orden = move.invoice_line_ids.sale_line_ids.order_id[:1]
        origen = orden.name or move.invoice_origin or move.ref or move.display_name or ''
        tipo = fmt.tipo_de(origen)
        items = [
            (linea.product_id, linea.quantity, linea.price_total, linea.discount, linea.name,
             linea.price_subtotal)
            for linea in move.invoice_line_ids if linea.display_type == 'product'
        ]
        vals = self._base(move.partner_id, origen, tipo, items, move.invoice_date or move.date)
        vals.update({'move_id': move.id, 'order_id': orden.id or False})
        if move.l10n_latam_document_number:
            estado = 'folio'
            pago = f'Folio {move.l10n_latam_document_number} ya ingresado: publica la factura en Odoo.'
        else:
            publicada = self._boleta_publicada(move, orden, tipo)
            if publicada:
                estado = 'duplicada'
                pago = (f'Ya existe {publicada.name} para este {"período" if tipo == "plan" else "origen"}: '
                        'revisa y elimina este borrador.')
            else:
                estado, pago = self._estado_pago(move, orden, tipo)
        vals.update({'estado': estado, 'estado_orden': ORDEN_ESTADO[estado], 'pago': pago})
        return vals

    def _datos_orden(self, orden):
        tipo = fmt.tipo_de(orden.name)
        items = [
            (linea.product_id, linea.product_uom_qty, linea.price_total, linea.discount, linea.name,
             linea.price_subtotal)
            for linea in orden.order_line if not linea.display_type
        ]
        fecha = orden.date_order.date() if orden.date_order else False
        vals = self._base(orden.partner_id, orden.name, tipo, items, fecha)
        vals['order_id'] = orden.id
        publicada = self.env['account.move'].sudo().search([
            ('move_type', '=', 'out_invoice'),
            ('state', '=', 'posted'),
            ('invoice_origin', '=', orden.name),
        ], limit=1)
        if publicada and tipo != 'plan':
            estado = 'duplicada'
            pago = f'Ya existe {publicada.name} para esta orden: revisa por qué sigue "por facturar".'
        else:
            estado, pago = self._estado_pago(None, orden, tipo)
        if tipo == 'plan':
            vals['aviso'] = '; '.join(filter(None, [
                vals.get('aviso'),
                'La suscripción aún no crea el borrador del período: créalo desde el contrato.',
            ]))
        vals.update({'estado': estado, 'estado_orden': ORDEN_ESTADO[estado], 'pago': pago})
        return vals

    @api.model
    def _datos_para_portal(self, vals, move=None):
        """Lo que el robot escribe en el formulario del portal, a partir de una fila armada por
        _datos_borrador: es la foto que queda guardada al aprobar. Nombre y comuna van en
        mayúsculas, como en las boletas emitidas a mano."""
        receptor = None
        if vals.get('rut'):
            receptor = {
                'rut': vals['rut'],
                'nombre': (vals.get('nombre') or '').strip().upper(),
                'direccion': (vals.get('direccion') or '').strip(),
                'comuna': (vals.get('comuna') or '').strip().upper(),
                'email': (vals.get('email') or '').strip(),
            }
        referencia = None
        if vals.get('doc_ref'):
            referencia = {
                'tipo': fmt.DOC_REF_PORTAL.get(vals['doc_ref'], ''),
                'nombre': vals['doc_ref'],
                'folio': vals.get('folio_ref') or '',
                'codigo': vals.get('cod_ref') or '',
            }
        inicio = None
        if move:
            inicio = next((p[1] for p in (fmt.periodo_glosa(linea.name)
                                          for linea in move.invoice_line_ids) if p), None)
        fecha = vals.get('fecha')
        return {
            'version': 1,
            'origen': vals.get('origen') or '',
            'tipo': vals.get('tipo') or '',
            'fecha': fields.Date.to_string(fecha) if fecha else '',
            'periodo_inicio': fields.Date.to_string(inicio) if inicio else '',
            'receptor': receptor,
            'lineas': vals.get('portal_lineas') or [],
            'referencia': referencia,
            'total': vals.get('total') or 0,
        }

    def _base(self, partner, origen, tipo, items, fecha):
        doc_ref, folio_ref, cod_ref = fmt.referencia(origen)
        suscriptora = tipo == 'btl' and self._es_suscriptora(partner, fecha)
        lineas = self._lineas(items, tipo, cod_ref, suscriptora)
        rut = fmt.formato_rut(partner.vat)
        direccion = ', '.join(filter(None, [partner.street, partner.street2]))
        avisos = []
        if not rut:
            avisos.append('Cliente sin RUT: la boleta sale sin receptor.')
        elif not direccion:
            avisos.append('Cliente sin dirección: el portal la exige si la boleta lleva RUT.')
        if not lineas:
            avisos.append('Sin líneas con monto.')
        if tipo == 'plan' and any(not linea['detalle'] for linea in lineas):
            avisos.append('Falta el período "1 mes … hasta …" en la línea del plan.')
        if any(not linea['codigo'] for linea in lineas):
            avisos.append('Hay un producto sin código.')
        if any(linea['_origen_precio'] == 'suscriptora' for linea in lineas):
            avisos.append('Precio público calculado: lo cobrado a una suscriptora activa + 20 %.')
        if any(not linea['_pct_exacto'] for linea in lineas):
            avisos.append('El descuento no es un % exacto: el portal calcularía otro monto.')
        return {
            'origen': origen,
            'tipo': tipo,
            'partner_id': partner.id,
            'fecha': fecha or False,
            'rut': rut,
            'nombre': partner.name or '',
            'direccion': direccion,
            'comuna': partner.city or '',
            'email': (partner.email or '').strip(),
            'doc_ref': doc_ref,
            'folio_ref': folio_ref,
            'cod_ref': cod_ref,
            'total': sum(linea['_subtotal'] for linea in lineas),
            'aviso': '; '.join(avisos),
            'lineas': [{k: v for k, v in linea.items() if not k.startswith('_')} for linea in lineas],
            'portal_lineas': [{
                'codigo': linea['codigo'],
                'detalle': linea['detalle'],
                'descripcion': linea['detalle_adicional'] or '',
                'cantidad': linea['_cantidad'],
                'precio': linea['_unitario'],
                'descuento': linea['_descuento'],
                'descuento_pct': linea['_pct'],
                'subtotal': linea['_subtotal'],
            } for linea in lineas],
        }

    def _lineas(self, items, tipo, cod_ref, suscriptora=False):
        """Líneas con monto. Una línea negativa (p. ej. "Descuento") va como descuento de la
        línea más cara, porque el portal no recibe líneas negativas. En Book The Look el valor
        unitario es el precio público de la prenda y la rebaja de suscriptora va como descuento."""
        lineas, rebaja = [], 0
        for producto, cantidad, total, descuento_pct, texto, sin_iva in items:
            total = total or 0.0
            if total < -0.5:
                rebaja += round(-total)
                continue
            if total <= 0.5:
                continue
            origen_precio = ''
            if tipo == 'btl' and not descuento_pct:
                cant, unitario, descuento, subtotal, origen_precio = fmt.montos_btl(
                    total, cantidad, self._precio_publico(producto, total, sin_iva), suscriptora)
            else:
                cant, unitario, descuento, subtotal = fmt.montos_linea(total, cantidad, descuento_pct)
            if tipo == 'plan':
                detalle, adicional = fmt.detalle_plan(texto), ''
            else:
                marca = producto.x_studio_marca if 'x_studio_marca' in producto._fields else ''
                nombre = fmt.nombre_prenda(producto.name or texto, marca or '')
                detalle, adicional = fmt.detalle_prenda(tipo, cod_ref, nombre)
            lineas.append({
                'secuencia': len(lineas) + 1,
                'codigo': producto.default_code or producto.barcode or '',
                'cantidad': str(cant),
                'detalle': detalle,
                'detalle_adicional': adicional,
                'valor_unitario': str(unitario),
                '_cantidad': cant,
                '_unitario': unitario,
                '_descuento': descuento,
                '_subtotal': subtotal,
                '_origen_precio': origen_precio,
            })
        if rebaja and lineas:
            mayor = max(lineas, key=lambda linea: linea['_subtotal'])
            mayor['_descuento'] += rebaja
            mayor['_subtotal'] -= rebaja
        for linea in lineas:
            pct, exacto = fmt.porcentaje_descuento(linea['_unitario'], linea['_cantidad'],
                                                   linea['_descuento'])
            linea['_pct'], linea['_pct_exacto'] = pct, exacto
            linea['descuento'] = str(linea['_descuento']) if linea['_descuento'] else ''
            linea['descuento_pct'] = fmt.texto_porcentaje(pct) if linea['_descuento'] else ''
            linea['subtotal'] = str(linea['_subtotal'])
        return lineas

    def _precio_publico(self, producto, total, sin_iva):
        """Precio público con IVA de una prenda Book The Look: el precio de arriendo de la prenda
        (período BTL si hay varios), con la misma tasa de impuesto de la línea. None si no hay."""
        plantilla = producto.product_tmpl_id
        if 'product_pricing_ids' not in plantilla._fields or not sin_iva:
            return None
        precios = plantilla.product_pricing_ids.filtered(lambda p: p.price > 0)
        if not precios:
            return None
        btl = precios.filtered(
            lambda p: (p.recurrence_id.display_name or '').strip().upper() in ('BTL', 'BLT'))
        precio = (btl or precios)[:1]
        return precio.price * (total / sin_iva)

    def _es_suscriptora(self, partner, fecha):
        """¿La clienta tenía un contrato del plan vigente en esa fecha?"""
        orden = self.env['sale.order']
        if not partner or not fecha or not {'is_subscription', 'start_date', 'end_date'} <= set(orden._fields):
            return False
        return bool(orden.sudo().search_count([
            ('partner_id', '=', partner.commercial_partner_id.id),
            ('is_subscription', '=', True),
            ('state', '=', 'sale'),
            ('start_date', '<=', fecha),
            '|', ('end_date', '=', False), ('end_date', '>=', fecha),
        ], limit=1))

    # ------------------------------------------------------------------
    # Pago y duplicados
    # ------------------------------------------------------------------
    def _estado_pago(self, move, orden, tipo):
        """(estado, texto). El contrato del plan guarda la referencia de su PRIMER pago, así que
        para el plan solo vale la de la factura del período (el sync la estampa por período)."""
        refs = []
        if move and 'x_bo_mp_external_ref' in move._fields and move.x_bo_mp_external_ref:
            refs.append(move.x_bo_mp_external_ref.strip())
        if tipo != 'plan' and orden and 'x_bo_mp_external_ref' in orden._fields \
                and orden.x_bo_mp_external_ref:
            refs.append(orden.x_bo_mp_external_ref.strip())
        refs = list(dict.fromkeys(ref for ref in refs if ref))

        if orden and 'transaction_ids' in orden._fields:
            transaccion = orden.transaction_ids.filtered(lambda t: t.state == 'done')[:1]
            if transaccion:
                return 'lista', f'Pagado en línea ({transaccion.reference}).'

        mensajes = self.env['mail.message'].sudo()
        cartola = self.env['account.bank.statement.line'].sudo()
        donde = [('model', '=', 'sale.order')]
        if orden:
            donde.append(('res_id', '=', orden.id))
        otros_estados = []
        for ref in refs:
            for mensaje in mensajes.search(donde + [('body', 'ilike', ref)],
                                           order='date desc, id desc', limit=10):
                hallado = fmt.estado_nota_pago(mensaje.body, ref)
                if not hallado:
                    continue
                estado_bo, fecha_iso = hallado
                if estado_bo == 'paid':
                    dia = fmt.dia_chile(fecha_iso)
                    cuando = f' el {dia:%d-%m-%Y}' if dia else ''
                    return 'lista', f'Pagado según BO{cuando} (ref. {ref}).'
                otros_estados.append(estado_bo)
            mp_id = fmt.mp_payment_id(ref)
            if mp_id:
                liberacion = cartola.search([('payment_ref', 'ilike', f'#{mp_id}'),
                                             ('amount', '>', 0)], limit=1)
                if liberacion:
                    return 'lista', (f'Liberado en Mercado Pago el {liberacion.date:%d-%m-%Y} '
                                     f'(pago {mp_id}).')
        if otros_estados:
            return 'sin_pago', f"BO informa el pago como '{otros_estados[0]}' (ref. {refs[0]})."
        if tipo == 'plan':
            return 'sin_pago', 'Sin pago de Mercado Pago registrado para este período.'
        return 'revisar', 'Sin referencia de pago en Odoo: revisa el cobro en Mercado Pago.'

    def _boleta_publicada(self, move, orden, tipo):
        """Boleta publicada (y no anulada) que ya cubre lo mismo que el borrador."""
        base = [
            ('move_type', '=', 'out_invoice'),
            ('state', '=', 'posted'),
            ('partner_id', '=', move.partner_id.id),
            ('id', '!=', move.id),
        ]
        moves = self.env['account.move'].sudo()
        if tipo != 'plan':
            if not move.invoice_origin:
                return moves
            return moves.search(base + [('invoice_origin', '=', move.invoice_origin),
                                        ('payment_state', '!=', 'reversed')], limit=1)
        inicio = next((p[1] for p in (fmt.periodo_glosa(linea.name)
                                      for linea in move.invoice_line_ids) if p), None)
        if not inicio:
            return moves
        candidatas = moves.search(base + [
            ('invoice_date', '>=', inicio - timedelta(days=60)),
            ('payment_state', '!=', 'reversed'),
        ])
        for candidata in candidatas:
            for linea in candidata.invoice_line_ids:
                periodo = fmt.periodo_glosa(linea.name)
                if not periodo or abs((periodo[1] - inicio).days) >= DIAS_MISMO_PERIODO:
                    continue
                otra = linea.sale_line_ids.order_id
                if orden and otra and orden not in otra:
                    continue
                return candidata
        return moves


class OulalabBoletaPendienteLinea(models.Model):
    _name = 'oulalab.boleta.pendiente.linea'
    _description = 'Línea de boleta por emitir'
    _order = 'boleta_id, secuencia, id'

    boleta_id = fields.Many2one('oulalab.boleta.pendiente', required=True, ondelete='cascade',
                                index=True)
    secuencia = fields.Integer()
    codigo = fields.Char(string='Código')
    cantidad = fields.Char(string='Cantidad')
    detalle = fields.Char(string='Detalle')
    detalle_adicional = fields.Char(string='Descripción')
    valor_unitario = fields.Char(string='Valor unitario')
    descuento_pct = fields.Char(string='% Dcto.')
    descuento = fields.Char(string='Descuento')
    subtotal = fields.Char(string='Subtotal')
