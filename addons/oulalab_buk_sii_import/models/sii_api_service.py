import json
import logging
import re
from datetime import datetime
import requests

from odoo import Command, api, fields, models, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# Mapeo de código SII (Tipo Doc) a move_type de Odoo según dirección
SII_PURCHASE_DOC_MAP = {
    '33': 'in_invoice',   # Factura Electrónica
    '34': 'in_invoice',   # Factura No Afecta o Exenta Electrónica
    '46': 'in_invoice',   # Factura de Compra Electrónica
    '56': 'in_invoice',   # Nota de Débito Electrónica
    '61': 'in_refund',    # Nota de Crédito Electrónica
    '71': 'in_invoice',   # Boleta de Honorarios Electrónica (BHE)
}

SII_SALE_DOC_MAP = {
    '33': 'out_invoice',  # Factura Electrónica
    '34': 'out_invoice',  # Factura No Afecta o Exenta Electrónica
    '39': 'out_invoice',  # Boleta Electrónica
    '41': 'out_invoice',  # Boleta Exenta Electrónica
    '56': 'out_invoice',  # Nota de Débito Electrónica
    '61': 'out_refund',   # Nota de Crédito Electrónica
}

# Boletas (39/41): si el detalle del SII no trae RUT de receptor, o trae el RUT
# genérico 66.666.666-6, se registran a nombre de "Consumidor Final Anónimo".
BOLETA_CODES = ('39', '41')
RUT_CONSUMIDOR_FINAL = '66666666-6'

# Correlativos de folio (campo 'Folio Correlativo' = x_studio_folio_correlativo,
# etiquetas de Documentos). El SII entregó secuencias distintas al facturador del
# SII y al servicio de MP; cada una empieza en un folio y el correlativo de un
# número es el de mayor inicio <= número. Se puede cambiar sin tocar código con el
# parámetro del sistema 'oulalab_buk_sii_import.correlativos_<tipo>'
# (formato "inicio:etiqueta;inicio:etiqueta;...").
CORRELATIVOS_DEFAULT = {
    '39': '1:Fact. SII 01;5000:Fact. SII 5000;15000:MP 015;17000:MP 017',
}


def _rut_core(value):
    """'76.684.407-3' / '76684407-3' / 'CL766844073' -> '766844073' (para comparar RUTs)."""
    text = re.sub(r'^\s*CL', '', str(value or '').strip().upper())
    return re.sub(r'[^0-9K]', '', text)


def _numero_final(text):
    """Número al final de un texto ('FAC 001557' -> 1557), o None."""
    numeros = re.findall(r'\d+', str(text or ''))
    return int(numeros[-1]) if numeros else None


