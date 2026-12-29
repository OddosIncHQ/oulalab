# -*- coding: utf-8 -*-
"""Emisión de boletas en el portal de Mercado Pago: aprobación en Odoo y API para emitir.

Hay dos formas de emitir lo aprobado, según el modo del robot:

* Asistido (la que se usa): el asistente del iPad (scripts/boletas_mp_robot/ipad, un userscript
  de Safari) llena el formulario del portal con la sesión de la persona, que presiona Emitir; el
  folio vuelve a Odoo. Usa los métodos asistente_* por la API JSON-2 con la API Key de un usuario
  de Contabilidad. Mercado Pago no acepta iniciar sesión desde servidores en la nube, así que
  el robot de una VM quedó para pruebas.
* Ensayo / Emitir: el robot de una VM (scripts/boletas_mp_robot) hace todo solo, con los métodos
  robot_*.

En ambos casos:

1. En "Boletas por emitir" se aprueba una boleta "Lista para emitir" que tiene borrador: queda
   una emisión con la foto de los datos aprobados (oulalab.boleta.emision).
2. Antes de trabajarla se revisa contra la lista: si dejó de estar lista o sus datos cambiaron,
   no sale.
3. Se marca "Emitiendo" antes de llenar (asistente) o de presionar Emitir (robot). Una emisión
   que queda a medias nunca se reintenta sola: pasa a "Revisar en el portal".
4. Con el folio, este se escribe en el borrador y se publica con la fecha de emisión, como se
   hace a mano.
"""
import base64
import binascii
import hashlib
import io
import json
import logging
import re
from datetime import timedelta

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.pdf import PdfReader

from . import boleta_formato as fmt
from . import pdf_texto

_logger = logging.getLogger(__name__)

MODOS = [
    ('asistido', 'Asistido: el iPad llena el formulario y tú emites'),
    ('pausado', 'Pausado'),
    ('ensayo', 'Robot en una VM, ensayo: llena y previsualiza, no emite'),
    ('emitir', 'Robot en una VM: emite las aprobadas'),
]
MODOS_ROBOT = ('ensayo', 'emitir')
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


def _miles(numero):
    """149000 -> '149.000', como lo muestra el portal."""
    try:
        return f'{int(numero):,}'.replace(',', '.')
    except (TypeError, ValueError):
        return '?'


