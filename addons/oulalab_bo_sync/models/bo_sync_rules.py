"""Reglas puras (sin ORM) de la sincronización BO -> Odoo.

No importan Odoo, así que se pueden probar con Python solo.
"""

import html
import re

# Estados de pago BO que son solo intentos (no hubo cobro ni movimiento de plata).
# Un intento nunca reemplaza a un pago real como "último pago" del contrato.
BO_WEAK_PAYMENT_STATUSES = ('abandoned', 'pending', 'in_process', 'created', '')

PAYMENT_NOTE_TITLE = 'Referencia de Pago BO'


def bo_payment_is_latest(stored_id, stored_dt, stored_status, pay_id, event_dt, status):
    """¿Este pago debe quedar como "Último pago BO" del contrato?

    El export de pagos viene del más nuevo al más antiguo y el lote se aplica en ese
    orden; si cada fila pisara los campos, el contrato terminaba mostrando el pago MÁS
    ANTIGUO. Reglas, en orden:
    1. El mismo pago siempre actualiza (p. ej. pasó de pending a paid, o se reembolsó).
    2. Un contrato sin último pago toma cualquiera.
    3. Un intento (abandoned/pending) no reemplaza a un pago real (paid/failed/refunded...).
    4. Un pago real reemplaza a un intento.
    5. Si no, gana el de fecha igual o más reciente; una fila sin fecha no reemplaza.
    """
    status = (status or '').strip().lower()
    stored_status = (stored_status or '').strip().lower()
    if pay_id and stored_id and str(pay_id) == str(stored_id):
        return True
    if not stored_id and not stored_dt:
        return True
    weak, stored_weak = status in BO_WEAK_PAYMENT_STATUSES, stored_status in BO_WEAK_PAYMENT_STATUSES
    if weak and not stored_weak:
        return False
    if stored_weak and not weak:
        return True
    if not event_dt:
        return False
    if not stored_dt:
        return True
    return event_dt >= stored_dt


def bo_payment_note_matches(body, pay_id, status):
    """True si la nota es la "Referencia de Pago BO" de ese pago con ese estado."""
    text = html.unescape(str(body or ''))
    if PAYMENT_NOTE_TITLE not in text or not pay_id or str(pay_id) not in text:
        return False
    status = (status or '').strip()
    if not status:
        return True
    return bool(re.search(
        r'Estado BO:\s*(?:<b>)?\s*' + re.escape(status) + r'(?![\w-])', text, re.IGNORECASE,
    ))
