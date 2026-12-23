"""Cartola de Mercado Pago desde el Reporte de Liberaciones (release_report).

El Reporte de Liberaciones registra cada movimiento del dinero disponible de la cuenta
(cobros liberados con su comisión, devoluciones, pagos hechos con saldo, préstamos,
retiros y transferencias, y retenciones) con el saldo disponible después de cada uno
(BALANCE_AMOUNT). Este servicio lo convierte en líneas del diario bancario de Mercado
Pago con el mismo formato que la cartola que ya existe en Odoo:

- Cobro liberado: "Liberación de dinero #<id>" por el bruto (contacto = cliente) y
  "Com Pasarela #<id>" por la comisión (contacto = Mercado Pago).
- Devolución de un cobro: "Devolución de pago #<id>" por el bruto y "Dev Com Pasarela
  #<id>" por la comisión devuelta.
- Resto de movimientos: una línea por el neto.

Cada línea lleva unique_import_id 'MPAS-<SOURCE_ID>-<tipo>-<parte>' (el mismo esquema
de la cartola cargada antes), así que volver a subir el mismo reporte, o el del día
siguiente que repite movimientos, no duplica nada. Solo se cargan movimientos desde
la fecha de la última línea de cartola del diario: lo anterior ya está en Odoo.

Los cobros y devoluciones guardan la referencia externa del movimiento (EXTERNAL_REFERENCE,
campo x_mp_external_ref), también los que ya estaban cargados y vuelven a venir en el
reporte. En un cobro Book The Look es el ID del pago en BO, que BO guarda en la reserva:
con ella el panel de boletas calza el pago de la reserva sin mirar el monto.
"""

import csv
import io
import logging
import re
from collections import Counter, defaultdict
from datetime import date as date_cls, datetime

from odoo import api, models, _
from odoo.exceptions import UserError

try:
    from zoneinfo import ZoneInfo
    CHILE_TZ = ZoneInfo('America/Santiago')
except Exception:  # noqa: BLE001  (sin base de zonas horarias: se usa la fecha del reporte)
    CHILE_TZ = None

_logger = logging.getLogger(__name__)

UID_PREFIX = 'MPAS-'
REQUIRED_COLUMNS = ('DATE', 'SOURCE_ID', 'DESCRIPTION', 'NET_CREDIT_AMOUNT', 'NET_DEBIT_AMOUNT')
MOVEMENT_RECORD_TYPES = ('release', 'block', 'unblock', 'fullblock')
IGNORED_EXT_REFS = ('', 'venta presencial', '1234567890')

# DESCRIPTION -> (código del unique_import_id, texto de la línea, tipo de transacción).
# Los movimientos de cobro (payment) y devolución (refund) se tratan aparte.
OTHER_KINDS = {
    'payout': ('TRF', 'Transferencia o retiro de dinero', 'Transferencia enviada'),
    'withdrawal': ('TRF', 'Transferencia o retiro de dinero', 'Transferencia enviada'),
    'chargeback': ('CBK', 'Contracargo', 'Contracargo'),
    'mediation': ('MED', 'Reclamo resuelto a favor del comprador', 'Reclamo'),
    'mediation_cancel': ('MEC', 'Reclamo cancelado', 'Reclamo'),
    'dispute': ('MED', 'Reclamo', 'Reclamo'),
    'shipping': ('ENV', 'Costo de envío', 'Envío'),
    'shipping_cancel': ('ENV', 'Costo de envío cancelado', 'Envío'),
    'fee_release_in_advance': ('ADL', 'Comisión por adelanto de dinero', 'Comisión'),
    'fee-release_in_advance': ('ADL', 'Comisión por adelanto de dinero', 'Comisión'),
    'asset_management_gain': ('REN', 'Rendimiento dinero invertido', 'Rendimiento'),
    'asset_management_loss': ('REN', 'Rendimiento negativo dinero invertido', 'Rendimiento'),
    'credit_payment': ('CRE', 'Pago de cuota de préstamo Mercado Pago', 'Préstamo'),
}
RESERVE_REASONS = {
    'payout': 'retiro', 'payment': 'pago', 'refund': 'devolución', 'dispute': 'reclamo',
    'chargeback': 'contracargo', 'mediation': 'reclamo',
}
# Tipos que pueden repetirse con el mismo SOURCE_ID (devoluciones parciales, reclamos...):
# su unique_import_id lleva además la hora del movimiento.
REPEATABLE_CODES = ('DEV', 'CBK', 'MED', 'MEC', 'ENV', 'ADL', 'REN', 'CRE', 'IMP', 'OTR', 'RET')