class OulalabBoletaRobot(models.Model):
    _name = 'oulalab.boleta.robot'
    _description = 'Robot del portal de boletas de Mercado Pago'
    _inherit = ['mail.thread']

    name = fields.Char(required=True, default='Robot de boletas MP')
    modo = fields.Selection(
        MODOS, required=True, default='asistido', tracking=True,
        help='Asistido: las aprobadas aparecen en el panel de OulaLab del portal de boletas, en '
             'Safari del iPad; el panel llena el formulario, tú presionas Emitir y el folio vuelve '
             'a Odoo. Pausado: no se emite nada. Ensayo y Emitir son para el robot de una VM.')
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
        # En modo asistido (o pausado) el robot de la VM no trabaja: emite el iPad.
        activo = robot.modo in MODOS_ROBOT and robot.estado != 'login'
        if activo:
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
            'reconocer': bool(robot.pedir_reconocimiento) and activo,
            'chequear_sesion': activo and (not vence or vence <= ahora),
            'emisor': robot._emisor(),
            'tareas': tareas,
        }

    def _emisor(self):
        self.ensure_one()
        return {
            'email': (self.emisor_email or '').strip(),
            'telefono': (self.emisor_telefono or '').strip(),
            'giro': (self.emisor_giro or '').strip(),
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
        modo_robot = self._robot().modo
        if modo == 'ensayo':
            return modo_robot == 'ensayo' and emision.estado == 'aprobada'
        if modo != 'emitir' or modo_robot != 'emitir':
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

    # ------------------------------------------------------------------
    # API del asistente del iPad (JSON-2: /json/2/oulalab.boleta.robot/<método>)
    # ------------------------------------------------------------------
    @api.model
    def _asistente_robot(self):
        """El robot en modo asistido (si no, un error claro: así el iPad y un robot de VM nunca
        trabajan las mismas boletas)."""
        self._comprobar_acceso()
        robot = self._robot()
        if robot.modo != 'asistido':
            raise UserError(_(
                'El robot de boletas está en modo "%s". Para usar el asistente del iPad, cámbialo a '
                '"Asistido" en Contabilidad → Clientes → Robot de boletas MP.', dict(MODOS)[robot.modo]))
        robot.write({'ultimo_contacto': _ahora(), 'aviso_sin_contacto': False,
                     'usuario_robot_id': self.env.user.id})
        return robot

    @api.model
    def _emision_bloqueada(self, emision_id):
        emision = self.env['oulalab.boleta.emision'].sudo().browse(int(emision_id)).exists()
        if emision:
            self.env.cr.execute('SELECT id FROM oulalab_boleta_emision WHERE id = %s FOR UPDATE',
                                [emision.id])
            emision.invalidate_recordset()
        return emision

    @api.model
    def asistente_pendientes(self):
        """Lo que el panel del iPad muestra: las aprobadas (revisadas contra "Boletas por
        emitir") y las que quedaron a medias, con los datos para el portal y los del emisor."""
        robot = self._asistente_robot()
        Emision = self.env['oulalab.boleta.emision'].sudo()
        Emision._vigilar()
        boletas = []
        for emision in Emision.search([('estado', 'in', ACTIVAS)], order='aprobado_el, id'):
            if emision.estado == 'en_proceso' or emision._revalidar():
                boletas.append(emision._para_asistente())
        return {'usuario': self.env.user.name, 'emisor': robot._emisor(), 'boletas': boletas}

    @api.model
    def asistente_tomar(self, emision_id):
        """Antes de llenar el formulario: marca la emisión "Emitiendo" (si ya lo estaba, la
        retoma). Devuelve {'ok', 'motivo', 'boleta', 'emisor'}."""
        robot = self._asistente_robot()
        emision = self._emision_bloqueada(emision_id)
        no = {'ok': False, 'boleta': None, 'emisor': None}
        if not emision:
            return dict(no, motivo=_('La emisión ya no existe en Odoo.'))
        if emision.estado not in ACTIVAS:
            return dict(no, motivo=_('Está "%(e)s": no se puede emitir. %(m)s',
                                     e=dict(ESTADOS_EMISION)[emision.estado], m=emision.mensaje or ''))
        if emision.estado != 'en_proceso' and not emision._revalidar():
            return dict(no, motivo=emision.mensaje)
        emision.write({'estado': 'en_proceso', 'tomado_el': _ahora(),
                       'mensaje': _('Llenando el formulario en el iPad…')})
        return {'ok': True, 'motivo': '', 'boleta': emision._para_asistente(),
                'emisor': robot._emisor()}

    @api.model
    def asistente_soltar(self, emision_id, motivo=''):
        """La persona no la emitió (o el formulario no se pudo llenar): vuelve a la cola."""
        self._asistente_robot()
        emision = self._emision_bloqueada(emision_id)
        if not emision or emision.estado != 'en_proceso':
            return False
        texto = _('Devuelta a la cola desde el iPad: no se emitió.')
        if motivo:
            texto = f'{texto} {str(motivo)[:300]}'
        emision.write({'estado': 'aprobada', 'tomado_el': False, 'mensaje': texto})
        emision.message_post(body=texto, message_type='comment', subtype_xmlid='mail.mt_note')
        return True

    @api.model
    def asistente_folio(self, emision_id, folio, archivo=None):
        """La persona emitió en el portal y registra el folio a mano: se escribe en el borrador y
        este se publica con la fecha de emisión. Si el panel manda también la boleta de la
        ventana del portal (archivo: {'nombre', 'mimetype', 'datos' en base64}) y en ella se lee
        ese folio, la fecha sale de la boleta y su PDF queda adjunto; si dice otro folio, no se
        registra. Devuelve {'ok', 'folio', 'publicada', 'boleta', 'mensaje', 'pdf'}."""
        self._asistente_robot()
        emision = self._emision_bloqueada(emision_id)
        if not emision:
            raise UserError(_('La emisión %s ya no existe en Odoo.', emision_id))
        digitos = re.sub(r'\D', '', str(folio or ''))
        if not digitos or int(digitos) <= 0:
            raise UserError(_('El folio "%s" no es válido.', folio))
        pdf, lectura, _problema = self._leer_archivo(archivo) if archivo else (None, {}, '')
        fecha, nota = None, ''
        if pdf and lectura.get('folio'):
            if lectura['folio'] != int(digitos):
                raise UserError(_('La boleta de la ventana del portal es la N° %(p)s, no la '
                                  '%(f)s: revisa el número.', p=lectura['folio'],
                                  f=int(digitos)))
            fecha = lectura.get('fecha')
            diferencia = emision._problema_dte(lectura, revisar_fecha=False)
            if diferencia:
                # Es la boleta que se emitió con ese folio: se registra igual, con un aviso.
                nota = _('Ojo, la boleta del portal no calza con el borrador: %s', diferencia)
        else:
            pdf = None  # sin el folio a la vista no se sabe de qué boleta es: no se adjunta
        return self._registrar_asistente(emision, int(digitos), fecha=fecha, pdf=pdf, nota=nota)

    @api.model
    def asistente_dte(self, emision_id, archivo=None, texto=''):
        """Después de Emitir, el panel manda la boleta que el portal muestra en la ventana
        "Visualización del DTE": su PDF o, si la muestra como página, su texto. Odoo lee el
        folio, la fecha, los RUT y el total; si calzan con la emisión (y la fecha es de hoy o de
        anoche), registra el folio, publica la boleta con esa fecha y le adjunta el PDF.
        Devuelve lo mismo que asistente_folio o {'ok': False, 'motivo', 'folio', 'sugerido',
        'vista_previa'}: la vista previa ("N° 0") no es la boleta emitida, el panel sigue
        esperando; con otro motivo, la persona revisa y registra a mano."""
        self._asistente_robot()
        emision = self._emision_bloqueada(emision_id)
        if not emision:
            raise UserError(_('La emisión %s ya no existe en Odoo.', emision_id))
        if archivo:
            pdf, lectura, problema = self._leer_archivo(archivo)
        else:
            pdf, lectura, problema = None, fmt.leer_dte(texto), ''
        folio = lectura.get('folio')

        def no(motivo):
            # Sin folio leído se sugiere el siguiente al último publicado (la persona lo compara).
            ultimo = 0 if folio else emision._ultimo_folio()
            sugerido = folio or (ultimo + 1 if ultimo else '')
            return {'ok': False, 'motivo': motivo, 'vista_previa': folio == 0,
                    'folio': str(folio or ''), 'sugerido': str(sugerido)}

        if problema:
            return no(problema)
        if folio == 0:
            return no(_('La ventana muestra la vista previa (N° 0).'))
        problema = emision._problema_dte(lectura)
        if problema:
            return no(problema)
        try:
            return self._registrar_asistente(emision, folio, fecha=lectura.get('fecha'), pdf=pdf)
        except UserError as error:
            return no(error.args[0] if error.args else str(error))

    @api.model
    def asistente_adjuntar_pdf(self, archivo):
        """La ventana del portal muestra una boleta ya publicada en Odoo (por ejemplo, abierta
        desde Reportes): su PDF se adjunta a esa boleta si el folio, el emisor, el receptor, el
        total y la fecha calzan y si no lo tenía. Devuelve {'ok', 'boleta', 'nuevo', 'motivo'}."""
        self._asistente_robot()
        pdf, lectura, problema = self._leer_archivo(archivo)
        no = {'ok': False, 'boleta': '', 'nuevo': False}
        if problema:
            return dict(no, motivo=problema)
        if not lectura.get('folio'):
            return dict(no, motivo=_('No se pudo leer el folio de la boleta.'))
        Emision = self.env['oulalab.boleta.emision']
        move = Emision._boleta_publicada(lectura)
        if not move:
            return dict(no, motivo=_('Odoo no tiene publicada la boleta N° %s.', lectura['folio']))
        receptor = fmt.formato_rut(move.partner_id.vat) if lectura.get('rut_receptor') else ''
        problema = Emision._problema_lectura(
            lectura, tipo=move.l10n_latam_document_type_id.code,
            rut_emisor=fmt.formato_rut(move.company_id.vat), total=round(move.amount_total),
            rut_receptor=receptor, fechas=(move.invoice_date,) if move.invoice_date else None,
            nombre=move.name)
        if problema:
            return dict(no, boleta=move.name, motivo=problema)
        adjunto = Emision._adjuntar_pdf_boleta(pdf, move, f'{lectura["folio"]:06d}')
        if adjunto:
            move.message_post(
                body=_('Copia en PDF de la boleta, tomada del portal de Mercado Pago.'),
                attachment_ids=adjunto.ids, message_type='comment', subtype_xmlid='mail.mt_note')
        return {'ok': True, 'boleta': move.name, 'nuevo': bool(adjunto), 'motivo': ''}

    @api.model
    def _leer_archivo(self, archivo):
        """(bytes del PDF, lectura de la boleta, problema) del archivo que manda el panel."""
        vacio = fmt.leer_dte('')
        datos = (archivo or {}).get('datos') or ''
        if not datos:
            return None, vacio, _('El panel no mandó la boleta.')
        if len(datos) > MAX_ADJUNTO:
            return None, vacio, _('La boleta del portal pesa demasiado para adjuntarla.')
        try:
            crudo = base64.b64decode(datos, validate=True)
        except (binascii.Error, ValueError):
            return None, vacio, _('La boleta del portal llegó dañada.')
        if not crudo.startswith(b'%PDF-'):
            return None, vacio, _('La ventana del portal no muestra un PDF.')
        texto, lector = self._leer_texto_pdf(crudo)
        lectura = fmt.leer_dte(texto)
        lectura.update(lector=lector, letras=len(texto))
        return crudo, lectura, ''

    @api.model
    def _texto_pdf(self, crudo):
        """Texto de las primeras páginas de un PDF ('' si no se puede leer)."""
        return self._leer_texto_pdf(crudo)[0]

    @api.model
    def _leer_texto_pdf(self, crudo):
        """(texto, lector) de las primeras páginas de un PDF. Primero con la librería de PDF de
        Odoo; si en ese texto no aparece la boleta, con el lector propio (pdf_texto), que lee las
        fuentes Type0 del portal aunque Odoo tenga PyPDF2 1.26, que las devuelve vacías.
        lector: 'libreria', 'propio' o '' si ninguno encontró la boleta."""
        try:
            paginas = list(PdfReader(io.BytesIO(crudo), strict=False).pages)[:3]
        except Exception as error:  # noqa: BLE001 - si no se lee, la persona registra a mano
            _logger.info('Robot de boletas: no se pudo abrir el PDF del portal: %s', error)
            return '', ''
        partes = []
        for pagina in paginas:
            extraer = getattr(pagina, 'extract_text', None) or getattr(pagina, 'extractText', None)
            try:
                partes.append((extraer() if extraer else '') or '')
            except Exception as error:  # noqa: BLE001 - se intenta con el lector propio
                _logger.info('Robot de boletas: la librería no leyó el PDF del portal: %s', error)
        texto = '\n'.join(partes)
        if fmt.DTE_DOCUMENTO_RE.search(texto):
            return texto, 'libreria'
        try:
            propio = '\n'.join(pdf_texto.texto_pagina(pagina) for pagina in paginas)
        except Exception as error:  # noqa: BLE001 - si no se lee, la persona registra a mano
            _logger.info('Robot de boletas: el lector propio no leyó el PDF del portal: %s', error)
            propio = ''
        if fmt.DTE_DOCUMENTO_RE.search(propio):
            return propio, 'propio'
        return texto or propio, ''

    @api.model
    def asistente_probar_pdf(self, archivo):
        """Prueba de lectura que no registra nada: qué lee Odoo en la boleta que muestra la
        ventana del portal (la vista previa, antes de emitir). ok si lee el folio (0 en la vista
        previa), el emisor y el total. Devuelve {'ok', 'motivo', 'folio', 'fecha', 'total',
        'emisor', 'receptor', 'letras', 'lector'}, sin RUT ni nombres."""
        self._asistente_robot()
        pdf, lectura, problema = self._leer_archivo(archivo)
        ok = bool(pdf) and lectura.get('folio') is not None and bool(lectura.get('rut_emisor')) \
            and lectura.get('total') is not None
        if not problema and not ok:
            problema = _('Odoo no encontró el folio, el emisor o el total en el PDF.')
        return {
            'ok': ok, 'motivo': problema, 'folio': lectura.get('folio'),
            'fecha': fields.Date.to_string(lectura['fecha']) if lectura.get('fecha') else '',
            'total': lectura.get('total'), 'emisor': bool(lectura.get('rut_emisor')),
            'receptor': bool(lectura.get('rut_receptor')), 'letras': lectura.get('letras', 0),
            'lector': lectura.get('lector', ''),
        }

    @api.model
    def _registrar_asistente(self, emision, folio, fecha=None, pdf=None, nota=''):
        """Folio emitido desde el iPad: se escribe en el borrador y este se publica con la fecha
        de emisión (la de la boleta del portal o, si no se leyó, la de hoy en Chile)."""
        nuevo = f'{int(folio):06d}'
        if emision.estado == 'emitida':
            if emision.folio != nuevo:
                raise UserError(_('%(o)s ya quedó emitida con el folio %(f)s.', o=emision.origen,
                                  f=emision.folio))
            # Doble toque o doble envío: ya quedó registrada; a lo más falta el PDF.
            adjunto = pdf and emision.move_id and emision._adjuntar_pdf_boleta(
                pdf, emision.move_id, nuevo)
            if adjunto:
                emision.move_id.message_post(
                    body=_('Copia en PDF de la boleta, tomada del portal de Mercado Pago.'),
                    attachment_ids=adjunto.ids, message_type='comment',
                    subtype_xmlid='mail.mt_note')
            return dict(emision._resultado_asistente(), pdf=bool(pdf and emision.move_id))
        if emision.estado not in ('en_proceso', 'revisar'):
            raise UserError(_('%(o)s está "%(e)s": no se le registra un folio.', o=emision.origen,
                              e=dict(ESTADOS_EMISION)[emision.estado]))
        move = emision.move_id
        prefijo = move.l10n_latam_document_type_id.doc_code_prefix if move else ''
        if prefijo:
            # El número del documento no se guarda aparte: va en el nombre ("BEL 017046").
            otra = self.env['account.move'].sudo().search([
                ('id', '!=', move.id), ('state', '=', 'posted'),
                ('company_id', '=', move.company_id.id),
                ('l10n_latam_document_type_id', '=', move.l10n_latam_document_type_id.id),
                ('name', 'in', [f'{prefijo} {nuevo}', f'{prefijo} {int(folio)}']),
            ], limit=1)
            if otra:
                raise UserError(_('El folio %(f)s ya está en %(b)s: revisa el número.', f=nuevo,
                                  b=otra.name))
        hoy = fields.Date.context_today(self.with_context(tz='America/Santiago'))
        mensaje = _('Emitida desde el iPad con folio %s.', nuevo)
        emision._aplicar_resultado({
            'estado': 'emitida', 'folio': nuevo, 'fecha': fields.Date.to_string(fecha or hoy),
            'mensaje': f'{mensaje} {nota}' if nota else mensaje,
        }, pdf=pdf, nota=nota)
        return dict(emision._resultado_asistente(), pdf=bool(pdf and move))

    @api.model
    def _cron_vigilar(self):
        """Saca de "Emitiendo" lo que quedó a medias y avisa si el robot dejó de conectarse
        habiendo boletas aprobadas."""
        Emision = self.env['oulalab.boleta.emision'].sudo()
        Emision._vigilar()
        robot = self._robot()
        # En modo asistido nadie "se conecta" solo: las aprobadas esperan a que la persona
        # abra el portal en el iPad.
        if robot.modo not in MODOS_ROBOT or robot.aviso_sin_contacto:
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
        if self.env['oulalab.boleta.robot']._robot().modo == 'asistido':
            aviso = _('Aprobada: emítela desde el portal de boletas en el iPad (panel de OulaLab).')
        else:
            aviso = _('Aprobada: el robot la toma en su próximo ciclo.')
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
                'mensaje': aviso,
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
            if len(linea['codigo']) > fmt.LARGO_CODIGO:
                return _('el código %(c)s tiene más de %(n)s caracteres (el portal no lo acepta)',
                         c=linea['codigo'], n=fmt.LARGO_CODIGO)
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

    def _para_asistente(self):
        self.ensure_one()
        return {
            'id': self.id,
            'origen': self.origen or '',
            'cliente': self.partner_id.display_name or '',
            'total': self.total,
            'estado': self.estado,
            'mensaje': self.mensaje or '',
            'datos': json.loads(self.datos or '{}'),
        }

    def _resultado_asistente(self):
        self.ensure_one()
        move = self.move_id
        return {
            'ok': True,
            'folio': self.folio or '',
            'publicada': bool(move) and move.state == 'posted',
            'boleta': move.name if move else '',
            'mensaje': self.mensaje or '',
        }

    # ------------------------------------------------------------------
    # La boleta que muestra el portal (PDF de "Visualización del DTE")
    # ------------------------------------------------------------------
    @api.model
    def _problema_lectura(self, lectura, tipo, rut_emisor, total, rut_receptor='', fechas=None,
                          nombre=''):
        """Por qué la boleta leída del portal no es la esperada ('' si calza)."""
        if not lectura.get('folio'):
            return _('No se pudo leer el folio en la boleta del portal.')
        if bool(lectura.get('exenta')) != (tipo == '41'):
            return _('La ventana muestra otro tipo de boleta.')
        if not rut_emisor or lectura.get('rut_emisor') != rut_emisor:
            return _('La boleta del portal es de otro emisor.')
        if lectura.get('total') != total:
            return _('El total de la boleta del portal ($%(p)s) no es el de %(n)s ($%(o)s).',
                     p=_miles(lectura.get('total')), n=nombre, o=_miles(total))
        if rut_receptor and lectura.get('rut_receptor') != rut_receptor:
            return _('El RUT del receptor de la boleta del portal no es el de %s.', nombre)
        if fechas and lectura.get('fecha') and lectura['fecha'] not in fechas:
            return _('La boleta del portal tiene fecha %s.', lectura['fecha'].strftime('%d-%m-%Y'))
        return ''

    def _problema_dte(self, lectura, revisar_fecha=True):
        """¿La boleta que mostró el portal es la de esta emisión? Mismo emisor, receptor y total,
        y emitida hoy o anoche (hora de Chile). '' si calza."""
        self.ensure_one()
        move = self.move_id
        receptor = json.loads(self.datos or '{}').get('receptor') or {}
        hoy = fields.Date.context_today(self.with_context(tz='America/Santiago'))
        return self._problema_lectura(
            lectura, tipo=move.l10n_latam_document_type_id.code if move else '39',
            rut_emisor=fmt.formato_rut((move.company_id if move else self.env.company).vat),
            total=self.total, rut_receptor=fmt.formato_rut(receptor.get('rut')),
            fechas=(hoy, hoy - timedelta(days=1)) if revisar_fecha else None,
            nombre=self.origen or '')

    def _ultimo_folio(self):
        """Mayor folio publicado del tipo de documento y compañía de la emisión (0 si no hay)."""
        self.ensure_one()
        move = self.move_id
        prefijo = move.l10n_latam_document_type_id.doc_code_prefix if move else ''
        if not prefijo:
            return 0
        publicadas = self.env['account.move'].sudo().search_read([
            ('state', '=', 'posted'), ('company_id', '=', move.company_id.id),
            ('l10n_latam_document_type_id', '=', move.l10n_latam_document_type_id.id),
            ('name', '=like', f'{prefijo} %'),
        ], ['name'], order='name desc', limit=20)
        numeros = [int(d) for d in (re.sub(r'\D', '', p['name']) for p in publicadas) if d]
        return max(numeros, default=0)

    @api.model
    def _boleta_publicada(self, lectura):
        """La boleta publicada en Odoo con el folio, tipo y emisor de la lectura (o vacío)."""
        Move = self.env['account.move']
        codigo = '41' if lectura.get('exenta') else '39'
        tipo = self.env['l10n_latam.document.type'].sudo().search(
            [('code', '=', codigo), ('country_id.code', '=', 'CL')], limit=1)
        folio = lectura.get('folio')
        if not tipo.doc_code_prefix or not folio:
            return Move
        boletas = Move.sudo().search([
            ('state', '=', 'posted'), ('move_type', '=', 'out_invoice'),
            ('l10n_latam_document_type_id', '=', tipo.id),
            ('company_id', 'in', self.env.user.company_ids.ids),
            ('name', 'in', [f'{tipo.doc_code_prefix} {folio:06d}',
                            f'{tipo.doc_code_prefix} {folio}']),
        ])
        return boletas.filtered(
            lambda m: fmt.formato_rut(m.company_id.vat) == lectura.get('rut_emisor'))[:1]

    @api.model
    def _adjuntar_pdf_boleta(self, pdf, move, folio):
        """Adjunta a la boleta la copia en PDF del portal, una sola vez (vacío si ya estaba)."""
        Adjunto = self.env['ir.attachment'].sudo()
        if Adjunto.search_count([('res_model', '=', 'account.move'), ('res_id', '=', move.id),
                                 ('checksum', '=', hashlib.sha1(pdf).hexdigest())]):
            return Adjunto.browse()
        prefijo = move.l10n_latam_document_type_id.doc_code_prefix or 'BEL'
        return Adjunto.create({
            'name': f'{prefijo} {folio}.pdf', 'raw': pdf, 'mimetype': 'application/pdf',
            'res_model': 'account.move', 'res_id': move.id,
        })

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
    def _aplicar_resultado(self, resultado, pdf=None, nota=''):
        """Resultado del robot o del iPad. pdf: la copia de la boleta del portal (bytes), que
        queda adjunta en la boleta; nota: aviso que se agrega en su chatter."""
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
                self._registrar_folio(folio, resultado.get('fecha'), resultado.get('capturas'),
                                      pdf=pdf, nota=nota)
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

    def _registrar_folio(self, folio, fecha, capturas=None, pdf=None, nota=''):
        """Escribe el folio en el borrador y lo publica con la fecha de emisión (lo mismo que
        se hace a mano). Si Odoo no deja publicarlo, el folio queda en el borrador ("Folio
        ingresado: falta publicar") y se explica en la emisión. El PDF del portal queda adjunto
        en la boleta en ambos casos."""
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
        adjunto_pdf = self._adjuntar_pdf_boleta(pdf, move, folio) if pdf else \
            self.env['ir.attachment']
        con_pdf = ''
        if adjunto_pdf:
            con_pdf = ' ' + _('Se adjunta la copia en PDF que mostró el portal.')
        con_nota = f' {nota}' if nota else ''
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
            if adjunto_pdf or nota:
                move.message_post(body=f'{detalle}{con_pdf}{con_nota}',
                                  attachment_ids=adjunto_pdf.ids, message_type='comment',
                                  subtype_xmlid='mail.mt_note')
            self.env['oulalab.boleta.robot']._robot()._avisar(
                _('Boleta %s emitida: falta registrarla en Odoo', self.origen), detalle)
            return False
        con_pago = self._asociar_pago(move)
        adjuntos = self.env['oulalab.boleta.robot']._adjuntar(capturas, move) | adjunto_pdf
        cuerpo = _('Boleta emitida en el portal de Mercado Pago: folio %s.', folio)
        move.message_post(
            body=f'{cuerpo}{con_pdf}{con_nota}{con_pago}',
            attachment_ids=adjuntos.ids, message_type='comment', subtype_xmlid='mail.mt_note')
        return True

    @api.model
    def _asociar_pago(self, move):
        """Concilia la boleta recién publicada con el pago sin asociar que le corresponde ("un
        pago por período, en orden"; en Book The Look, el cobro de su reserva por referencia),
        para no tener que confirmarla y devolverla a borrador solo para asociar el pago.
        Devuelve el texto para el chatter ('' si no había pago)."""
        if move.payment_state in ('paid', 'in_payment', 'reversed'):
            return ''
        Fila = self.env['oulalab.boleta.pendiente']
        pago = Fila._pago_para_boleta(move)
        if not pago:
            return ''
        descripcion = Fila._describir_pagos(pago)
        try:
            with self.env.cr.savepoint():
                # Lo mismo que "Agregar" en los pagos pendientes de la factura.
                for linea in pago:
                    move.js_assign_outstanding_line(linea.id)
        except Exception as error:  # noqa: BLE001 - la boleta ya quedó publicada con su folio
            _logger.warning('Robot de boletas: no se pudo asociar el pago de %s: %s',
                            move.display_name, error)
            return ' ' + _('No se pudo asociar el pago %(p)s: %(e)s', p=descripcion, e=error)
        return ' ' + _('Pago asociado: %s.', descripcion)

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
        if robot.modo == 'asistido':
            texto = _('Se empezó a llenar en el iPad hace más de %s minutos y no se registró el '
                      'folio. Revisa en el portal (Reportes) si se emitió: si se emitió, registra '
                      'el folio desde el panel del iPad; si no, vuelve a aprobarla.',
                      MINUTOS_SIN_RESULTADO)
        else:
            texto = _('El robot no informó el resultado: revisa en el portal si se emitió antes '
                      'de volver a aprobarla.')
        for emision in colgadas:
            emision._cerrar('revisar', texto)
            robot._avisar(_('Boleta %s: revisar en el portal', emision.origen), emision.mensaje)
