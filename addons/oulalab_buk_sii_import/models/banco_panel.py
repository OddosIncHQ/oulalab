"""Movimientos del Banco de Chile desde el panel del navegador (Banconexión 2.0).

El banco no tiene API para OulaLab y su clave no se guarda en ninguna parte: la persona entra
al portal con su clave y su verificación, abre "Movimientos de cuentas" y el panel de OulaLab
(scripts/banco_chile) le manda a Odoo las filas que ve en la tabla. Odoo crea en el diario de
esa cuenta solo los movimientos que faltan y compara su saldo con el del banco.

Cada línea lleva unique_import_id '<código del diario>-<AAAAMMDD>-<N° documento>' (el esquema
que ya usaban las cartolas cargadas antes) o, sin documento, '<código>-<AAAAMMDD>-H<hash>'.
Además, si Odoo ya tiene en esa fecha tantas líneas del mismo monto como trae el banco, no crea
otra: las líneas cargadas a mano no tienen unique_import_id.
"""
import hashlib
import json
import logging
import re
from collections import Counter
from datetime import date, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

_logger = logging.getLogger(__name__)

MAX_MOVIMIENTOS = 2000
MAX_DIAGNOSTICO = 400 * 1024  # bytes del JSON


def _digitos(texto):
    return re.sub(r'\D', '', texto or '').lstrip('0')


