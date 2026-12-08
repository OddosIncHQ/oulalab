import base64
import io
import zipfile
import xml.etree.ElementTree as ET

from odoo import Command, fields, models, _
from odoo.exceptions import UserError


def _strip_ns(tag):
    return tag.split('}', 1)[-1] if '}' in tag else tag


def _find_child(elem, name):
    if elem is None:
        return None
    for child in elem:
        if _strip_ns(child.tag) == name:
            return child
    return None


def _find_children(elem, name):
    if elem is None:
        return []
    return [child for child in elem if _strip_ns(child.tag) == name]


def _get_text(elem, *path, default=''):
    curr = elem
    for part in path:
        curr = _find_child(curr, part)
        if curr is None:
            return default
    return (curr.text or '').strip()


class DteXmlImportWizard(models.TransientModel):
    _name = 'dte.xml.import.wizard'
    _description = 'Asistente de Recepción de DTE Recibidos (XML / ZIP)'

    file_data = fields.Binary(string='Archivo XML (EnvioDTE / DTE) o ZIP', required=True)
    file_name = fields.Char(string='Nombre de Archivo')
    validate_receiver_rut = fields.Boolean(
        string='Validar que RUT Receptor coincida con mi Empresa',
        default=True,
        help='Omite DTEs cuyo RUTReceptor no coincida con el RUT de la compañía actual.',
    )
    auto_post = fields.Boolean(
        string='Publicar Facturas Automáticamente',
        default=False,
    )

    def _extract_xml_payloads(self, raw_bytes, filename):
        """Retorna lista de tuplas (nombre_archivo, xml_bytes) soportando .xml o .zip."""
        if (filename or '').lower().endswith('.zip') or raw_bytes[:2] == b'PK':
            payloads = []
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                for info in zf.infolist():
                    if not info.is_dir() and info.filename.lower().endswith('.xml'):
                        payloads.append((info.filename, zf.read(info.filename)))
            if not payloads:
                raise UserError(_('El archivo ZIP no contiene archivos .xml.'))
            return payloads
        return [(filename or 'dte.xml', raw_bytes)]

    def _parse_xml_root(self, xml_bytes):
        # El SII exige ISO-8859-1, aunque algunos emisores envían UTF-8
        try:
            return ET.fromstring(xml_bytes)
        except ET.ParseError:
            for enc in ('iso-8859-1', 'utf-8-sig', 'utf-8', 'latin-1'):
                try:
                    text = xml_bytes.decode(enc)
                    return ET.fromstring(text.encode('utf-8'))
                except Exception:
                    continue
        raise UserError(_('No se pudo interpretar el archivo XML del DTE.'))

    def _iter_dte_elements(self, root):
        root_name = _strip_ns(root.tag)
        if root_name == 'DTE':
            return [root]
        dtes = []
        for elem in root.iter():
            if _strip_ns(elem.tag) == 'DTE':
                dtes.append(elem)
        return dtes

    def _bhe_doc_from_datos(self, root, svc):
        """BHE individual del SII (raíz <datos>, tipodoc 66): devuelve el dict
        normalizado para create_move_from_sii_dict, o None si el XML no es una BHE.

        La retención la aplica el RECEPTOR (nosotros) solo cuando el emisor NO
        retuvo (retieneEmisor = 'N'); si retuvo ('S'), no se contabiliza retención
        de nuestro lado.
        """
        if _strip_ns(root.tag) != 'datos':
            return None
        folio = _get_text(root, 'numeroBoleta')
        rut_emisor = _get_text(root, 'rutEmisor')
        dv_emisor = _get_text(root, 'dvEmisor')
        if not folio or not rut_emisor:
            return None
        rut = f'{rut_emisor}-{dv_emisor}' if dv_emisor != '' else rut_emisor
        retiene_emisor = _get_text(root, 'retieneEmisor').strip().upper()
        bruto = _get_text(root, 'totalHonorarios')
        retencion = _get_text(root, 'impuestoHonorarios')
        liquido = _get_text(root, 'liquidoHonorarios')
        amount_tax = retencion if retiene_emisor == 'N' else '0'
        fecha = _get_text(root, 'fechaBoleta')
        if len(fecha) == 8 and fecha.isdigit():
            fecha = f'{fecha[:4]}-{fecha[4:6]}-{fecha[6:8]}'
        return {
            'doc_type_code': '71',
            'folio': folio,
            'rut': rut,
            'partner_name': _get_text(root, 'nombreEmisor'),
            'date': svc.parse_sii_date(fecha),
            'amount_exempt': 0.0,
            'amount_net': bruto,
            'amount_tax': amount_tax,
            'amount_total': bruto or liquido,
            'is_bhe': True,
        }

    def action_import_dte_xml(self):
        self.ensure_one()
        company = self.env.company
        svc = self.env['sii.import.service']
        Move = self.env['account.move']

        journal = company.sii_purchase_journal_id
        default_account = company.sii_default_expense_account_id
        if not journal or not default_account:
            raise UserError(
                _('Configure el Diario de Compras SII y la Cuenta de Gasto por Defecto en Ajustes de Contabilidad.')
            )

        company_rut = svc.normalize_rut(company.vat)
        raw_bytes = base64.b64decode(self.file_data)
        xml_files = self._extract_xml_payloads(raw_bytes, self.file_name)

        created_moves = Move.browse()
        skipped_dup = 0
        skipped_wrong_rut = 0

        for fname, xbytes in xml_files:
            root = self._parse_xml_root(xbytes)

            # BHE individual (raíz <datos>, honorarios): ruta distinta a la de DTE.
            bhe_doc = self._bhe_doc_from_datos(root, svc)
            if bhe_doc is not None:
                if self.validate_receiver_rut:
                    rut_recep = svc.normalize_rut(
                        f"{_get_text(root, 'rutReceptor')}-{_get_text(root, 'dvReceptor')}"
                    )
                    if company_rut and rut_recep and rut_recep != company_rut:
                        skipped_wrong_rut += 1
                        continue
                move, status = svc.create_move_from_sii_dict(
                    bhe_doc, direction='purchase', auto_post=self.auto_post
                )
                if status == 'created' and move:
                    created_moves |= move
                elif status == 'skipped_duplicate':
                    skipped_dup += 1
                continue

            dte_nodes = self._iter_dte_elements(root)

            for dte in dte_nodes:
                doc = _find_child(dte, 'Documento')
                if doc is None:
                    continue
                enc = _find_child(doc, 'Encabezado')
                if enc is None:
                    continue

                id_doc = _find_child(enc, 'IdDoc')
                emisor = _find_child(enc, 'Emisor')
                receptor = _find_child(enc, 'Receptor')
                totales = _find_child(enc, 'Totales')

                tipo_dte = _get_text(id_doc, 'TipoDTE')
                folio = _get_text(id_doc, 'Folio')
                fch_emis = _get_text(id_doc, 'FchEmis')
                fch_venc = _get_text(id_doc, 'FchVenc')

                rut_emisor = _get_text(emisor, 'RUTEmisor')
                rzn_emisor = _get_text(emisor, 'RznSoc')
                rut_recep = svc.normalize_rut(_get_text(receptor, 'RUTRecep'))

                if not tipo_dte or not folio or not rut_emisor:
                    continue

                if self.validate_receiver_rut and company_rut and rut_recep and rut_recep != company_rut:
                    skipped_wrong_rut += 1
                    continue

                partner = svc.find_or_create_partner(rut_emisor, rzn_emisor, is_supplier=True)
                doc_type = svc.get_document_type(tipo_dte)
                formatted_number = folio.zfill(6) if folio.isdigit() and len(folio) < 6 else folio

                # Control de duplicados por 'ref' (campo almacenado). En Odoo 19
                # 'l10n_latam_document_number' es computado NO almacenado y no puede
                # usarse en search() (ValueError SQL). El create fija
                # ref = 'DTE <tipo>-<folio>'.
                existing = Move.search([
                    ('company_id', '=', company.id),
                    ('partner_id', '=', partner.id),
                    ('l10n_latam_document_type_id', '=', doc_type.id),
                    ('ref', '=', f'DTE {tipo_dte}-{folio}'),
                    ('state', '!=', 'cancel'),
                ], limit=1)
                if existing:
                    skipped_dup += 1
                    continue

                move_type = 'in_refund' if tipo_dte == '61' else 'in_invoice'
                vat_tax = company.sii_purchase_vat_tax_id
                is_exempt_doc = tipo_dte in ('34', '41')

                # Construir líneas de factura desde <Detalle>
                invoice_lines = []
                detalles = _find_children(doc, 'Detalle')
                for det in detalles:
                    nmb = _get_text(det, 'NmbItem')
                    dsc = _get_text(det, 'DscItem')
                    line_name = f'{nmb} - {dsc}'.strip(' -') if dsc and dsc != nmb else (nmb or f'DTE {tipo_dte} Folio {folio}')
                    qty = svc.parse_amount(_get_text(det, 'QtyItem', default='1')) or 1.0
                    prc = svc.parse_amount(_get_text(det, 'PrcItem', default='0'))
                    monto_item = svc.parse_amount(_get_text(det, 'MontoItem', default='0'))
                    desc_pct = svc.parse_amount(_get_text(det, 'DescuentoPct', default='0'))
                    ind_exe = _get_text(det, 'IndExe')

                    if prc == 0.0 and monto_item != 0.0:
                        prc = monto_item / qty

                    line_is_exempt = is_exempt_doc or ind_exe in ('1', '2', '6')
                    tax_cmds = [Command.clear()] if line_is_exempt else ([Command.set([vat_tax.id])] if vat_tax else [])

                    invoice_lines.append(Command.create({
                        'name': line_name[:255],
                        'account_id': default_account.id,
                        'quantity': qty,
                        'price_unit': prc,
                        'discount': desc_pct,
                        'tax_ids': tax_cmds,
                    }))

                # Fallback si el XML no trae <Detalle>
                if not invoice_lines:
                    mnt_neto = svc.parse_amount(_get_text(totales, 'MntNeto', default='0'))
                    mnt_exe = svc.parse_amount(_get_text(totales, 'MntExe', default='0'))
                    if mnt_neto > 0:
                        invoice_lines.append(Command.create({
                            'name': f'DTE {tipo_dte} Folio {folio} (Afecto)',
                            'account_id': default_account.id,
                            'quantity': 1.0,
                            'price_unit': mnt_neto,
                            'tax_ids': [Command.set([vat_tax.id])] if vat_tax else [],
                        }))
                    if mnt_exe > 0:
                        invoice_lines.append(Command.create({
                            'name': f'DTE {tipo_dte} Folio {folio} (Exento)',
                            'account_id': default_account.id,
                            'quantity': 1.0,
                            'price_unit': mnt_exe,
                            'tax_ids': [Command.clear()],
                        }))

                inv_date = svc.parse_sii_date(fch_emis)
                move_vals = {
                    'move_type': move_type,
                    'company_id': company.id,
                    'journal_id': journal.id,
                    'partner_id': partner.id,
                    'invoice_date': inv_date,
                    'date': inv_date,
                    'l10n_latam_document_type_id': doc_type.id,
                    'l10n_latam_document_number': folio,
                    'ref': f'DTE {tipo_dte}-{folio}',
                    'invoice_line_ids': invoice_lines,
                }
                if fch_venc:
                    move_vals['invoice_date_due'] = svc.parse_sii_date(fch_venc)
                if 'l10n_cl_dte_acceptation_status' in Move._fields:
                    move_vals['l10n_cl_dte_acceptation_status'] = 'received'

                move = Move.create(move_vals)

                # Adjuntar XML original al documento (y vincular l10n_cl_dte_file si existe)
                dte_xml_bytes = ET.tostring(dte, encoding='iso-8859-1', xml_declaration=True)
                att = self.env['ir.attachment'].create({
                    'name': f'DTE_{tipo_dte}_{folio}_{svc.normalize_rut(rut_emisor)}.xml',
                    'type': 'binary',
                    'datas': base64.b64encode(dte_xml_bytes),
                    'res_model': 'account.move',
                    'res_id': move.id,
                    'mimetype': 'application/xml',
                })
                if 'l10n_cl_dte_file' in Move._fields:
                    move.l10n_cl_dte_file = att.id

                if self.auto_post:
                    move.action_post()
                created_moves |= move

        if not created_moves:
            raise UserError(
                _(
                    'No se crearon facturas nuevas. Duplicados omitidos: %d | RUT Receptor distinto omitidos: %d.'
                ) % (skipped_dup, skipped_wrong_rut)
            )

        return {
            'type': 'ir.actions.act_window',
            'name': _('DTE Recibidos Importados (%d nuevos, %d duplicados)') % (len(created_moves), skipped_dup),
            'res_model': 'account.move',
            'view_mode': 'list,form',
            'domain': [('id', 'in', created_moves.ids)],
        }