def _num(value):
    text = str(value or '').strip().replace(',', '.')
    try:
        return float(text) if text else 0.0
    except ValueError:
        return 0.0


def _parse_ts(value):
    """'2026-12-08T19:44:43.000-03:00' -> datetime con zona (o sin zona si no la trae)."""
    text = str(value or '').strip()
    if not text:
        return None
    text = text.replace('Z', '+00:00')
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        match = re.match(r'(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})', text)
        if match:
            return datetime.fromisoformat(f'{match.group(1)}T{match.group(2)}')
        match = re.match(r'(\d{4}-\d{2}-\d{2})', text)
        return datetime.fromisoformat(match.group(1)) if match else None


def _local_date(ts):
    if ts is None:
        return None
    if ts.tzinfo is not None and CHILE_TZ is not None:
        return ts.astimezone(CHILE_TZ).date()
    return ts.date()


def _preapproval_id(metadata):
    match = re.search(r'preapproval_id["\s]*:["\s]*([0-9a-fA-F]{32})', str(metadata or ''))
    return match.group(1) if match else ''


class MpReleaseService(models.AbstractModel):
    _name = 'mp.release.service'
    _description = 'Cartola Mercado Pago desde el Reporte de Liberaciones'

    # ------------------------------------------------------------------ #
    # Lectura del reporte
    # ------------------------------------------------------------------ #
    @api.model
    def is_release_report(self, raw):
        """True si el contenido es un Reporte de Liberaciones (por sus encabezados)."""
        head = self._decode(raw)[:2000].splitlines()
        header = head[0].upper() if head else ''
        return ('NET_CREDIT_AMOUNT' in header and 'DESCRIPTION' in header
                and ('BALANCE_AMOUNT' in header or 'RECORD_TYPE' in header))

    @api.model
    def _decode(self, raw):
        if isinstance(raw, str):
            return raw
        for enc in ('utf-8-sig', 'utf-8', 'latin-1'):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        raise UserError(_('No se pudo leer el Reporte de Liberaciones de Mercado Pago.'))

    @api.model
    def parse_report(self, raw):
        """Lee el CSV. Devuelve {'rows', 'initial', 'initial_date', 'total'}.

        rows: movimientos en orden, con fecha local (Chile), neto y saldo calculado
        después de cada uno (saldo inicial + suma de netos, que es lo que muestra
        BALANCE_AMOUNT).
        """
        text = self._decode(raw)
        first = text.splitlines()[0] if text.strip() else ''
        delimiter = ';' if first.count(';') >= first.count(',') else ','
        reader = csv.DictReader(io.StringIO(text, newline=''), delimiter=delimiter)
        fieldnames = [str(f or '').strip().upper() for f in (reader.fieldnames or [])]
        missing = [c for c in REQUIRED_COLUMNS if c not in fieldnames]
        if missing:
            raise UserError(_(
                'El archivo no tiene el formato del Reporte de Liberaciones de Mercado Pago '
                '(faltan las columnas %s).'
            ) % ', '.join(missing))

        rows, initial, initial_date, total = [], None, None, None
        for seq, raw_row in enumerate(reader):
            row = {str(k or '').strip().upper(): str(v or '').strip() for k, v in raw_row.items() if k}
            record_type = row.get('RECORD_TYPE', '').lower()
            desc = row.get('DESCRIPTION', '').strip()
            net = _num(row.get('NET_CREDIT_AMOUNT')) - _num(row.get('NET_DEBIT_AMOUNT'))
            ts = _parse_ts(row.get('DATE'))
            if not record_type:
                # Configuración sin RECORD_TYPE: saldo inicial = primera fila sin
                # descripción; total = fila sin fecha ni descripción.
                if not desc and ts is not None and initial is None and not rows:
                    record_type = 'initial_available_balance'
                elif not desc and ts is None:
                    record_type = 'total'
                elif desc:
                    record_type = 'release'
            if record_type == 'initial_available_balance':
                initial, initial_date = net, _local_date(ts)
                continue
            if record_type == 'total':
                total = net
                continue
            if record_type not in MOVEMENT_RECORD_TYPES or not desc or ts is None:
                continue  # subtotales, saldos informativos pre/pos retiro, etc.
            rows.append({
                'seq': seq,
                'ts': ts,
                'date': _local_date(ts),
                'record_type': record_type,
                'desc': desc,
                'source_id': row.get('SOURCE_ID', '').strip(),
                'ext': row.get('EXTERNAL_REFERENCE', '').strip().strip('"'),
                'net': net,
                'gross': _num(row.get('GROSS_AMOUNT')),
                'balance': _num(row['BALANCE_AMOUNT']) if row.get('BALANCE_AMOUNT') else None,
                'preapproval': _preapproval_id(row.get('METADATA')),
            })
        if initial is None and rows and rows[0]['balance'] is not None:
            initial = rows[0]['balance'] - rows[0]['net']
        running = initial or 0.0
        for row in rows:
            running += row['net']
            row['running'] = running
        return {'rows': rows, 'initial': initial, 'initial_date': initial_date, 'total': total}

    # ------------------------------------------------------------------ #
    # Armado de las líneas
    # ------------------------------------------------------------------ #
    @api.model
    def _mp_partner(self):
        return self.env['res.partner'].search([
            ('name', 'ilike', 'Mercado Pago Operadora'),
            ('company_id', 'in', [False, self.env.company.id]),
        ], limit=1)

    @api.model
    def _customer_partner(self, row):
        """Cliente de un cobro o devolución: boleta/factura con ese pago, o el contrato."""
        if row['ext'].lower().startswith('loan-'):
            return self.env['res.partner']
        settlement = self.env['mp.settlement.service']
        ext = '' if row['ext'].lower() in IGNORED_EXT_REFS else row['ext']
        move = settlement.find_matching_move(row['source_id'], ext)
        if move and move.partner_id:
            return move.partner_id
        return settlement.find_settlement_partner(row['source_id'], ext, row['preapproval']) \
            or self.env['res.partner']

    @api.model
    def _refs_externas(self, parsed):
        """{unique_import_id: EXTERNAL_REFERENCE} de los cobros y devoluciones del reporte, en
        todas sus partes (bruto y comisión, o neto). Sin préstamos ni referencias genéricas."""
        refs = {}
        for row in parsed['rows']:
            ext = row['ext']
            if row['record_type'] != 'release' or not ext or ext.lower() in IGNORED_EXT_REFS \
                    or ext.lower().startswith('loan-'):
                continue
            desc = row['desc'].lower()
            if desc == 'payment' and row['net'] > 0:
                code = 'LIB'
            elif desc == 'refund' and row['net'] < 0:
                code = 'DEV'
            else:
                continue
            for part in ('GROSS', 'FEE', 'NET'):
                refs[self._uid(row, code, part)] = ext[:255]
        return refs

    @api.model
    def _uid(self, row, code, part):
        sid = row['source_id'] or 'SINID'
        if code in REPEATABLE_CODES or not row['source_id']:
            return f"{UID_PREFIX}{sid}-{code}-{row['ts']:%Y%m%d%H%M%S}-{part}"
        return f'{UID_PREFIX}{sid}-{code}-{part}'

    @api.model
    def _lines_for_row(self, row, mp_partner):
        """Líneas de cartola de un movimiento (sin retenciones, que van aparte)."""
        desc, net, sid = row['desc'].lower(), row['net'], row['source_id']
        ref = f'#{sid}' if sid else ''
        lines = []

        def line(code, part, amount, label, tx_type, partner=False):
            if amount:
                lines.append({
                    'uid': self._uid(row, code, part),
                    'part': part,
                    'date': row['date'],
                    'sort': (row['date'], row['seq'], part == 'FEE'),
                    'amount': amount,
                    'payment_ref': f'{label} {ref}'.strip(),
                    'partner_id': partner.id if partner else False,
                    'transaction_type': tx_type,
                })

        def gross_and_fee(code, labels, tx_type):
            # Bruto al cliente y comisión a Mercado Pago (suman el neto del reporte).
            customer = self._customer_partner(row)
            fee = net - row['gross'] if row['gross'] else 0.0
            if fee:
                line(code, 'GROSS', row['gross'], labels[0], tx_type, customer)
                line(code, 'FEE', fee, labels[1], tx_type, mp_partner)
            else:
                line(code, 'NET', net, labels[0], tx_type, customer)

        if desc == 'payment' and net > 0:
            if row['ext'].lower().startswith('loan-'):
                # Desembolso de un préstamo de Mercado Pago (no es venta). El código del
                # identificador depende solo del tipo y signo del movimiento, así un
                # reporte sin EXTERNAL_REFERENCE no lo duplica.
                line('LIB', 'NET', net, f"Préstamo Mercado Pago {row['ext']}", 'Préstamo')
            else:
                gross_and_fee('LIB', ('Liberación de dinero', 'Com Pasarela'), 'Liberación de dinero')
        elif desc == 'payment':
            # Pago hecho con el saldo de la cuenta (compra o envío de dinero).
            line('PAG', 'NET', net, 'Pago con dinero en cuenta', 'Pago')
        elif desc == 'refund' and net < 0:
            gross_and_fee('DEV', ('Devolución de pago', 'Dev Com Pasarela'), 'Devolución de pago')
        elif desc == 'refund':
            # Devolución recibida de una compra pagada con el saldo.
            line('DEV', 'NET', net, 'Devolución de pago', 'Devolución de pago')
        elif desc in OTHER_KINDS:
            code, label, tx_type = OTHER_KINDS[desc]
            line(code, 'NET', net, label, tx_type)
        elif desc.startswith('tax'):
            line('IMP', 'NET', net, f"Impuesto Mercado Pago ({row['desc']})", 'Impuesto')
        else:
            line('OTR', 'NET', net, f"Mercado Pago ({row['desc']})", row['desc'])
        return lines

    @api.model
    def build_lines(self, parsed, existing_uids, cutoff=None):
        """Líneas que corresponden a los movimientos del reporte desde la fecha de corte.

        Devuelve (líneas, movimientos anteriores al corte, pares de retención omitidos).
        """
        mp_partner = self._mp_partner()
        lines, reserve_groups, before_cutoff = [], defaultdict(list), 0
        for row in parsed['rows']:
            if row['desc'].lower().startswith('reserve_for') or row['record_type'] != 'release':
                reserve_groups[(row['source_id'], row['desc'].lower())].append(row)
            elif cutoff and row['date'] < cutoff:
                before_cutoff += 1
            else:
                lines.extend(self._lines_for_row(row, mp_partner))

        # Retenciones: Mercado Pago reserva y libera el mismo monto en segundos antes de
        # cada retiro, pago o devolución; esos pares suman cero y no se cargan. Una
        # retención que sigue abierta (reclamo, bloqueo) sí mueve el saldo: se carga cada
        # fila. Si una parte de un par ya se cargó antes, se carga el resto.
        skipped_pairs = 0
        for (sid, desc), group in reserve_groups.items():
            uids, seen = [], Counter()
            for row in group:
                uid = self._uid(row, 'RET', 'C' if row['net'] > 0 else 'D')
                seen[uid] += 1
                uids.append(uid if seen[uid] == 1 else f'{uid}{seen[uid]}')
            closed = abs(sum(row['net'] for row in group)) < 0.5
            if closed and not any(uid in existing_uids for uid in uids):
                skipped_pairs += 1
                continue
            motivo = RESERVE_REASONS.get(desc.replace('reserve_for_', ''), desc)
            for row, uid in zip(group, uids):
                if not row['net']:
                    continue
                if cutoff and row['date'] < cutoff:
                    before_cutoff += 1
                    continue
                label = 'Dinero retenido por Mercado Pago' if row['net'] < 0 else 'Dinero liberado por Mercado Pago'
                lines.append({
                    'uid': uid,
                    'part': 'NET',
                    'date': row['date'],
                    'sort': (row['date'], row['seq'], True),
                    'amount': row['net'],
                    'payment_ref': f'{label} ({motivo}) #{sid}'.strip(),
                    'partner_id': False,
                    'transaction_type': 'Retención de dinero',
                })
        lines.sort(key=lambda spec: spec['sort'])
        return lines, before_cutoff, skipped_pairs

    # ------------------------------------------------------------------ #
    # Importación
    # ------------------------------------------------------------------ #
    @api.model
    def import_release_report(self, journal, raw, file_name=''):
        """Crea en el diario las líneas nuevas del reporte. Devuelve un resumen."""
        if not journal:
            raise UserError(_(
                'Falta configurar el Diario Banco Mercado Pago de la compañía %s '
                '(Contabilidad > Configuración > Ajustes).'
            ) % self.env.company.name)
        parsed = self.parse_report(raw)
        if not parsed['rows']:
            raise UserError(_('El Reporte de Liberaciones "%s" no trae movimientos.') % file_name)

        StatementLine = self.env['account.bank.statement.line']
        has_uid = 'unique_import_id' in StatementLine._fields
        refs = self._refs_externas(parsed) if 'x_mp_external_ref' in StatementLine._fields else {}
        fnames = ['date', 'amount', 'payment_ref'] + (['unique_import_id'] if has_uid else [])
        existing = StatementLine.search_read([('journal_id', '=', journal.id)], fnames)
        existing_uids = {str(l.get('unique_import_id') or '') for l in existing} - {''}
        existing_refs = {(l['payment_ref'] or '', round(l['amount'], 2)) for l in existing}
        _count, cutoff = self.env['mp.settlement.service'].journal_cartola_summary(journal)
        balance_before = sum(l['amount'] for l in existing)

        lines, before_cutoff, skipped_pairs = self.build_lines(parsed, existing_uids, cutoff)

        # Líneas sin identificador en la fecha de corte (cargadas a mano): se consumen por
        # fecha y monto para no repetir un movimiento que ya está.
        manual_same_day = Counter(
            round(l['amount'], 2) for l in existing
            if cutoff and l['date'] == cutoff and not (has_uid and l.get('unique_import_id'))
        )
        currency = journal.currency_id or journal.company_id.currency_id
        to_create, created_specs, duplicates = [], [], 0
        for spec in lines:
            if has_uid and spec['uid'] in existing_uids:
                duplicates += 1
                continue
            if not has_uid and (spec['payment_ref'], round(spec['amount'], 2)) in existing_refs:
                duplicates += 1
                continue
            amount = round(spec['amount'], 2)
            if cutoff and spec['date'] == cutoff and manual_same_day[amount] > 0:
                manual_same_day[amount] -= 1
                duplicates += 1
                continue
            vals = {
                'journal_id': journal.id,
                'date': spec['date'],
                'payment_ref': spec['payment_ref'][:255],
                'amount': currency.round(spec['amount']) if currency else spec['amount'],
                'partner_id': spec['partner_id'],
            }
            if has_uid:
                vals['unique_import_id'] = spec['uid']
                if refs.get(spec['uid']):
                    vals['x_mp_external_ref'] = refs[spec['uid']]
            if 'transaction_type' in StatementLine._fields:
                vals['transaction_type'] = spec['transaction_type']
            to_create.append(vals)
            created_specs.append(spec)

        created = StatementLine.create(to_create) if to_create else StatementLine
        balance_after = balance_before + sum(v['amount'] for v in to_create)

        # Los cobros y devoluciones que ya estaban en la cartola (cargados antes de guardar la
        # referencia, o por un reporte anterior) reciben la referencia externa del movimiento.
        refs_completadas = 0
        if refs and has_uid:
            sin_ref = StatementLine.search([
                ('journal_id', '=', journal.id),
                ('unique_import_id', 'in', list(refs)),
                ('x_mp_external_ref', '=', False),
            ])
            por_ref = defaultdict(list)
            for linea in sin_ref:
                por_ref[refs[linea.unique_import_id]].append(linea.id)
            for ext, ids in por_ref.items():
                try:
                    with self.env.cr.savepoint():
                        StatementLine.browse(ids).write({'x_mp_external_ref': ext})
                    refs_completadas += len(ids)
                except Exception as error:  # noqa: BLE001 - la referencia nunca frena la carga
                    _logger.warning('Cartola MP: no se guardó la referencia externa en las líneas '
                                    '%s: %s', ids, error)

        rows = parsed['rows']
        mp_final = parsed['total'] if parsed['total'] is not None else rows[-1]['running']
        mp_at_cutoff = None
        if cutoff:
            previous = [r for r in rows if r['date'] <= cutoff]
            if previous:
                mp_at_cutoff = previous[-1]['running']
            elif parsed['initial_date'] and parsed['initial_date'] >= cutoff:
                mp_at_cutoff = parsed['initial']
        return {
            'created': created,
            'created_count': len(to_create),
            # Movimientos por tipo (la comisión va en la misma cuenta que su cobro).
            'by_type': Counter(spec['transaction_type'] for spec in created_specs if spec['part'] != 'FEE'),
            'created_first': created_specs[0]['date'] if created_specs else None,
            'created_last': created_specs[-1]['date'] if created_specs else None,
            'before_cutoff': before_cutoff,
            'duplicates': duplicates,
            'refs_completadas': refs_completadas,
            'reserve_pairs': skipped_pairs,
            'cutoff': cutoff,
            'first_date': rows[0]['date'],
            'last_date': rows[-1]['date'],
            'balance_before': balance_before,
            'balance_after': balance_after,
            'mp_at_cutoff': mp_at_cutoff,
            'mp_final': mp_final,
        }

    @api.model
    def summary_text(self, res):
        def money(value):
            sign = '-' if value < 0 else ''
            return sign + '$' + f'{abs(value):,.0f}'.replace(',', '.')

        def day(value):
            return value.strftime('%d-%m-%Y') if isinstance(value, date_cls) else '-'

        text = _('Reporte del %(a)s al %(b)s: ') % {'a': day(res['first_date']), 'b': day(res['last_date'])}
        if res['created_count']:
            detalle = ', '.join(f'{kind.lower()}: {n}' for kind, n in res['by_type'].most_common())
            text += _('%(n)s línea(s) nuevas del %(a)s al %(b)s (%(d)s)') % {
                'n': res['created_count'], 'a': day(res['created_first']),
                'b': day(res['created_last']), 'd': detalle}
        else:
            text += _('sin movimientos nuevos')
        if res['duplicates']:
            text += _('; %s ya estaban en la cartola') % res['duplicates']
        if res['before_cutoff']:
            text += _('; %(n)s movimiento(s) anteriores al %(d)s ya están en la cartola') % {
                'n': res['before_cutoff'], 'd': day(res['cutoff'])}
        if res.get('refs_completadas'):
            text += _('; %s línea(s) ya cargadas recibieron su referencia de Mercado Pago') % \
                res['refs_completadas']
        text += '.'
        if res['mp_at_cutoff'] is not None and abs(res['mp_at_cutoff'] - res['balance_before']) >= 0.5:
            text += _(
                ' OJO: antes de cargar, la cartola de Odoo sumaba %(o)s y Mercado Pago tenía '
                '%(m)s al %(d)s (diferencia %(x)s): revisa la cartola de ese período.'
            ) % {
                'o': money(res['balance_before']), 'm': money(res['mp_at_cutoff']),
                'd': day(res['cutoff']), 'x': money(res['balance_before'] - res['mp_at_cutoff']),
            }
        diff = res['balance_after'] - res['mp_final']
        if abs(diff) < 0.5:
            text += _(' Saldo de la cartola en Odoo: %(o)s = saldo disponible en Mercado Pago al %(d)s.') % {
                'o': money(res['balance_after']), 'd': day(res['last_date'])}
        else:
            text += _(
                ' Saldo de la cartola en Odoo: %(o)s; saldo disponible en Mercado Pago al %(d)s: '
                '%(m)s (diferencia %(x)s).'
            ) % {
                'o': money(res['balance_after']), 'd': day(res['last_date']),
                'm': money(res['mp_final']), 'x': money(diff),
            }
        return text
