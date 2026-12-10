# -*- coding: utf-8 -*-
"""
Wizard de sincronización de ciclos — OPCIÓN B (autocontenida).

Ingiere en una sola corrida los CSV del día:
  - payments-*.csv          (pagos BO: estado, plan, método, Referencia, fecha)
  - settlement_v2-*.csv      (MP: SOURCE_ID, EXTERNAL_REFERENCE, METADATA.preapproval_id)
  - Suscriptores.csv         (MP: id=preapproval, external_reference, reason/plan, status)
  - rentals-*.csv            (fechas reales de arriendo)
  - return-orders-*.csv      (fechas reales de devolución)

Construye un payload por suscripción OULAPLAN de Odoo y llama al motor
`oulalab.bo.cycle.sync`. El enlace se hace así:
  - Identidad del cliente: EMAIL (res.partner.email / x_bo_client_email = cuenta BO).
  - Pago -> orden/suscripción: cadena MP (Referencia ext_ref / mp_payment_id)
    contra x_studio_referencia_externa_mercado_pago / x_studio_numero_operacion_mercado_pago,
    con respaldo por nombre de cliente.

VALIDAR en oulalab-test6: nombres de columnas de los CSV y de los campos Studio.
"""

import base64
import csv
import io
import json
import re
import zipfile
from collections import defaultdict

from odoo import fields, models
from odoo.exceptions import UserError


