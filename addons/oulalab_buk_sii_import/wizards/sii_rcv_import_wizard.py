import base64
import csv
import html
import io
from html.parser import HTMLParser

from odoo import fields, models, _
from odoo.exceptions import UserError


class _SiiBheHtmlTableParser(HTMLParser):
    """Parser para el Informe Mensual de Boletas de Honorarios Recibidas del SII (.xls HTML)."""

    def __init__(self):
        super().__init__()
        self.in_tr = False
        self.in_td = False
        self.current_row = []
        self.current_cell = []
        self.rows = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t == 'tr':
            self.in_tr = True
            self.current_row = []
        elif t in ('td', 'th') and self.in_tr:
            self.in_td = True
            self.current_cell = []

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ('td', 'th') and self.in_td:
            text = ''.join(self.current_cell).replace('\xa0', ' ')
            text = ' '.join(text.split())
            self.current_row.append(text)
            self.in_td = False
        elif t == 'tr' and self.in_tr:
            if self.current_row:
                self.rows.append(self.current_row)
            self.in_tr = False

    def handle_data(self, data):
        if self.in_td:
            self.current_cell.append(data)

    def handle_entityref(self, name):
        if self.in_td:
            self.current_cell.append(html.unescape(f'&{name};'))

    def handle_charref(self, name):
        if self.in_td:
            self.current_cell.append(html.unescape(f'&#{name};'))