class BancoPanel(models.AbstractModel):
    _name = 'oulalab.banco.panel'
    _description = 'Movimientos bancarios desde el panel del navegador'

    # ------------------------------------------------------------------
    # Acceso y diarios
    # ------------------------------------------------------------------
    @api.model
    def _comprobar_acceso(self):
        """Solo quien puede crear líneas de cartola en Odoo (sin sudo: valen sus permisos)."""
        self.env['account.bank.statement.line'].check_access('create')

    @api.model
    def _diarios_banco(self):
        return self.env['account.journal'].search([
            ('type', '=', 'bank'), ('company_id', 'in', self.env.user.company_ids.ids)])

    @api.model
    def _numero_diario(self, diario):
        return _digitos(diario.bank_account_id.acc_number) or _digitos(diario.name)

    @api.model
    def _diario_de_cuenta(self, cuenta, moneda=''):
        """Diario bancario de la cuenta que muestra el portal (por sus dígitos; con la cuenta
        enmascarada, por los últimos dígitos si coinciden con un solo diario)."""
        buscada = _digitos(cuenta)
        if len(buscada) < 6:
            return self.env['account.journal']
        diarios = self._diarios_banco()
        iguales = diarios.filtered(lambda d: self._numero_diario(d) == buscada)
        if not iguales:
            iguales = diarios.filtered(lambda d: self._numero_diario(d).endswith(buscada))
        if len(iguales) > 1 and moneda:
            por_moneda = iguales.filtered(
                lambda d: (d.currency_id or d.company_id.currency_id).name == moneda.upper())
            iguales = por_moneda or iguales
        return iguales if len(iguales) == 1 else self.env['account.journal']

    @api.model
    def _saldo_odoo(self, diario, hasta):
        """Suma de las líneas de cartola del diario hasta la fecha (el diario parte de cero)."""
        grupos = self.env['account.bank.statement.line']._read_group(
            [('journal_id', '=', diario.id), ('date', '<=', hasta), ('state', '!=', 'cancel')],
            aggregates=['amount:sum'])
        return grupos[0][0] if grupos else 0.0

    # ------------------------------------------------------------------
    # Panel
    # ------------------------------------------------------------------
    @api.model
    def panel_cuentas(self):
        """Cuentas bancarias que el panel puede cargar, con su última fecha y saldo en Odoo."""
        self._comprobar_acceso()
        cuentas = []
        Linea = self.env['account.bank.statement.line']
        for diario in self._diarios_banco():
            if not self._numero_diario(diario):
                continue
            ultima = Linea.search([('journal_id', '=', diario.id)], order='date desc', limit=1)
            moneda = diario.currency_id or diario.company_id.currency_id
            cuentas.append({
                'cuenta': diario.bank_account_id.acc_number or diario.name, 'diario': diario.name,
                'codigo': diario.code, 'moneda': moneda.name,
                'ultimo': fields.Date.to_string(ultima.date) if ultima else '',
                'saldo': self._saldo_odoo(diario, ultima.date) if ultima else 0.0,
            })
        return cuentas

    @api.model
    def _limpiar(self, diario, movimientos):
        """Filas válidas del banco: {'fecha', 'monto', 'ref', 'uid', 'saldo'} en el orden de la
        tabla. Se omiten las que no traen fecha o monto, o vienen con fecha futura."""
        moneda = diario.currency_id or diario.company_id.currency_id
        manana = fields.Date.context_today(self) + timedelta(days=1)
        filas, vistos = [], Counter()
        for mov in movimientos[:MAX_MOVIMIENTOS]:
            if not isinstance(mov, dict):
                continue
            try:
                fecha = date.fromisoformat(str(mov.get('fecha') or '')[:10])
                cargo = abs(float(mov.get('cargo') or 0))
                abono = abs(float(mov.get('abono') or 0))
                saldo = mov.get('saldo')
                saldo = float(saldo) if saldo not in (None, '') else None
            except (TypeError, ValueError):
                continue
            monto = moneda.round(abono - cargo)
            if fecha > manana or moneda.is_zero(monto):
                continue
            descripcion = re.sub(r'\s+', ' ', str(mov.get('descripcion') or '')).strip()[:200]
            documento = re.sub(r'[^0-9A-Za-z]', '', str(mov.get('documento') or ''))[:40]
            if not documento.strip('0'):
                documento = ''
            ref = descripcion or _('Movimiento Banco de Chile')
            if documento:
                uid = f'{diario.code}-{fecha:%Y%m%d}-{documento}'
            else:
                huella = f'{descripcion}|{monto}|{saldo if saldo is not None else ""}'
                hash_ = hashlib.sha1(huella.encode()).hexdigest()[:10]
                uid = f'{diario.code}-{fecha:%Y%m%d}-H{hash_}'
            vistos[uid] += 1
            if vistos[uid] > 1:  # dos filas iguales en la tabla: cada una es un movimiento
                uid = f'{uid}-{vistos[uid]}'
            filas.append({'fecha': fecha, 'monto': monto, 'ref': ref, 'uid': uid, 'saldo': saldo})
        return filas

    @api.model
    def _saldo_banco(self, filas):
        """(fecha, saldo) del último movimiento del banco: la tabla viene de la más reciente a la
        más antigua o al revés; en la fecha más reciente vale la fila de ese extremo."""
        con_saldo = [f for f in filas if f['saldo'] is not None]
        if not con_saldo:
            return None, None
        ultima_fecha = max(f['fecha'] for f in con_saldo)
        del_dia = [f for f in con_saldo if f['fecha'] == ultima_fecha]
        mas_reciente_primero = filas[0]['fecha'] >= filas[-1]['fecha']
        fila = del_dia[0] if mas_reciente_primero else del_dia[-1]
        return ultima_fecha, fila['saldo']

    @api.model
    def panel_importar(self, cuenta, movimientos, moneda=''):
        """Crea en el diario de la cuenta los movimientos que faltan y compara el saldo.
        movimientos: [{'fecha': 'AAAA-MM-DD', 'descripcion', 'documento', 'cargo', 'abono',
        'saldo'}] en el orden de la tabla del banco. Devuelve {'ok', 'mensaje', 'diario',
        'nuevos', 'repetidos', 'errores', 'desde', 'hasta', 'fecha_saldo', 'saldo_banco',
        'saldo_odoo', 'calza'}."""
        self._comprobar_acceso()
        diario = self._diario_de_cuenta(cuenta, moneda)
        if not diario:
            return {'ok': False, 'mensaje': _(
                'Odoo no tiene un diario bancario para la cuenta %s.', cuenta or '?')}
        filas = self._limpiar(diario, movimientos or [])
        if not filas:
            return {'ok': False, 'diario': diario.name,
                    'mensaje': _('La tabla no trae movimientos con fecha y monto.')}
        Linea = self.env['account.bank.statement.line']
        con_uid = 'unique_import_id' in Linea._fields
        moneda_diario = diario.currency_id or diario.company_id.currency_id
        existentes = Linea.search([('journal_id', '=', diario.id),
                                   ('date', 'in', sorted({f['fecha'] for f in filas}))])
        entrantes = {f['uid'] for f in filas}
        ya_estan = set(existentes.mapped('unique_import_id')) if con_uid else set()
        libres = Counter()
        for linea in existentes:
            if con_uid and linea.unique_import_id in entrantes:
                continue  # la misma fila del banco: se reconoce por su unique_import_id
            libres[(linea.date, moneda_diario.round(linea.amount))] += 1
        nuevas, repetidos = [], 0
        for fila in filas:
            if con_uid and fila['uid'] in ya_estan:
                repetidos += 1
                continue
            clave = (fila['fecha'], fila['monto'])
            if libres[clave]:  # cargada antes por otra vía (a mano, otro archivo)
                libres[clave] -= 1
                repetidos += 1
                continue
            nuevas.append(fila)
        creadas, errores = Linea.browse(), []
        for fila in sorted(nuevas, key=lambda f: f['fecha']):
            vals = {'journal_id': diario.id, 'date': fila['fecha'], 'payment_ref': fila['ref'],
                    'amount': fila['monto']}
            if con_uid:
                vals['unique_import_id'] = fila['uid']
            try:
                with self.env.cr.savepoint():
                    creadas |= Linea.create(vals)
            except (UserError, ValidationError) as error:
                errores.append(f"{fila['fecha']:%d-%m-%Y} {fila['ref'][:40]}: "
                               f"{error.args[0] if error.args else error}")
        fecha_saldo, saldo_banco = self._saldo_banco(filas)
        saldo_odoo = self._saldo_odoo(diario, fecha_saldo) if fecha_saldo else None
        calza = None
        if saldo_banco is not None:
            calza = moneda_diario.is_zero(saldo_odoo - saldo_banco)
        if creadas:
            diario.message_post(body=_(
                'Panel del Banco de Chile: %(n)s movimiento(s) nuevo(s) del %(d)s al %(h)s.',
                n=len(creadas), d=min(creadas.mapped('date')).strftime('%d-%m-%Y'),
                h=max(creadas.mapped('date')).strftime('%d-%m-%Y')))
        return {
            'ok': not errores, 'diario': diario.name, 'nuevos': len(creadas),
            'repetidos': repetidos, 'errores': errores[:10],
            'desde': fields.Date.to_string(min(f['fecha'] for f in filas)),
            'hasta': fields.Date.to_string(max(f['fecha'] for f in filas)),
            'fecha_saldo': fields.Date.to_string(fecha_saldo) if fecha_saldo else '',
            'saldo_banco': saldo_banco, 'saldo_odoo': saldo_odoo, 'calza': calza,
            'mensaje': '',
        }

    @api.model
    def panel_diagnostico(self, datos, mensaje=''):
        """Cómo está armada la página de movimientos (sin montos ni glosas), para ajustar el
        panel. Queda en el chatter del primer diario del Banco de Chile."""
        self._comprobar_acceso()
        texto = json.dumps(datos, ensure_ascii=False, indent=1)
        if len(texto.encode()) > MAX_DIAGNOSTICO:
            raise UserError(_('El diagnóstico es demasiado grande.'))
        diarios = self._diarios_banco()
        diario = diarios.filtered(lambda d: 'chile' in (d.bank_id.name or '').lower())[:1] \
            or diarios[:1]
        if not diario:
            raise UserError(_('Odoo no tiene diarios bancarios.'))
        diario.message_post(
            body=_('Diagnóstico del panel del Banco de Chile. %s', mensaje or ''),
            attachments=[('banco_panel_diagnostico.json', texto.encode())],
            message_type='comment', subtype_xmlid='mail.mt_note')
        return True
