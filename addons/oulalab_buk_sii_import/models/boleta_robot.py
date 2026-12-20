# -*- coding: utf-8 -*-
"""Robot del portal de boletas de Mercado Pago: aprobación en Odoo y API para el robot.

El robot corre fuera de Odoo (scripts/boletas_mp_robot, en la VM de Google Cloud) con una
sesión del portal que abre una persona. Odoo le entrega lo aprobado y recibe el resultado por
JSON-RPC (métodos robot_* de oulalab.boleta.robot, con la API Key de un usuario de
Contabilidad):

1. En "Boletas por emitir" se aprueba una boleta "Lista para emitir" que tiene borrador: queda
   una emisión con la foto de los datos aprobados (oulalab.boleta.emision).
2. robot_ciclo entrega el modo (pausado / ensayo / emitir) y las emisiones pendientes, después
   de revisar cada una contra la lista: si dejó de estar lista o sus datos cambiaron, no sale.
3. robot_tomar, en modo emitir, marca la emisión "Emitiendo" antes de presionar Emitir. Una
   emisión que queda a medias nunca se reintenta sola: pasa a "Revisar en el portal".
4. robot_resultado: ensayo (captura de la vista previa), emitida (el folio se escribe en el
   borrador y este se publica con la fecha de emisión, como se hace a mano), error o revisar.
5. robot_estado es el latido del robot; si la sesión de Mercado Pago expira, Odoo avisa.
"""
import base64
import binascii
import json
import logging
import re
from datetime import timedelta

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from . import boleta_formato as fmt

_logger = logging.getLogger(__name__)

MODOS = [
    ('pausado', 'Pausado'),
    ('ensayo', 'Ensayo: llena y previsualiza, no emite'),
    ('emitir', 'Emitir las aprobadas'),
]
ESTADOS_ROBOT = [
    ('nuevo', 'Sin conectar'),
    ('ok', 'Sesión activa'),
    ('login', 'Requiere iniciar sesión'),
    ('error', 'Error'),
]
ESTADOS_EMISION = [
    ('aprobada', 'Aprobada'),
    ('ensayada', 'Ensayo OK'),
    ('en_proceso', 'Emitiendo'),
    ('emitida', 'Emitida'),
    ('revisar', 'Revisar en el portal'),
    ('error', 'Error'),
    ('cancelada', 'Cancelada'),
]
ACTIVAS = ('aprobada', 'ensayada', 'en_proceso')
# "Emitiendo" sin resultado por más de esto: queda para revisar en el portal.
MINUTOS_SIN_RESULTADO = 30
# Sin contacto del robot por más de esto, con boletas aprobadas: Odoo avisa.
HORAS_SIN_CONTACTO = 2
GRUPO = 'account.group_account_invoice'
TIPOS_ADJUNTO = {'image/png', 'image/jpeg', 'application/json', 'text/plain', 'application/pdf'}
MAX_ADJUNTO = 6 * 1024 * 1024  # bytes en base64


def _ahora():
    return fields.Datetime.now()