class SiiImportService(models.AbstractModel):
    _name = 'sii.import.service'
    _description = 'Servicio de Importación SII (CSV y API)'

    @api.model
    def normalize_rut(self, rut):
        """Normaliza RUT chileno al formato XXXXXXXX-K (sin puntos, DV mayúscula)."""
        if not rut:
            return ''
        clean = re.sub(r'[^0-9kK]', '', str(rut)).upper()
        if len(clean) < 2:
            return clean
        return f'{clean[:-1]}-{clean[-1]}'

    @api.model
    def parse_sii_date(self, date_str):
        """Convierte fechas del SII (DD/MM/YYYY, YYYY-MM-DD o DD-MM-YYYY) a date."""
        if not date_str:
            return fields.Date.context_today(self)
        raw = str(date_str).strip().split(' ')[0]
        for fmt in ('%d/%m/%Y', '%Y-%m-%d', '%d-%m-%Y'):
            try:
                return datetime.strptime(raw, fmt).date()
            except ValueError:
                continue
        return fields.Date.context_today(self)

    @api.model
    def parse_amount(self, val):
        if val is None or val == '':
            return 0.0
        if isinstance(val, (int, float)):
            return float(val)
        cleaned = str(val).strip().replace('.', '').replace(',', '.')
        try:
            return float(cleaned)
        except ValueError:
            return 0.0

    @api.model
    def find_or_create_partner(self, rut, name, is_supplier=True):
        """Busca un contacto por RUT (con o sin prefijo CL / puntos) o lo crea."""
        Partner = self.env['res.partner']
        norm_rut = self.normalize_rut(rut)
        if not norm_rut:
            raise UserError(_('Registro sin RUT válido para %s.') % (name or 'Desconocido'))

        # Buscar por varias variantes comunes en l10n_cl
        rut_no_dash = norm_rut.replace('-', '')
        candidates = [norm_rut, f'CL{rut_no_dash}', rut_no_dash, str(rut).strip()]
        partner = Partner.search([('vat', 'in', candidates)], limit=1)

        if not partner:
            # Búsqueda fallback normalizando vat existentes si es necesario
            cl_country = self.env.ref('base.cl', raise_if_not_found=False)
            rut_id_type = self.env.ref('l10n_cl.it_RUT', raise_if_not_found=False)
            vals = {
                'name': (name or f'RUT {norm_rut}').strip(),
                'vat': norm_rut,
                'country_id': cl_country.id if cl_country else False,
                'company_type': 'company',
                'supplier_rank': 1 if is_supplier else 0,
                'customer_rank': 0 if is_supplier else 1,
            }
            if rut_id_type and 'l10n_latam_identification_type_id' in Partner._fields:
                vals['l10n_latam_identification_type_id'] = rut_id_type.id
            partner = Partner.create(vals)
        return partner

    @api.model
    def get_consumidor_final_anonimo(self):
        """Contacto genérico para boletas sin RUT de receptor (RUT 66.666.666-6).

        Usa el que trae la localización chilena (l10n_cl.par_cfa); si no está
        activo, el contacto activo con ese RUT; y solo si no hay ninguno, lo crea.
        """
        partner = self.env.ref('l10n_cl.par_cfa', raise_if_not_found=False)
        if partner and partner.active:
            return partner
        Partner = self.env['res.partner']
        rut_no_dash = RUT_CONSUMIDOR_FINAL.replace('-', '')
        partner = Partner.search(
            [('vat', 'in', [RUT_CONSUMIDOR_FINAL, f'CL{rut_no_dash}', rut_no_dash])], limit=1)
        if partner:
            return partner
        cl_country = self.env.ref('base.cl', raise_if_not_found=False)
        rut_id_type = self.env.ref('l10n_cl.it_RUT', raise_if_not_found=False)
        vals = {
            'name': 'Consumidor Final Anónimo',
            'vat': RUT_CONSUMIDOR_FINAL,
            'country_id': cl_country.id if cl_country else False,
            'company_type': 'person',
            'customer_rank': 1,
        }
        if rut_id_type and 'l10n_latam_identification_type_id' in Partner._fields:
            vals['l10n_latam_identification_type_id'] = rut_id_type.id
        return Partner.create(vals)

    @api.model
    def find_existing_sale_document(self, doc_type, code, folio):
        """Documento de venta ya registrado en Odoo con ese tipo y número.

        Se busca sin importar el contacto, el estado ni cómo se registró: por la
        ref que fija este importador ('SII 39-17040') o por el número al final del
        'name' ('BEL 017040'; 'l10n_latam_document_number' no está almacenado y no
        sirve en un search).
        """
        Move = self.env['account.move']
        folio = str(folio or '').strip()
        sii_ref = f'SII {code}-{folio}'
        digitos = re.sub(r'\D', '', folio)
        patron = str(int(digitos)) if digitos else folio
        candidatos = Move.search([
            ('company_id', '=', self.env.company.id),
            # Solo documentos de cliente: el tipo 33 también se usa en compras.
            ('move_type', 'in', ('out_invoice', 'out_refund')),
            ('l10n_latam_document_type_id', '=', doc_type.id),
            '|', ('ref', '=', sii_ref), ('name', 'ilike', patron),
        ])
        for move in candidatos:
            if move.ref == sii_ref:
                return move
            numeros = re.findall(r'\d+', move.name or '')
            if digitos and numeros and int(numeros[-1]) == int(digitos):
                return move
        return Move.browse()

    @api.model
    def find_existing_purchase_document(self, doc_type, code, folio, rut):
        """Documento de compra ya registrado en Odoo con ese proveedor, tipo y número.

        Un proveedor no puede emitir dos documentos del mismo tipo con el mismo folio,
        así que RUT + tipo + folio identifican el documento. Se busca sin importar cómo
        se registró ni su estado (salvo anulado): por la ref que fijan los importadores
        ('SII 33-1557', 'DTE 33-1557') o por el número al final del 'name'
        ('FAC 001557', 'FNA 000164', 'N/C 000006', 'BHE 000758'). El proveedor se compara
        por RUT y no por contacto, porque un mismo RUT puede tener más de un contacto.
        """
        Move = self.env['account.move']
        folio = str(folio or '').strip()
        rut = _rut_core(rut)
        digitos = re.sub(r'\D', '', folio)
        if not folio or not rut:
            return Move.browse()
        refs = [f'SII {code}-{folio}', f'DTE {code}-{folio}']
        domain = [
            ('company_id', '=', self.env.company.id),
            ('move_type', 'in', ('in_invoice', 'in_refund')),
            ('l10n_latam_document_type_id', '=', doc_type.id),
            ('state', '!=', 'cancel'),
        ]
        if digitos:
            domain += ['|', ('ref', 'in', refs), ('name', 'ilike', str(int(digitos)))]
        else:
            domain += [('ref', 'in', refs)]
        for move in Move.search(domain, order='id'):
            partner = move.commercial_partner_id or move.partner_id
            if _rut_core(partner.vat) != rut:
                continue
            if move.ref in refs:
                return move
            if digitos and _numero_final(move.name) == int(digitos):
                return move
        return Move.browse()

    def _mismo_total(self, move, doc):
        """True si el total del documento de Odoo calza con el del SII (±1 peso)."""
        total = abs(self.parse_amount(doc.get('amount_total', 0.0)))
        return abs(abs(move.amount_total or 0.0) - total) <= 1.0

    def _mismo_documento(self, move, doc):
        """True si el documento de Odoo es el del SII: misma fecha y mismo total (±1 peso)."""
        fecha = doc.get('date')
        if isinstance(fecha, str):
            fecha = self.parse_sii_date(fecha)
        total = abs(self.parse_amount(doc.get('amount_total', 0.0)))
        mismo_total = abs(abs(move.amount_total or 0.0) - total) <= 1.0
        misma_fecha = not fecha or not move.invoice_date or move.invoice_date == fecha
        return mismo_total and misma_fecha

    @api.model
    def get_correlativo_tag(self, code, folio):
        """Etiqueta 'Folio Correlativo' (documents.tag) que corresponde al folio.

        Usa el parámetro 'oulalab_buk_sii_import.correlativos_<tipo>' o el valor
        por defecto de CORRELATIVOS_DEFAULT. Devuelve un recordset vacío (o False
        sin la app Documentos) si no corresponde ninguna.
        """
        if 'documents.tag' not in self.env:
            return False
        Tag = self.env['documents.tag']
        conf = self.env['ir.config_parameter'].sudo().get_param(
            f'oulalab_buk_sii_import.correlativos_{code}', CORRELATIVOS_DEFAULT.get(code, ''))
        digitos = re.sub(r'\D', '', str(folio or ''))
        if not conf or not digitos:
            return Tag.browse()
        tramos = []
        for parte in conf.split(';'):
            inicio, _sep, nombre = parte.partition(':')
            if inicio.strip().isdigit() and nombre.strip():
                tramos.append((int(inicio), nombre.strip()))
        elegido = None
        for inicio, nombre in sorted(tramos):
            if int(digitos) >= inicio:
                elegido = nombre
        if not elegido:
            return Tag.browse()
        return Tag.search([('name', '=', elegido)], limit=1)

    def _mark_matched_sii(self, move):
        """Si existe oulalab_bo_sync, marca el documento como cuadrado con SII."""
        if 'x_bo_sii_status' in move._fields and move.x_bo_sii_status == 'pending':
            move.write({
                'x_bo_sii_status': 'matched_sii',
                'x_bo_tax_last_sync_at': fields.Datetime.now(),
            })

    @api.model
    def get_document_type(self, code):
        code_str = str(code).strip()
        doc_type = self.env['l10n_latam.document.type'].search([
            ('code', '=', code_str),
            ('country_id.code', '=', 'CL'),
        ], limit=1)
        if not doc_type:
            raise UserError(
                _('No se encontró el tipo de documento SII código "%s" en Odoo (l10n_latam.document.type).') % code_str
            )
        return doc_type

    @api.model
    def create_move_from_sii_dict(self, doc, direction='purchase', auto_post=False):
        """
        Crea un account.move a partir de un diccionario normalizado:
        {
            'doc_type_code': '33',
            'folio': '1557',
            'rut': '76684407-3',
            'partner_name': 'AIDA DIGITAL SPA',
            'date': date(2026, 11, 2),
            'amount_exempt': 0.0,
            'amount_net': 2227946.0,
            'amount_tax': 423310.0,
            'amount_total': 2651256.0,
            'is_bhe': False,
        }
        Retorna tupla: (move_or_False, status_str) donde status_str in ('created', 'skipped_duplicate', 'skipped_zero')
        """
        company = self.env.company
        Move = self.env['account.move']

        code = str(doc.get('doc_type_code', '')).strip()
        folio = str(doc.get('folio', '')).strip()
        is_bhe = doc.get('is_bhe', False) or code == '71'

        if is_bhe:
            move_type = 'in_invoice'
            journal = company.sii_bhe_journal_id or company.sii_purchase_journal_id
            default_account = company.sii_default_bhe_account_id or company.sii_default_expense_account_id
        elif direction == 'purchase':
            move_type = SII_PURCHASE_DOC_MAP.get(code, 'in_invoice')
            journal = company.sii_purchase_journal_id
            default_account = company.sii_default_expense_account_id
        else:
            move_type = SII_SALE_DOC_MAP.get(code, 'out_invoice')
            journal = company.sii_sale_journal_id
            default_account = company.sii_default_income_account_id

        if not journal:
            raise UserError(_('Debe configurar el diario SII correspondiente en Ajustes de Contabilidad.'))
        if not default_account:
            raise UserError(_('Debe configurar la cuenta contable por defecto SII en Ajustes de Contabilidad.'))

        amount_exempt = abs(self.parse_amount(doc.get('amount_exempt', 0.0)))
        amount_net = abs(self.parse_amount(doc.get('amount_net', 0.0)))
        amount_total = abs(self.parse_amount(doc.get('amount_total', 0.0)))

        if amount_exempt == 0.0 and amount_net == 0.0 and amount_total == 0.0:
            return (False, 'skipped_zero')

        doc_type = self.get_document_type(code)
        formatted_number = folio.zfill(6) if folio.isdigit() and len(folio) < 6 else folio
        es_venta = direction == 'sale' and not is_bhe

        # Ventas: un número que ya está en Odoo para ese tipo de documento no se
        # vuelve a crear, venga de donde venga (emitido desde Odoo, p. ej.
        # 'BEL 017040' con la ref del contrato, o importado antes) y en cualquier
        # estado (una boleta recibida por el SII se anula con nota de crédito, no
        # desaparece). Si la fecha y el total calzan es el mismo documento; si no,
        # se informa como diferencia para revisar. Se revisa ANTES de resolver el
        # contacto, para no crear contactos por documentos que ya están.
        if es_venta:
            existing = self.find_existing_sale_document(doc_type, code, folio)
            if existing:
                if self._mismo_documento(existing, doc):
                    self._mark_matched_sii(existing)
                    return (existing, 'skipped_duplicate')
                _logger.warning(
                    'SII %s-%s ya existe en Odoo (%s) con otra fecha o total: no se crea.',
                    code, folio, existing.name)
                return (existing, 'skipped_conflict')
        else:
            # Compras (y BHE): RUT + tipo + folio identifican el documento, venga de donde
            # venga (registrado a mano como 'FAC 001557', importado del RCV o del XML) y en
            # cualquier estado salvo anulado. Así una re-importación no crea borradores de
            # documentos ya contabilizados. Si el total no calza se informa para revisar.
            existing = self.find_existing_purchase_document(doc_type, code, folio, doc.get('rut'))
            if existing:
                if self._mismo_total(existing, doc):
                    self._mark_matched_sii(existing)
                    return (existing, 'skipped_duplicate')
                _logger.warning(
                    'Compra SII %s-%s (RUT %s) ya existe en Odoo (%s) con otro total: no se crea.',
                    code, folio, doc.get('rut'), existing.name)
                return (existing, 'skipped_conflict')

        # Boletas sin RUT de receptor (o con el genérico 66.666.666-6): a nombre
        # de "Consumidor Final Anónimo".
        rut_norm = self.normalize_rut(doc.get('rut'))
        if es_venta and code in BOLETA_CODES and rut_norm in ('', RUT_CONSUMIDOR_FINAL):
            partner = self.get_consumidor_final_anonimo()
        else:
            partner = self.find_or_create_partner(
                doc.get('rut'),
                doc.get('partner_name'),
                is_supplier=(direction == 'purchase' or is_bhe),
            )

        invoice_lines = []
        if is_bhe:
            # En BHE, el monto bruto es amount_net y la retención viene en amount_tax
            gross_amount = amount_net or amount_total
            amount_retained = abs(self.parse_amount(doc.get('amount_tax', 0.0)))
            # Aplicar impuesto de retención SOLO cuando la boleta efectivamente tiene monto retenido > 0
            # (ej: Conservador de Bienes Raíces o prestadores sin retención vienen con Retenido = 0)
            if amount_retained > 0 and company.sii_bhe_retention_tax_id:
                bhe_taxes = [Command.set([company.sii_bhe_retention_tax_id.id])]
            else:
                bhe_taxes = [Command.clear()]
            invoice_lines.append(Command.create({
                'name': f'Boleta de Honorarios N° {folio} - {partner.name}',
                'account_id': default_account.id,
                'quantity': 1.0,
                'price_unit': gross_amount,
                'tax_ids': bhe_taxes,
            }))
        else:
            vat_tax = company.sii_purchase_vat_tax_id if direction == 'purchase' else company.sii_sale_vat_tax_id
            if amount_net > 0:
                tax_cmds = [Command.set([vat_tax.id])] if vat_tax else []
                invoice_lines.append(Command.create({
                    'name': f'Doc SII {code} Folio {folio} (Monto Afecto)',
                    'account_id': default_account.id,
                    'quantity': 1.0,
                    'price_unit': amount_net,
                    'tax_ids': tax_cmds,
                }))
            if amount_exempt > 0:
                invoice_lines.append(Command.create({
                    'name': f'Doc SII {code} Folio {folio} (Monto Exento)',
                    'account_id': default_account.id,
                    'quantity': 1.0,
                    'price_unit': amount_exempt,
                    'tax_ids': [Command.clear()],
                }))

        inv_date = doc.get('date') or fields.Date.context_today(self)
        move_vals = {
            'move_type': move_type,
            'company_id': company.id,
            'journal_id': journal.id,
            'partner_id': partner.id,
            'invoice_date': inv_date,
            'date': inv_date,
            'l10n_latam_document_type_id': doc_type.id,
            'l10n_latam_document_number': folio,
            'ref': f'SII {code}-{folio}',
            'invoice_line_ids': invoice_lines,
        }

        # Folio Correlativo (etiqueta) según el rango del número.
        if es_venta and 'x_studio_folio_correlativo' in Move._fields:
            tag = self.get_correlativo_tag(code, folio)
            if tag:
                move_vals['x_studio_folio_correlativo'] = [Command.set(tag.ids)]

        # Compatibilidad con campo custom de oulalab_bo_sync si está instalado
        if 'x_bo_sii_status' in Move._fields:
            move_vals['x_bo_sii_status'] = 'matched_sii'
            move_vals['x_bo_tax_last_sync_at'] = fields.Datetime.now()

        move = Move.create(move_vals)
        if auto_post:
            move.action_post()
        return (move, 'created')

    @api.model
    def fetch_simpleapi_rcv(self, direction, month, year):
        """
        Consulta el RCV mensual usando SimpleAPI-RCV (variante Clave SII).
        Endpoint: POST {base_url}/api/RCVEmpresas/{compras|ventas}/{mes}/{anio}
        """
        company = self.env.company
        if company.sii_api_provider != 'simpleapi':
            raise UserError(_('Configure SimpleAPI-RCV en Ajustes de Contabilidad para usar la sincronización por API.'))
        if not all([company.sii_api_key, company.sii_auth_rut, company.sii_auth_password, company.vat]):
            raise UserError(_('Faltan credenciales de SimpleAPI / SII o el RUT de la compañía en Ajustes.'))

        endpoint_type = 'compras' if direction == 'purchase' else 'ventas'
        url = f"{company.sii_api_base_url.rstrip('/')}/api/RCVEmpresas/{endpoint_type}/{int(month):02d}/{int(year)}"

        config = {
            'RutEmpresa': self.normalize_rut(company.vat),
            'RutUsuario': self.normalize_rut(company.sii_auth_rut),
            'PasswordSII': company.sii_auth_password,
            'Ambiente': 1,            # 1 = producción, 0 = certificación
            'ProcesaBoletas': True,
        }
        # SimpleAPI-RCV espera multipart/form-data: la API Key y el JSON de la
        # consulta (campo 'input') van como campos del formulario, no como header
        # Authorization ni cuerpo application/json. Pasar files= fuerza multipart.
        files = {
            'apikey': (None, company.sii_api_key),
            'input': (None, json.dumps(config)),
        }

        try:
            resp = requests.post(url, files=files, timeout=60)
            resp.raise_for_status()
            data = resp.json()
        except requests.RequestException as exc:
            _logger.exception('Error consultando SimpleAPI-RCV: %s', exc)
            raise UserError(_('Error al conectar con SimpleAPI-RCV: %s') % str(exc))

        # SimpleAPI retorna bloques como compras.detalleCompras o ventas.detalleVentas
        items = []
        if direction == 'purchase':
            raw_list = (data.get('compras') or {}).get('detalleCompras') or data.get('detalleCompras') or []
        else:
            raw_list = (data.get('ventas') or {}).get('detalleVentas') or data.get('detalleVentas') or []

        for row in raw_list:
            items.append({
                'doc_type_code': str(row.get('tipoDTEString') or row.get('tipoDoc') or ''),
                'folio': str(row.get('folio') or ''),
                'rut': row.get('rutProveedor') or row.get('rutCliente') or '',
                'partner_name': row.get('razonSocial') or '',
                'date': self.parse_sii_date(row.get('fechaDocto')),
                'amount_exempt': row.get('montoExento', 0),
                'amount_net': row.get('montoNeto', 0),
                'amount_tax': row.get('montoIvaRecuperable') or row.get('montoIva', 0),
                'amount_total': row.get('montoTotal', 0),
                'is_bhe': False,
            })
        return items

    @api.model
    def _cron_sync_sii_rcv_current_month(self):
        """Acción planificada para descargar RCV de Compras y Ventas del mes en curso vía SimpleAPI."""
        today = fields.Date.context_today(self)
        companies = self.env['res.company'].search([('sii_api_provider', '=', 'simpleapi')])
        for company in companies:
            svc = self.with_company(company)
            for direction in ('purchase', 'sale'):
                try:
                    docs = svc.fetch_simpleapi_rcv(direction, today.month, today.year)
                    created = 0
                    conflictos = 0
                    for d in docs:
                        _move, status = svc.create_move_from_sii_dict(d, direction=direction, auto_post=False)
                        if status == 'created':
                            created += 1
                        elif status == 'skipped_conflict':
                            conflictos += 1
                    _logger.info(
                        'Cron SII RCV (%s) compañía %s: %d documentos creados, %d ya en Odoo con otra fecha o total.',
                        direction, company.name, created, conflictos,
                    )
                except Exception as exc:
                    _logger.error('Error en cron SII RCV (%s) para %s: %s', direction, company.name, exc)