class OulalabBoCycleImportWizard(models.TransientModel):
    _name = 'oulalab.bo.cycle.import.wizard'
    _description = 'Asistente de Sincronización de Ciclos OULAPLAN (Opción B)'

    attachment_ids = fields.Many2many(
        'ir.attachment',
        'oulalab_bo_cycle_wiz_attachment_rel',
        'wizard_id', 'attachment_id',
        string='Archivos del día (payments, settlement, Suscriptores, rentals, returns o .zip)',
        required=True,
    )
    up_to_date = fields.Date(string='Procesar hasta', help='Límite superior de la malla. Vacío = hoy.')
    result_log = fields.Text(string='Resultado', readonly=True)

    # ---------------------------------------------------------------- utilidades
    def _iter_csv_files(self):
        """Devuelve [(nombre, filas_dict)] descomprimiendo .zip y leyendo .csv."""
        out = []
        for att in self.attachment_ids:
            name = (att.name or '').strip()
            if not att.datas:
                continue
            raw = base64.b64decode(att.datas)
            if name.lower().endswith('.zip'):
                with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                    for info in zf.infolist():
                        inner = info.filename
                        if info.is_dir() or '__MACOSX' in inner or not inner.lower().endswith('.csv'):
                            continue
                        out.append((inner.split('/')[-1], self._read_csv_bytes(zf.read(info.filename))))
            elif name.lower().endswith('.csv'):
                out.append((name, self._read_csv_bytes(raw)))
        return out

    @staticmethod
    def _read_csv_bytes(raw):
        text = raw.decode('utf-8-sig', errors='replace')
        # settlement usa ';'; los exports BO usan ','. Detectar por la cabecera.
        head = text.split('\n', 1)[0]
        delim = ';' if head.count(';') > head.count(',') else ','
        return list(csv.DictReader(io.StringIO(text, newline=''), delimiter=delim))

    # --------------------------------------------- settlement vía módulo contable
    def _settlement_service(self):
        """Reutiliza el parser del módulo contable si está instalado (una sola
        fuente de verdad del settlement). Si no, cae a un parseo mínimo interno."""
        if 'mp.settlement.service' in self.env:
            return self.env['mp.settlement.service']
        return None

    def _index_settlement(self, settlement_rows):
        """Devuelve dict: external_reference -> fecha del primer SETTLEMENT (paid).
        Usa mp.settlement.service (parse_mp_date / extract_metadata_field) si existe."""
        svc = self._settlement_service()
        idx = {}
        for r in settlement_rows or []:
            if (r.get('TRANSACTION_TYPE') or '').strip().upper() != 'SETTLEMENT':
                continue
            try:
                if float(r.get('TRANSACTION_AMOUNT') or 0) <= 0:
                    continue
            except (TypeError, ValueError):
                continue
            ext = (r.get('EXTERNAL_REFERENCE') or '').strip().strip('"')
            if not ext:
                # respaldo: preapproval_id desde METADATA
                md = r.get('METADATA') or ''
                ext = (svc.extract_metadata_field(md, 'preapproval_id') if svc
                       else (re.search(r'"preapproval_id"\s*:\s*"([0-9a-f]+)"', md) or [None, ''])[1]) or ''
                ext = ext.strip()
            if not ext:
                continue
            raw_d = r.get('TRANSACTION_DATE') or r.get('TRANSACTION_DATE_SHORT') or ''
            d = svc.parse_mp_date(raw_d) if svc else self.env['oulalab.bo.cycle.sync']._parse_date(raw_d)
            if not d:
                continue
            if ext not in idx or d < idx[ext]:
                idx[ext] = d
        return idx

    @staticmethod
    def _classify_file(name, rows):
        n = (name or '').lower()
        cols = set(rows[0].keys()) if rows else set()
        if 'settlement' in n or {'SOURCE_ID', 'EXTERNAL_REFERENCE'} <= cols:
            return 'settlement'
        if 'suscriptores' in n or {'preapproval_plan_id', 'external_reference'} <= cols:
            return 'subscribers'
        if n.startswith('payments') or {'Estado', 'Plan de arriendo', 'Referencia'} <= cols:
            return 'payments'
        if n.startswith('return') or {'Arriendo', 'Prendas'} <= cols:
            return 'returns'
        if n.startswith('rentals') or {'Prendas', 'Fecha del arriendo'} <= cols:
            return 'rentals'
        return 'other'

    # ------------------------------------------------------- normalización pagos
    def _normalize_payment(self, r):
        Sync = self.env['oulalab.bo.cycle.sync']
        parsed = Sync._parse_payment_reference(r.get('Referencia'))
        return {
            'id': (r.get('ID') or '').strip(),
            'state': (r.get('Estado') or '').strip().lower(),
            'customer': (r.get('Cliente') or '').strip(),
            'plan': (r.get('Plan de arriendo') or '').strip(),
            'amount': (r.get('Monto (CLP)') or '').strip(),
            'method': (r.get('Método') or '').strip().lower(),
            'pay_date': (r.get('Fecha de pago') or '').strip(),
            'created_at': (r.get('Fecha de alta') or '').strip(),
            'ext_ref': parsed['ext_ref'],
            'mp_payment_id': parsed['mp_payment_id'],
            'kind': parsed['kind'],
        }

    @staticmethod
    def _normalize_rental(r):
        return {
            'rental_id': (r.get('ID') or '').strip(),
            'customer': (r.get('Cliente') or '').strip(),
            'email': (r.get('Email') or '').strip().lower(),
            'rental_start': (r.get('Fecha del arriendo') or '').strip(),
            'rental_return': (r.get('Devolución estimada') or '').strip(),
        }

    # --------------------------------------------------------------- orquestación
    def action_run_sync(self):
        self.ensure_one()
        files = self._iter_csv_files()
        if not files:
            raise UserError('No se encontraron .csv válidos en los adjuntos.')

        buckets = defaultdict(list)
        for name, rows in files:
            buckets[self._classify_file(name, rows)].extend(rows)

        payments = [self._normalize_payment(r) for r in buckets.get('payments', [])]
        rentals = [self._normalize_rental(r) for r in buckets.get('rentals', [])]
        returns = buckets.get('returns', [])
        # Settlement MP (parseado por el módulo contable si está instalado): ext_ref -> fecha paid
        extref_dates = self._index_settlement(buckets.get('settlement', []))

        # --- índice de devoluciones reales por rental_id (fecha real de retorno)
        ret_by_rental = {}
        for r in returns:
            rid = (r.get('Arriendo') or '').strip()
            d = (r.get('Fecha de alta') or '').strip()
            if rid and d:
                ret_by_rental[rid] = d
        for rt in rentals:
            if rt['rental_id'] in ret_by_rental:
                rt['rental_return'] = ret_by_rental[rt['rental_id']]  # retorno real pisa el estimado

        Sync = self.env['oulalab.bo.cycle.sync']
        SaleOrder = self.env['sale.order']
        Partner = self.env['res.partner']

        # --- resolución de partner por cadena MP (ext_ref -> orden Odoo -> partner)
        # El modelo real tiene ambos juegos de campos: x_bo_mp_external_ref (módulo)
        # y x_studio_referencia_externa_mercado_pago (Studio). Indexamos por los dos.
        extref_fields = [f for f in ('x_bo_mp_external_ref',
                                     'x_studio_referencia_externa_mercado_pago')
                         if f in SaleOrder._fields]
        order_by_extref = {}
        if extref_fields:
            dom = ['|'] * (len(extref_fields) - 1) + [(f, '!=', False) for f in extref_fields]
            for o in SaleOrder.search(dom):
                for f in extref_fields:
                    key = (getattr(o, f, False) or '').strip()
                    if key:
                        order_by_extref.setdefault(key, o.partner_id)

        def resolve_partner(pay):
            # 1) por ext_ref via orden Odoo existente
            p = order_by_extref.get(pay['ext_ref'])
            if p:
                return p
            # 2) por nombre de cliente (x_bo_client_name o name)
            nrm = Sync._norm_name(pay['customer'])
            if not nrm:
                return Partner.browse()
            # Búsqueda acotada por ilike para no cargar todo.
            cand = Partner.search(['|',
                                    ('name', 'ilike', pay['customer']),
                                    ('x_studio_bo_client_name', 'ilike', pay['customer'])], limit=5) \
                if 'x_studio_bo_client_name' in Partner._fields else \
                Partner.search([('name', 'ilike', pay['customer'])], limit=5)
            for c in cand:
                if Sync._norm_name(c.name) == nrm:
                    return c
            return cand[:1] if cand else Partner.browse()

        # --- agrupar pagos y rentals por partner
        pays_by_partner = defaultdict(list)
        for pay in payments:
            partner = resolve_partner(pay)
            if partner:
                pays_by_partner[partner.id].append((partner, pay))

        rentals_by_partner = defaultdict(list)
        for rt in rentals:
            partner = Partner.browse()
            if rt['email']:
                partner = Partner.search([('email_normalized', '=', rt['email'])], limit=1) \
                    if 'email_normalized' in Partner._fields else \
                    Partner.search([('email', '=ilike', rt['email'])], limit=1)
            if not partner and rt['customer']:
                partner = Partner.search([('name', 'ilike', rt['customer'])], limit=1)
            if partner:
                rentals_by_partner[partner.id].append(rt)

        # --- construir payload por suscripción OULAPLAN de Odoo
        payload = []
        subs = SaleOrder.search([
            ('is_subscription', '=', True),
            ('name', 'ilike', 'OULAPLAN'),
        ])
        for sub in subs:
            pid = sub.partner_id.id
            sub_pays = [pay for (_, pay) in pays_by_partner.get(pid, [])]
            if not sub_pays:
                continue
            plan = self._infer_plan(sub, sub_pays)
            # Enriquecer con fechas 'paid' del settlement por ext_ref (sinergia módulo contable).
            seen = {p.get('ext_ref') for p in sub_pays if p.get('ext_ref')}
            for ext in seen:
                d = extref_dates.get(ext)
                if d:
                    sub_pays.append({
                        'state': 'paid', 'plan': plan, 'method': 'mercadopago',
                        'pay_date': d.isoformat() if hasattr(d, 'isoformat') else str(d),
                        'ext_ref': '', 'kind': 'settlement',
                    })
            payload.append({
                'subscription': sub,
                'plan': plan,
                'payments': sub_pays,
                'rentals': rentals_by_partner.get(pid, []),
            })

        summary = Sync.process_subscription_batch(payload, up_to_date=self.up_to_date or fields.Date.context_today(self))

        self.result_log = (
            "=== Sincronización de ciclos (Opción B) ===\n"
            f"Archivos: payments={len(payments)} rentals={len(rentals)} returns={len(returns)}\n"
            f"Suscripciones OULAPLAN con pagos: {len(payload)}\n"
            f"Procesadas: {summary.get('subs', 0)} | Canje: {summary.get('canje', 0)}\n"
            f"Omitidas prueba: {summary.get('skip_test', 0)} | sin pago válido: {summary.get('skip_no_payment', 0)}\n"
            f"Órdenes mantenidas: {summary.get('kept', 0)}\n"
            f"Cubiertas por una orden de Odoo sin vínculo BO (Odoo manda): {summary.get('covered_in_odoo', 0)}\n"
            f"Rental BO sin orden en Odoo (la crea el importador si está vigente; si no, revisar): "
            f"{summary.get('real_pending_rental_sync', 0)}\n"
            f"Creadas beneficio no usado (canceladas): {summary.get('created_unused', 0)}\n"
            f"Beneficios vigentes pendientes: {summary.get('open_pending', 0)}\n"
        )
        return {
            'type': 'ir.actions.act_window',
            'res_model': self._name, 'res_id': self.id,
            'view_mode': 'form', 'target': 'new',
        }

    @staticmethod
    def _infer_plan(sub, pays):
        # Plan desde los pagos reales (mayoría), con fallback al nombre del contrato.
        counts = defaultdict(int)
        for p in pays:
            if p.get('plan'):
                counts[p['plan']] += 1
        if counts:
            return max(counts.items(), key=lambda kv: kv[1])[0]
        return sub.name or ''