class OulalabBoletaRobot(models.Model):
    _name = 'oulalab.boleta.robot'
    _description = 'Robot del portal de boletas de Mercado Pago'
    _inherit = ['mail.thread']

    name = fields.Char(required=True, default='Robot de boletas MP')
    modo = fields.Selection(
        MODOS, required=True, default='ensayo', tracking=True,
        help='Pausado: no hace nada. Ensayo: llena el formulario de cada boleta aprobada y se '
             'detiene en la vista previa (deja la captura en la emisión). Emitir: emite las '
             'boletas aprobadas y registra el folio en Odoo.')
    estado = fields.Selection(ESTADOS_ROBOT, default='nuevo', readonly=True, tracking=True)
    mensaje = fields.Char(readonly=True)
    ultimo_contacto = fields.Datetime(string='Último contacto', readonly=True)
    ultima_sesion_ok = fields.Datetime(string='Última sesión activa', readonly=True)
    usuario_robot_id = fields.Many2one('res.users', string='Usuario del robot', readonly=True)
    aviso_sin_contacto = fields.Boolean(readonly=True)
    pedir_reconocimiento = fields.Boolean(
        string='Reconocer el portal',
        help='En su próximo ciclo el robot recorre los formularios del portal (sin datos de '
             'clientes) y deja aquí su estructura y capturas, para ajustar el robot.')
    horas_chequeo = fields.Integer(string='Revisar la sesión cada (horas)', default=6)
    max_por_ciclo = fields.Integer(string='Boletas por ciclo (máx.)', default=5)
    emisor_email = fields.Char(string='Correo del emisor',
                               help='Correo que el robot escribe en "Datos del Emisor".')
    emisor_telefono = fields.Char(string='Teléfono del emisor')
    emisor_giro = fields.Char(string='Giro del emisor (texto de la lista)',
                              default='ALQUILER DE OTROS EFECTOS PERSONALES',
                              help='El robot elige la opción de "Giro" que contiene este texto.')
    responsable_ids = fields.Many2many('res.users', string='Avisar a',
                                       help='Reciben los avisos del robot. Vacío: el usuario '
                                            'del robot.')
    pendientes = fields.Integer(string='Aprobadas sin emitir', compute='_compute_pendientes')

    def _compute_pendientes(self):
        cantidad = self.env['oulalab.boleta.emision'].sudo().search_count(
            [('estado', 'in', ('aprobada', 'ensayada'))])
        for robot in self:
            robot.pendientes = cantidad

    # ------------------------------------------------------------------
    # Utilidades
    # ------------------------------------------------------------------
    @api.model
    def _robot(self):
        robot = self.env.ref('oulalab_buk_sii_import.robot_boletas_mp', raise_if_not_found=False)
        robot = robot or self.sudo().search([], limit=1) or self.sudo().create({})
        return robot.sudo()

    @api.model
    def _comprobar_acceso(self):
        if not self.env.user.has_group(GRUPO):
            raise AccessError(_('El robot de boletas necesita un usuario de Contabilidad.'))

    def _avisar(self, titulo, cuerpo):
        """Nota en el robot que notifica (bandeja o correo, según cada usuario) a los
        responsables; la firma OdooBot para que también le llegue al usuario del robot."""
        self.ensure_one()
        usuarios = self.responsable_ids or self.usuario_robot_id
        bot = self.env.ref('base.partner_root', raise_if_not_found=False)
        socios = usuarios.partner_id - (bot or self.env['res.partner'])
        self.message_post(
            body=Markup('<p><b>%s</b></p><p>%s</p>') % (titulo, cuerpo),
            message_type='comment', subtype_xmlid='mail.mt_note',
            partner_ids=socios.ids, author_id=bot.id if bot else None,
        )

    @api.model
    def _adjuntar(self, archivos, registro):
        """Crea los adjuntos que manda el robot (base64) en el registro."""
        Adjunto = self.env['ir.attachment'].sudo()
        adjuntos = Adjunto.browse()
        for archivo in (archivos or [])[:10]:
            datos = (archivo or {}).get('datos') or ''
            tipo = (archivo or {}).get('mimetype') or 'image/png'
            if not datos or len(datos) > MAX_ADJUNTO or tipo not in TIPOS_ADJUNTO:
                continue
            try:
                base64.b64decode(datos, validate=True)
            except (binascii.Error, ValueError):
                continue
            nombre = re.sub(r'[^\w.\- ]', '_', (archivo.get('nombre') or 'captura.png'))[:80]
            adjuntos |= Adjunto.create({
                'name': nombre, 'datas': datos, 'mimetype': tipo,
                'res_model': registro._name, 'res_id': registro.id,
            })
        return adjuntos

    def action_pedir_reconocimiento(self):
        self.write({'pedir_reconocimiento': True})
        return True

    def action_ver_emisiones(self):
        return self.env['ir.actions.act_window']._for_xml_id(
            'oulalab_buk_sii_import.action_boleta_emision')

    @api.model
    def action_abrir_robot(self):
        robot = self._robot()
        return {
            'type': 'ir.actions.act_window',
            'name': robot.name,
            'res_model': self._name,
            'res_id': robot.id,
            'view_mode': 'form',
            'target': 'current',
        }

    # ------------------------------------------------------------------
    # API del robot (JSON-RPC)
    # ------------------------------------------------------------------
    @api.model
    def robot_ciclo(self):
        """Qué hacer en este ciclo: modo, datos del emisor y emisiones pendientes."""
        self._comprobar_acceso()
        robot = self._robot()
        ahora = _ahora()
        robot.write({'ultimo_contacto': ahora, 'aviso_sin_contacto': False,
                     'usuario_robot_id': self.env.user.id})
        Emision = self.env['oulalab.boleta.emision'].sudo()
        Emision._vigilar()
        tareas = []
        # Esperando que una persona inicie sesión (npm run login avisa 'ok'): no abre el navegador.
        esperando_login = robot.estado == 'login'
        if robot.modo != 'pausado' and not esperando_login:
            estados = ['aprobada'] if robot.modo == 'ensayo' else ['aprobada', 'ensayada']
            for emision in Emision.search([('estado', 'in', estados)], order='aprobado_el, id'):
                if len(tareas) >= max(robot.max_por_ciclo, 1):
                    break
                if emision._revalidar():
                    tareas.append({'id': emision.id, 'origen': emision.origen,
                                   'datos': json.loads(emision.datos)})
        vence = robot.ultima_sesion_ok and \
            robot.ultima_sesion_ok + timedelta(hours=max(robot.horas_chequeo, 1))
        return {
            'modo': robot.modo,
            'reconocer': bool(robot.pedir_reconocimiento) and not esperando_login,
            'chequear_sesion': robot.modo != 'pausado' and not esperando_login
            and (not vence or vence <= ahora),
            'emisor': {
                'email': (robot.emisor_email or '').strip(),
                'telefono': (robot.emisor_telefono or '').strip(),
                'giro': (robot.emisor_giro or '').strip(),
            },
            'tareas': tareas,
        }

    @api.model
    def robot_estado(self, estado, mensaje=''):
        """Latido: 'ok' (sesión activa), 'login' (hay que iniciar sesión) o 'error'."""
        self._comprobar_acceso()
        if estado not in dict(ESTADOS_ROBOT):
            raise UserError(_('Estado de robot desconocido: %s', estado))
        robot = self._robot()
        antes = robot.estado
        ahora = _ahora()
        vals = {'estado': estado, 'mensaje': (mensaje or '')[:500], 'ultimo_contacto': ahora,
                'aviso_sin_contacto': False, 'usuario_robot_id': self.env.user.id}
        if estado == 'ok':
            vals['ultima_sesion_ok'] = ahora
        robot.write(vals)
        if estado != antes and estado == 'login':
            robot._avisar(
                _('El robot de boletas necesita que inicies sesión en Mercado Pago'),
                _('La sesión del portal expiró o Mercado Pago pide verificarla. Sigue "Iniciar '
                  'sesión" en el README del robot (Cloud Shell → vista previa web). Mientras '
                  'tanto no se emite nada. %s', mensaje or ''))
        elif estado != antes and estado == 'error':
            robot._avisar(_('El robot de boletas tuvo un error'), mensaje or '')
        return True

    @api.model
    def robot_tomar(self, emision_id, modo):
        """¿Puede el robot trabajar esta emisión? En modo emitir la marca "Emitiendo" (antes de
        presionar Emitir en el portal) para que nunca se emita dos veces."""
        self._comprobar_acceso()
        Emision = self.env['oulalab.boleta.emision'].sudo()
        emision = Emision.browse(int(emision_id)).exists()
        if not emision:
            return False
        if modo == 'ensayo':
            return emision.estado == 'aprobada'
        if modo != 'emitir' or self._robot().modo != 'emitir':
            return False
        self.env.cr.execute('SELECT id FROM oulalab_boleta_emision WHERE id = %s FOR UPDATE',
                            [emision.id])
        emision.invalidate_recordset()
        if emision.estado not in ('aprobada', 'ensayada') or not emision._revalidar():
            return False
        emision.write({'estado': 'en_proceso', 'tomado_el': _ahora(),
                       'mensaje': _('Emitiendo en el portal…')})
        return True

    @api.model
    def robot_resultado(self, emision_id, resultado):
        """Resultado de una emisión: {'estado': 'ensayada'|'emitida'|'error'|'revisar',
        'mensaje', 'folio', 'fecha' (AAAA-MM-DD), 'capturas': [{'nombre', 'datos', 'mimetype'}]}."""
        self._comprobar_acceso()
        emision = self.env['oulalab.boleta.emision'].sudo().browse(int(emision_id)).exists()
        if not emision:
            raise UserError(_('No existe la emisión %s.', emision_id))
        return emision._aplicar_resultado(resultado or {})

    @api.model
    def robot_reconocimiento(self, archivos, mensaje=''):
        """Estructura de los formularios del portal (sin datos de clientes) y capturas."""
        self._comprobar_acceso()
        robot = self._robot()
        adjuntos = self._adjuntar(archivos, robot)
        robot.write({'pedir_reconocimiento': False})
        robot.message_post(
            body=Markup('<p><b>%s</b></p><p>%s</p>') % (_('Reconocimiento del portal'), mensaje or ''),
            message_type='comment', subtype_xmlid='mail.mt_note', attachment_ids=adjuntos.ids)
        return adjuntos.ids

    @api.model
    def _cron_vigilar(self):
        """Saca de "Emitiendo" lo que quedó a medias y avisa si el robot dejó de conectarse
        habiendo boletas aprobadas."""
        Emision = self.env['oulalab.boleta.emision'].sudo()
        Emision._vigilar()
        robot = self._robot()
        if robot.modo == 'pausado' or robot.aviso_sin_contacto:
            return
        pendientes = Emision.search_count([('estado', 'in', ('aprobada', 'ensayada'))])
        limite = _ahora() - timedelta(hours=HORAS_SIN_CONTACTO)
        if pendientes and (not robot.ultimo_contacto or robot.ultimo_contacto < limite):
            desde = fields.Datetime.context_timestamp(robot, robot.ultimo_contacto).strftime(
                '%d-%m-%Y %H:%M') if robot.ultimo_contacto else _('nunca')
            robot._avisar(
                _('El robot de boletas no responde'),
                _('Hay %(n)s boleta(s) aprobada(s) y el robot no se conecta a Odoo desde '
                  '%(desde)s. Revisa la VM (pm2 status boletas-mp).', n=pendientes, desde=desde))
            robot.aviso_sin_contacto = True