class SiiRcvImportWizard(models.TransientModel):
    _name = 'sii.rcv.import.wizard'
    _description = 'Asistente de Importación SII (RCV Compras/Ventas y BHE)'

    source_mode = fields.Selection(
        [
            ('csv', 'Archivo descargado del SII (CSV RCV / XLS Honorarios)'),
            ('api', 'Consulta directa vía API (SimpleAPI-RCV)'),
        ],
        string='Origen de Datos',
        default='csv',
        required=True,
    )
    import_type = fields.Selection(
        [
            ('purchase', 'RCV Compras (Facturas / NC / ND Proveedores)'),
            ('sale', 'RCV Ventas (Facturas / NC / ND Clientes)'),
            ('bhe', 'Boletas de Honorarios Recibidas (file_informeMensualREC.xls)'),
        ],
        string='Tipo de Registro',
        default='purchase',
        required=True,
    )
    file_data = fields.Binary(string='Archivo SII (.csv / .xls)')
    file_name = fields.Char(string='Nombre de Archivo')

    api_month = fields.Selection(
        [(str(m), f'{m:02d}') for m in range(1, 13)],
        string='Mes',
        default=lambda self: str(fields.Date.context_today(self).month),
    )
    api_year = fields.Integer(
        string='Año',
        default=lambda self: fields.Date.context_today(self).year,
    )
    auto_post = fields.Boolean(
        string='Publicar Documentos Automáticamente',
        default=False,
    )

    def _decode_bytes(self, raw_bytes, prefer_latin1=False):
        encodings = ('latin-1', 'cp1252', 'utf-8-sig', 'utf-8') if prefer_latin1 else ('utf-8-sig', 'utf-8', 'latin-1', 'cp1252')
        for encoding in encodings:
            try:
                return raw_bytes.decode(encoding)
            except UnicodeDecodeError:
                continue
        raise UserError(_('No se pudo decodificar el archivo del SII (UTF-8 / Latin-1).'))

    def _parse_bhe_html_xls(self, text):
        """
        Parsea la tabla HTML de file_informeMensualREC.xls del SII:
        Columnas:
        0: N°, 1: Fecha, 2: Estado, 3: Fecha Anulación, 4: Rut,
        5: Nombre o Razón Social, 6: Soc. Prof., 7: Brutos, 8: Retenido, 9: Pagado
        """
        svc = self.env['sii.import.service']
        parser = _SiiBheHtmlTableParser()
        parser.feed(text)

        docs = []
        skipped_cancelled = 0
        for row in parser.rows:
            if len(row) < 10:
                continue
            folio = row[0].strip()
            if not folio.isdigit():
                continue

            estado = row[2].strip().upper()
            if estado != 'VIGENTE':
                skipped_cancelled += 1
                continue

            fecha_str = row[1].strip()
            rut = row[4].strip()
            partner_name = row[5].strip()
            bruto = row[7].strip()
            retenido = row[8].strip()
            pagado = row[9].strip()

            if not rut:
                continue

            docs.append({
                'doc_type_code': '71',
                'folio': folio,
                'rut': rut,
                'partner_name': partner_name,
                'date': svc.parse_sii_date(fecha_str),
                'amount_exempt': 0.0,
                'amount_net': bruto,
                'amount_tax': retenido,
                'amount_total': pagado or bruto,
                'is_bhe': True,
            })
        return docs, skipped_cancelled

    def _parse_rcv_csv(self, text, import_type):
        """
        Parsea CSV del SII manejando el punto y coma final (trailing semicolon)
        que el portal del SII agrega en las filas de datos.
        """
        svc = self.env['sii.import.service']
        reader = csv.reader(io.StringIO(text, newline=''), delimiter=';')
        rows = list(reader)
        if len(rows) < 2:
            raise UserError(_('El archivo CSV no contiene registros.'))

        headers = [h.strip() for h in rows[0]]
        col_idx = {h.lower(): i for i, h in enumerate(headers)}

        def get_val(row, *possible_keys):
            for k in possible_keys:
                idx = col_idx.get(k.lower())
                if idx is not None and idx < len(row):
                    return row[idx].strip()
            return ''

        docs = []
        skipped_cancelled = 0
        for row in rows[1:]:
            if not row or not any(cell.strip() for cell in row):
                continue

            if import_type == 'bhe':
                estado = get_val(row, 'Estado').upper()
                if estado and estado != 'VIGENTE':
                    skipped_cancelled += 1
                    continue
                folio = get_val(row, 'N°', 'Nro. Boleta', 'Folio', 'Numero')
                rut = get_val(row, 'Rut', 'RUT Emisor', 'RUT', 'RUT Prestador')
                partner_name = get_val(row, 'Nombre o Razón Social', 'Nombre Emisor', 'Razon Social')
                date_str = get_val(row, 'Fecha', 'Fecha Boleta', 'Fecha Emisión', 'Fecha Docto')
                bruto = get_val(row, 'Brutos', 'Total Honorarios', 'Monto Bruto', 'Honorarios Brutos')
                retenido = get_val(row, 'Retenido', 'Retención', 'Monto Retenido')
                pagado = get_val(row, 'Pagado', 'Total Líquido', 'Monto Liquido', 'Monto Total')
                if not folio or not rut:
                    continue
                docs.append({
                    'doc_type_code': '71',
                    'folio': folio,
                    'rut': rut,
                    'partner_name': partner_name,
                    'date': svc.parse_sii_date(date_str),
                    'amount_exempt': 0.0,
                    'amount_net': bruto,
                    'amount_tax': retenido,
                    'amount_total': pagado or bruto,
                    'is_bhe': True,
                })
            else:
                doc_type_code = get_val(row, 'Tipo Doc')
                folio = get_val(row, 'Folio')
                # 'RUT Receptor': así viene el RUT en el detalle de boletas (39/41)
                # que el SII entrega por Descargas Diferidas (RCV_VENTA_BOLETAS_*).
                rut = get_val(row, 'RUT Proveedor', 'Rut cliente', 'RUT Emisor', 'RUT Receptor')
                partner_name = get_val(row, 'Razon Social', 'Razón Social')
                date_str = get_val(row, 'Fecha Docto')
                exempt = get_val(row, 'Monto Exento')
                net = get_val(row, 'Monto Neto')
                iva = get_val(row, 'Monto IVA Recuperable', 'Monto IVA')
                total = get_val(row, 'Monto Total', 'Monto total')
                if not doc_type_code or not folio:
                    continue
                docs.append({
                    'doc_type_code': doc_type_code,
                    'folio': folio,
                    'rut': rut,
                    'partner_name': partner_name,
                    'date': svc.parse_sii_date(date_str),
                    'amount_exempt': exempt,
                    'amount_net': net,
                    'amount_tax': iva,
                    'amount_total': total,
                    'is_bhe': False,
                })
        return docs, skipped_cancelled

    def action_import_sii(self):
        self.ensure_one()
        svc = self.env['sii.import.service']
        skipped_cancelled = 0

        if self.source_mode == 'csv':
            if not self.file_data:
                raise UserError(_('Debe subir un archivo exportado del SII (.csv o .xls).'))
            raw_bytes = base64.b64decode(self.file_data)
            # Detectar si el archivo es HTML (.xls descargado del SII para BHE)
            sniff = raw_bytes[:512].lower()
            is_html_table = b'<table' in sniff or b'<tr' in sniff
            if self.import_type == 'bhe' and is_html_table:
                text = self._decode_bytes(raw_bytes, prefer_latin1=True)
                docs, skipped_cancelled = self._parse_bhe_html_xls(text)
            else:
                text = self._decode_bytes(raw_bytes, prefer_latin1=False)
                docs, skipped_cancelled = self._parse_rcv_csv(text, self.import_type)
        else:
            if self.import_type == 'bhe':
                raise UserError(_('La consulta automática API está implementada para RCV Compras y Ventas. Para BHE suba el archivo file_informeMensualREC.xls del SII.'))
            docs = svc.fetch_simpleapi_rcv(self.import_type, int(self.api_month), self.api_year)

        if not docs:
            raise UserError(_('No se encontraron documentos vigentes válidos para importar.'))

        direction = 'sale' if self.import_type == 'sale' else 'purchase'
        created_moves = self.env['account.move']
        # Documentos cuyo número ya está en Odoo pero con otra fecha o total: no se
        # crean y se muestran en la lista para revisarlos.
        conflict_moves = self.env['account.move']
        skipped_dup = 0
        skipped_zero = 0

        for doc in docs:
            move, status = svc.create_move_from_sii_dict(
                doc, direction=direction, auto_post=self.auto_post
            )
            if status == 'created' and move:
                created_moves |= move
            elif status == 'skipped_duplicate':
                skipped_dup += 1
            elif status == 'skipped_conflict' and move:
                conflict_moves |= move
            elif status == 'skipped_zero':
                skipped_zero += 1

        if not created_moves and not conflict_moves:
            raise UserError(
                _(
                    'No se crearon documentos nuevos. Duplicados omitidos: %d | Anuladas omitidas: %d | Monto 0 omitidos: %d.'
                ) % (skipped_dup, skipped_cancelled, skipped_zero)
            )

        return {
            'type': 'ir.actions.act_window',
            'name': _('Documentos SII Importados (%d nuevos, %d duplicados, %d ya en Odoo con otra fecha o total, %d anuladas omitidas)') % (
                len(created_moves), skipped_dup, len(conflict_moves), skipped_cancelled
            ),
            'res_model': 'account.move',
            'view_mode': 'list,form',
            'domain': [('id', 'in', (created_moves | conflict_moves).ids)],
        }
