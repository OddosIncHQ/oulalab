# -*- coding: utf-8 -*-
"""Estado real de las suscripciones en Mercado Pago (preapproval).

BO genera subciclos mensuales para calzar cada cobro en el webhook de MP, por lo
que un ciclo mensual "cancelled" en BO NO prueba que la suscripcion este dada de
baja. La fuente de verdad del estado (authorized / paused / cancelled) es el
preapproval de Mercado Pago. Este modelo guarda ese estado (cargado desde el CSV
que produce scripts/export_mp_preapproval.py) para que el import de suscripciones
solo cancele un contrato activo cuando MP confirma la baja.
"""
from odoo import api, fields, models


class OulalabMpPreapproval(models.Model):
    _name = 'oulalab.mp.preapproval'
    _description = 'Mercado Pago Preapproval (estado de suscripcion)'
    _order = 'last_sync_at desc, id desc'
    _rec_name = 'mp_id'

    mp_id = fields.Char(string='ID Preapproval MP', index=True)
    external_reference = fields.Char(string='Referencia externa', index=True)
    payer_email = fields.Char(string='Email pagador', index=True)
    status = fields.Char(string='Estado MP')  # authorized, pending, paused, cancelled
    reason = fields.Char(string='Motivo / Plan')
    amount = fields.Float(string='Monto')
    last_sync_at = fields.Datetime(string='Ultima sincronizacion', readonly=True)

    _mp_id_uniq = models.Constraint(
        'unique(mp_id)',
        'El ID de preapproval de MP debe ser unico.',
    )

    # Estados MP considerados "suscripcion vigente" vs "dada de baja".
    ACTIVE_STATES = ('authorized', 'pending')
    CANCELLED_STATES = ('cancelled', 'canceled', 'ended', 'finished')

    @api.model
    def _norm(self, value):
        return (str(value).strip() if value is not None else '')

    @api.model
    def upsert_from_row(self, row, dry_run=False):
        mp_id = self._norm(row.get('id') or row.get('ID') or row.get('preapproval_id'))
        ext = self._norm(row.get('external_reference') or row.get('Referencia externa'))
        email = self._norm(row.get('payer_email') or row.get('Email') or row.get('email')).lower()
        status = self._norm(row.get('status') or row.get('Estado')).lower()
        reason = self._norm(row.get('reason') or row.get('Motivo') or row.get('Plan'))
        amount_raw = self._norm(row.get('transaction_amount') or row.get('Monto') or row.get('amount'))
        try:
            amount = float(amount_raw.replace(',', '.')) if amount_raw else 0.0
        except (ValueError, AttributeError):
            amount = 0.0

        if not mp_id and not ext and not email:
            return 'skipped', self.browse(), 'Fila de preapproval sin id, referencia ni email.'

        vals = {
            'mp_id': mp_id or False,
            'external_reference': ext or False,
            'payer_email': email or False,
            'status': status or False,
            'reason': reason or False,
            'amount': amount,
            'last_sync_at': fields.Datetime.now(),
        }

        # Cada preapproval de MP es su propio registro, identificado por su ID. Un
        # cliente puede tener varias con la misma referencia externa (una antigua
        # cancelada y la vigente). Antes, si el ID no existía, se reutilizaba el
        # registro de la misma referencia y una preapproval pisaba a la otra
        # (dic-2026: Magdalena Rodríguez figuraba "cancelled" estando al día).
        existing = self.browse()
        if mp_id:
            existing = self.search([('mp_id', '=', mp_id)], limit=1)
        elif ext:
            existing = self.search([('external_reference', '=', ext), ('mp_id', '=', False)], limit=1)

        label = mp_id or ext or email
        if dry_run:
            return ('updated' if existing else 'created'), existing, f"Preapproval MP {label} ({status})"
        if existing:
            existing.write(vals)
            return 'updated', existing, f"Preapproval MP {label} -> {status}"
        rec = self.create(vals)
        return 'created', rec, f"Preapproval MP {label} ({status})"

    @api.model
    def status_for(self, external_reference=None, email=None, bo_sub_id=None):
        """Devuelve 'cancelled' / 'active' / 'paused' / None(desconocido) para una
        suscripcion, segun el estado real registrado desde Mercado Pago.

        Resuelve primero por referencia/UUID (external_reference o mp_id), con
        coincidencia exacta y luego parcial; cae a email del pagador como ultimo
        recurso. Devuelve None cuando no hay dato de MP para esa suscripcion.

        Si varias preapprovals coinciden con la misma referencia (p. ej. un intento
        cancelado y la vigente), el estado se resume en _summary_status.
        """
        recs = self.browse()
        for key in (self._norm(external_reference), self._norm(bo_sub_id)):
            if not key:
                continue
            recs = self.search(['|', ('external_reference', '=', key), ('mp_id', '=', key)], limit=50)
            if not recs:
                recs = self.search([('external_reference', 'ilike', key)], limit=50)
            if recs:
                break
        if not recs:
            mail = self._norm(email).lower()
            if mail:
                recs = self.search([('payer_email', '=', mail)], limit=50)
        return self._summary_status(recs)

    @api.model
    def _summary_status(self, records):
        """Estado de una suscripción con una o más preapprovals de MP.

        Orden: autorizada > pausada > cancelada > solo pendiente. Una 'pending' es
        un checkout que no se completó (en dic-2026 eran 250 de 486), así que no
        debe tapar una cancelada ni una autorizada. Si solo hay pendientes se
        mantiene el criterio previo ('active'): no cancelar una suscripción cuyo
        primer cobro aún se está procesando.
        """
        sts = {(rec.status or '').lower() for rec in records}
        if 'authorized' in sts:
            return 'active'
        if 'paused' in sts:
            return 'paused'
        if sts & set(self.CANCELLED_STATES):
            return 'cancelled'
        if sts & set(self.ACTIVE_STATES):
            return 'active'
        return None