class OulalabBoletaEmision(models.Model):
    _name = 'oulalab.boleta.emision'
    _description = 'Emisión de una boleta por el robot del portal de Mercado Pago'
    _inherit = ['mail.thread']
    _order = 'id desc'
    _rec_name = 'origen'

    origen = fields.Char(readonly=True)
    move_id = fields.Many2one('account.move', string='Borrador de boleta', readonly=True,
                              index=True, ondelete='set null')
    partner_id = fields.Many2one('res.partner', string='Cliente', readonly=True)
    total = fields.Integer(readonly=True)
    estado = fields.Selection(ESTADOS_EMISION, default='aprobada', required=True, readonly=True,
                              index=True, tracking=True)
    mensaje = fields.Char(readonly=True)
    folio = fields.Char(readonly=True, tracking=True)
    datos = fields.Text(string='Datos aprobados (JSON)', readonly=True)
    datos_legibles = fields.Text(string='Datos para el portal', compute='_compute_datos_legibles')
    aprobado_por = fields.Many2one('res.users', readonly=True)
    aprobado_el = fields.Datetime(readonly=True)
    ensayado_el = fields.Datetime(string='Ensayo', readonly=True)
    tomado_el = fields.Datetime(string='Emitiendo desde', readonly=True)
    emitido_el = fields.Datetime(string='Emitida el', readonly=True)

    def _compute_datos_legibles(self):
        for emision in self:
            try:
                emision.datos_legibles = json.dumps(json.loads(emision.datos or '{}'), indent=2,
                                                    ensure_ascii=False)
            except ValueError:
                emision.datos_legibles = emision.datos or ''

    # ------------------------------------------------------------------
    # Aprobación
    # ------------------------------------------------------------------
    @api.model
    def _aprobar_filas(self, filas):
        """Crea una emisión por cada fila lista. Devuelve (emisiones, [(origen, motivo)])."""
        Fila = self.env['oulalab.boleta.pendiente'].sudo()
        nombres_estado = dict(Fila._fields['estado'].selection)
        creadas, omitidas = self.browse(), []
        for fila in filas:
            origen = fila.origen or str(fila.id)
            move = fila.move_id
            if not move:
                omitidas.append((origen, _('sin borrador de factura (créalo desde la orden)')))
                continue
            if move.state != 'draft':
                omitidas.append((origen, _('el borrador ya no está en borrador')))
                continue
            if self.sudo().search_count([('move_id', '=', move.id), ('estado', 'in', ACTIVAS)]):
                omitidas.append((origen, _('ya está aprobada')))
                continue
            vals = Fila._datos_borrador(move)
            if vals['estado'] != 'lista':
                omitidas.append((origen, nombres_estado.get(vals['estado'], vals['estado']).lower()))
                continue
            datos = Fila._datos_para_portal(vals, move)
            problema = self._problema_para_robot(datos)
            if problema:
                omitidas.append((origen, problema))
                continue
            emision = self.create({
                'origen': datos['origen'] or move.display_name,
                'move_id': move.id,
                'partner_id': move.partner_id.id,
                'total': datos['total'],
                'datos': self._json(datos),
                'aprobado_por': self.env.user.id,
                'aprobado_el': _ahora(),
                'mensaje': _('Aprobada: el robot la toma en su próximo ciclo.'),
            })
            creadas |= emision
        return creadas, omitidas

    @api.model
    def _json(self, datos):
        return json.dumps(datos, sort_keys=True, ensure_ascii=False)

    @api.model
    def _problema_para_robot(self, datos):
        """Motivo por el que el robot no podría emitirla tal cual ('' si puede)."""
        if not datos.get('lineas'):
            return _('sin líneas con monto')
        if (datos.get('total') or 0) <= 0:
            return _('total en cero')
        receptor = datos.get('receptor')
        if receptor and not receptor.get('nombre'):
            return _('el cliente no tiene nombre')
        if receptor and not receptor.get('direccion'):
            return _('el cliente no tiene dirección (el portal la exige con RUT)')
        for linea in datos['lineas']:
            if not linea.get('codigo'):
                return _('hay un producto sin código')
            if not linea.get('detalle'):
                return _('una línea no tiene detalle')
            if linea.get('descuento'):
                _pct, exacto = fmt.porcentaje_descuento(linea['precio'], linea['cantidad'],
                                                        linea['descuento'])
                if not exacto:
                    return _('el descuento no es un % exacto')
        if datos.get('tipo') == 'plan' and not datos.get('periodo_inicio'):
            return _('falta el período "1 mes … hasta …" en la línea del plan')
        if sum(linea.get('subtotal') or 0 for linea in datos['lineas']) != datos['total']:
            return _('las líneas no suman el total')
        return ''

    def _revalidar(self):
        """¿Sigue lista y con los mismos datos aprobados? Si no, sale de la cola."""
        self.ensure_one()
        move = self.move_id
        if not move or move.state != 'draft':
            self._cerrar('cancelada', _('El borrador ya no está en borrador (¿se publicó o se '
                                        'eliminó?).'))
            return False
        Fila = self.env['oulalab.boleta.pendiente'].sudo()
        try:
            vals = Fila._datos_borrador(move)
        except Exception as error:  # noqa: BLE001 - se informa en la emisión
            _logger.exception('Robot de boletas: no se pudo revisar %s', move.display_name)
            self._cerrar('error', _('No se pudo revisar el borrador: %s', error))
            return False
        if vals['estado'] != 'lista':
            self._cerrar('cancelada', _('Dejó de estar lista para emitir: %s',
                                        vals.get('pago') or vals['estado']))
            return False
        actuales = json.loads(self._json(Fila._datos_para_portal(vals, move)))
        if actuales != json.loads(self.datos or '{}'):
            self._cerrar('error', _('Los datos cambiaron desde la aprobación: revísalos y '
                                    'vuelve a aprobarla.'))
            return False
        return True

    def _cerrar(self, estado, mensaje):
        self.write({'estado': estado, 'mensaje': mensaje})
        self.message_post(body=mensaje, message_type='comment', subtype_xmlid='mail.mt_note')

    # ------------------------------------------------------------------
    # Botones
    # ------------------------------------------------------------------
    def action_cancelar(self):
        for emision in self:
            if emision.estado in ('en_proceso', 'emitida'):
                raise UserError(_('%s ya se está emitiendo o se emitió: no se puede cancelar.',
                                  emision.origen))
            if emision.estado != 'cancelada':
                emision._cerrar('cancelada', _('Cancelada por %s.', self.env.user.name))
        return True

    def action_volver_a_aprobar(self):
        """Nueva emisión con los datos actuales (después de un error o de revisar el portal)."""
        for emision in self:
            if emision.estado not in ('error', 'revisar', 'cancelada'):
                raise UserError(_('Solo se vuelve a aprobar una emisión con error, cancelada o '
                                  'revisada en el portal.'))
            if emision.estado == 'revisar':
                emision._cerrar('cancelada', _('%s revisó el portal: no se había emitido.',
                                               self.env.user.name))
            elif emision.estado == 'error':
                emision.write({'estado': 'cancelada'})
        Fila = self.env['oulalab.boleta.pendiente'].sudo()
        Fila._refrescar()
        filas = Fila.search([('move_id', 'in', self.move_id.ids)])
        creadas, omitidas = self._aprobar_filas(filas)
        if omitidas:
            raise UserError(_('No se pudo volver a aprobar: %s',
                              '; '.join(f'{o}: {m}' for o, m in omitidas)))
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    # ------------------------------------------------------------------
    # Resultado del robot
    # ------------------------------------------------------------------
    def _aplicar_resultado(self, resultado):
        self.ensure_one()
        Robot = self.env['oulalab.boleta.robot']
        estado = resultado.get('estado')
        mensaje = (resultado.get('mensaje') or '').strip()[:500]
        adjuntos = Robot._adjuntar(resultado.get('capturas'), self)
        ahora = _ahora()

        if estado == 'ensayada':
            if self.estado != 'aprobada':
                return False
            self.write({'estado': 'ensayada', 'ensayado_el': ahora,
                        'mensaje': mensaje or _('Ensayo OK: el formulario quedó listo para emitir.')})
            self.message_post(body=self.mensaje, attachment_ids=adjuntos.ids,
                              message_type='comment', subtype_xmlid='mail.mt_note')
            return True

        if estado == 'emitida':
            digitos = re.sub(r'\D', '', str(resultado.get('folio') or ''))
            if not digitos or int(digitos) <= 0:
                estado, mensaje = 'revisar', _('Se presionó Emitir pero no llegó el folio. %s',
                                               mensaje)
            else:
                folio = f'{int(digitos):06d}'
                self.write({'estado': 'emitida', 'folio': folio, 'emitido_el': ahora,
                            'mensaje': mensaje or _('Emitida con folio %s.', folio)})
                self.message_post(body=_('Emitida en el portal con folio %s.', folio),
                                  attachment_ids=adjuntos.ids,
                                  message_type='comment', subtype_xmlid='mail.mt_note')
                self._registrar_folio(folio, resultado.get('fecha'), resultado.get('capturas'))
                return True

        if estado not in ('error', 'revisar'):
            raise UserError(_('Resultado desconocido: %s', estado))
        # Un resultado atrasado no pisa una emitida, ni un error una cancelada (solo queda la nota).
        if self.estado == 'emitida' or (self.estado == 'cancelada' and estado == 'error'):
            self.message_post(body=_('Resultado atrasado del robot (%s): %s',
                                     dict(ESTADOS_EMISION)[estado], mensaje),
                              attachment_ids=adjuntos.ids,
                              message_type='comment', subtype_xmlid='mail.mt_note')
            return False
        self.write({'estado': estado, 'mensaje': mensaje or dict(ESTADOS_EMISION)[estado]})
        self.message_post(body=self.mensaje, attachment_ids=adjuntos.ids,
                          message_type='comment', subtype_xmlid='mail.mt_note')
        robot = Robot._robot()
        if estado == 'revisar' or robot.modo == 'emitir':
            robot._avisar(_('Boleta %s: %s', self.origen, dict(ESTADOS_EMISION)[estado]),
                          self.mensaje)
        return True

    def _registrar_folio(self, folio, fecha, capturas=None):
        """Escribe el folio en el borrador y lo publica con la fecha de emisión (lo mismo que
        se hace a mano). Si Odoo no deja publicarlo, el folio queda en el borrador ("Folio
        ingresado: falta publicar") y se explica en la emisión."""
        self.ensure_one()
        move = self.move_id
        if not move:
            self.message_post(body=_('Sin borrador en Odoo: registra el folio %s a mano.', folio))
            return False
        if move.state != 'draft':
            self.message_post(body=_('El borrador ya no está en borrador: no se tocó.'))
            return False
        actual = re.sub(r'\D', '', move.l10n_latam_document_number or '')
        if actual and int(actual) != int(folio):
            self.message_post(body=_('El borrador ya tenía el folio %s: no se cambió. Revisa.',
                                     move.l10n_latam_document_number))
            return False
        vals = {'l10n_latam_document_number': folio}
        try:
            fecha_emision = fields.Date.to_date(fecha) if fecha else None
        except ValueError:
            fecha_emision = None
        if fecha_emision:
            vals['invoice_date'] = fecha_emision
        try:
            with self.env.cr.savepoint():
                move.write(vals)
                move.action_post()
        except Exception as error:  # noqa: BLE001 - se informa y queda el folio
            _logger.warning('Robot de boletas: no se pudo publicar %s: %s', move.display_name, error)
            try:
                with self.env.cr.savepoint():
                    move.write({'l10n_latam_document_number': folio})
                detalle = _('Folio %(f)s escrito en el borrador, pero Odoo no dejó publicarlo: '
                            '%(e)s', f=folio, e=error)
            except Exception as error2:  # noqa: BLE001 - la emisión ya ocurrió: no se revierte
                detalle = _('Odoo no dejó escribir el folio %(f)s en el borrador (%(e)s): '
                            'ingrésalo a mano.', f=folio, e=error2)
            self.message_post(body=detalle, message_type='comment', subtype_xmlid='mail.mt_note')
            self.env['oulalab.boleta.robot']._robot()._avisar(
                _('Boleta %s emitida: falta registrarla en Odoo', self.origen), detalle)
            return False
        adjuntos = self.env['oulalab.boleta.robot']._adjuntar(capturas, move)
        move.message_post(
            body=_('Boleta emitida por el robot en el portal de Mercado Pago: folio %s.', folio),
            attachment_ids=adjuntos.ids, message_type='comment', subtype_xmlid='mail.mt_note')
        return True

    @api.model
    def _vigilar(self):
        """Publicadas a mano mientras estaban en la cola, y "Emitiendo" sin resultado."""
        publicadas = self.search([
            ('estado', 'in', ('aprobada', 'ensayada', 'en_proceso', 'revisar', 'error')),
            ('move_id.state', '=', 'posted'),
        ])
        for emision in publicadas:
            if emision.estado in ('en_proceso', 'revisar'):
                emision.write({'estado': 'emitida',
                               'folio': emision.move_id.l10n_latam_document_number or emision.folio})
                emision.message_post(body=_('Publicada en Odoo con folio %s.', emision.folio))
            else:
                emision._cerrar('cancelada', _('Se publicó en Odoo sin el robot.'))
        limite = _ahora() - timedelta(minutes=MINUTOS_SIN_RESULTADO)
        colgadas = self.search([('estado', '=', 'en_proceso'), ('tomado_el', '<', limite)])
        robot = self.env['oulalab.boleta.robot']._robot()
        for emision in colgadas:
            emision._cerrar('revisar', _('El robot no informó el resultado: revisa en el portal '
                                         'si se emitió antes de volver a aprobarla.'))
            robot._avisar(_('Boleta %s: revisar en el portal', emision.origen), emision.mensaje)
