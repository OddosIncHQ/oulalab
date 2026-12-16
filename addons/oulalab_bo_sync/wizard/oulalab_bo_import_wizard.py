import base64
import csv
import gzip
import io
import json
from odoo import fields, models
from odoo.exceptions import UserError

try:
    import openpyxl
except ImportError:
    openpyxl = None


class OulalabBoImportWizard(models.TransientModel):
    _name = 'oulalab.bo.import.wizard'
    _description = 'Asistente de Importación CSV / Excel BackOffice & Mercado Pago OulaLab'

    ORDER_FILTER_TYPES = ('orders', 'rentals', 'inventory_reservations', 'return_orders')

    csv_file = fields.Binary(string='Archivo (.csv o .xlsx Mercado Pago)', required=True)
    file_name = fields.Char(string='Nombre del Archivo')
    entity_type = fields.Selection(
        [
            ('auto', 'Detectar automáticamente según columnas'),
            ('plans', '1. Planes BO (plans-*.csv -> oulalab.bo.plan.map)'),
            ('categories', '2. Categorías (categories-*.csv -> product.category)'),
            ('brands', '3. Marcas (brands-*.csv -> res.partner / product.tag)'),
            ('collections', '4. Colecciones (collections-*.csv -> product.tag)'),
            ('colors', '5. Colores (colors-*.csv -> product.tag)'),
            ('occasions', '6. Ocasiones (occasions-*.csv -> product.tag)'),
            ('garments', '7. Prendas Maestras (garments-*.csv -> product.template)'),
            ('inventory', '8. Inventario / Variantes SKU (inventory-*.csv -> product.template)'),
            ('customers', '9. Clientes (customers-*.csv -> res.partner)'),
            ('leads', '10. Leads (leads-*.csv -> crm.lead)'),
            ('appointments', '11. Citas Showroom (appointments-*.csv -> calendar.event)'),
            ('subscriptions', '12. Suscripciones -> Contrato OULAPLAN (sale.order)'),
            ('payments', '13. Pagos BO -> Contrato OULAPLAN (sale.order)'),
            # Sin esta opción la carga diaria descartaba mp_preapproval-*.csv: al asignar
            # el tipo detectado, Odoo rechazaba el valor y el archivo quedaba omitido.
            ('mp_preapproval', '13b. Preapprovals Mercado Pago (mp_preapproval-*.csv -> estado real)'),
            ('mercadopago_sales', '14. Ventas Mercado Pago (.xlsx/.csv) -> Conciliación OULAPLAN'),
            ('rentals', '15. Órdenes de Alquiler -> RO/STKOUT/BTL (sale.order)'),
            ('orders', '16. Detalle Pedidos / Ítems -> RO/STKOUT/BTL (sale.order)'),
            ('inventory_reservations', '17. Reservas de Inventario -> RO/STKOUT/BTL (sale.order)'),
            ('return_orders', '18. Órdenes de Devolución -> RO/STKOUT/BTL (sale.order)'),
            ('btl_bookings', '19. Reservas Book The Look (btl-bookings-*.csv -> BTL-RO)'),
            # SII RCV y documentos tributarios MP se importan ahora en el módulo
            # 'oulalab_buk_sii_import' (una sola capa contable).
        ],
        string='Tipo de Registro',
        default='auto',
        required=True,
    )
    execution_mode = fields.Selection(
        [
            ('review', 'Revisar cambios e incongruencias antes de registrar en Odoo (Recomendado)'),
            ('direct', 'Registrar directamente en Odoo sin revisión previa'),
        ],
        string='Modo de Procesamiento',
        default='review',
        required=True,
    )
    auto_create_partner_from_lead = fields.Boolean(
        string='Crear Contacto automáticamente si el Lead no existe en Clientes',
        default=False,
    )
    only_update_existing = fields.Boolean(
        string='Solo actualizar registros existentes en Odoo (No crear nuevos)',
        default=False,
        help='Ideal para cargas históricas del BO: vincula y actualiza los registros que ya existen en Odoo '
             '(sin tocar las prendas reales ya cargadas manualmente en órdenes de alquiler), y omite cualquier fila que intentaría crear un registro nuevo.',
    )

    def _decode_xlsx_mercadopago(self, raw_bytes):
        """Lee planillas de Mercado Pago en .xlsx, .xls, HTML o CSV/TSV disfrazado."""
        if openpyxl:
            try:
                wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True, read_only=True)
                ws = wb['Ventas'] if 'Ventas' in wb.sheetnames else wb.active
                header_row_idx = None
                headers = []
                rows = []
                for idx, row_vals in enumerate(ws.iter_rows(values_only=True), start=1):
                    cleaned = [str(v).strip() if v is not None else '' for v in row_vals]
                    if header_row_idx is None:
                        if ('Número de operación' in cleaned and 'Referencia externa' in cleaned) or (
                            'Folio' in cleaned and 'Monto Total' in cleaned and 'Enviado SII' in cleaned
                        ):
                            header_row_idx = idx
                            headers = cleaned
                        continue
                    if not any(cleaned):
                        continue
                    row_dict = {
                        headers[i]: (cleaned[i] if i < len(cleaned) else '')
                        for i in range(len(headers))
                        if headers[i]
                    }
                    rows.append((idx, row_dict))
                wb.close()
                if headers:
                    return [h for h in headers if h], rows
            except Exception:
                pass

        # Fallback 1: pandas (.xls / .xlsx / tablas HTML)
        try:
            import pandas as pd

            for engine in (None, 'xlrd', 'openpyxl'):
                try:
                    df = pd.read_excel(io.BytesIO(raw_bytes), engine=engine)
                    if df is not None and not df.empty:
                        df = df.fillna('')
                        headers = [str(c).strip() for c in df.columns if str(c).strip()]
                        parsed_rows = []
                        for idx, row in df.iterrows():
                            row_dict = {h: str(row.get(h, '')).strip() for h in headers}
                            if any(v != '' for v in row_dict.values()):
                                parsed_rows.append((int(idx) + 2, row_dict))
                        if headers and parsed_rows:
                            return headers, parsed_rows
                except Exception:
                    continue
        except Exception:
            pass

        # Fallback 2: texto plano (CSV / TSV / punto y coma)
        text = None
        for enc in ('utf-8-sig', 'utf-8', 'latin-1', 'cp1252'):
            try:
                text = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue

        if text is not None:
            sample = text[:4096]
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=',;\t|')
            except csv.Error:
                dialect = csv.excel
            reader = csv.DictReader(io.StringIO(text, newline=''), dialect=dialect)
            if reader.fieldnames:
                headers = [h.strip() for h in reader.fieldnames if h and h.strip()]
                parsed_rows = []
                for idx, row in enumerate(reader, start=2):
                    clean = {h: (row.get(h) or '').strip() for h in headers}
                    if any(v != '' for v in clean.values()):
                        parsed_rows.append((idx, clean))
                if headers and parsed_rows:
                    return headers, parsed_rows

        raise UserError(
            f"No se pudo leer el archivo '{self.file_name or 'MercadoPago.xlsx'}' "
            "(formato no reconocido o archivo vacío/protegido)."
        )

    def _decode_input_file(self):
        if not self.csv_file:
            raise UserError('Debe seleccionar un archivo CSV o XLSX válido.')
        raw_bytes = base64.b64decode(self.csv_file)
        fname = (self.file_name or '').lower()

        if fname.endswith('.gz') or raw_bytes[:2] == b'\x1f\x8b':
            raw_bytes = gzip.decompress(raw_bytes)
            fname = fname[:-3] if fname.endswith('.gz') else fname

        if fname.endswith('.xlsx') or fname.endswith('.xls') or raw_bytes[:2] == b'PK':
            return self._decode_xlsx_mercadopago(raw_bytes)

        for encoding in ('utf-8-sig', 'utf-8', 'latin-1'):
            try:
                text = raw_bytes.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise UserError('No se pudo decodificar el archivo CSV. Verifique que esté en UTF-8.')

        first_line = ''
        for line in text.splitlines():
            if line.strip():
                first_line = line
                break

        delimiter = ';' if first_line.count(';') > first_line.count(',') else ','
        reader = csv.DictReader(io.StringIO(text, newline=''), delimiter=delimiter)
        if not reader.fieldnames:
            raise UserError('El archivo CSV no contiene encabezados.')

        headers = [h.strip() for h in reader.fieldnames if h and h.strip()]
        rows = []
        for idx, raw_row in enumerate(reader, start=2):
            clean_row = {}
            for k, v in raw_row.items():
                if not k:
                    continue
                clean_k = k.strip()
                clean_v = v.strip() if isinstance(v, str) else ('' if v is None else str(v).strip())
                clean_row[clean_k] = clean_v
            if any(clean_row.values()):
                rows.append((idx, clean_row))
        return headers, rows

    def _detect_entity_type(self, headers):
        if self.entity_type != 'auto':
            return self.entity_type
        hset = {h.strip().lower() for h in headers}
        fname = (self.file_name or '').lower()

        # Reservas Book The Look (las arma el export diario desde la API de BO).
        if 'id reserva btl' in hset or 'btl-bookings' in fname or 'btl_bookings' in fname:
            return 'btl_bookings'
        if {'external_reference', 'payer_email', 'status'}.issubset(hset) or 'preapproval' in fname:
            return 'mp_preapproval'
        if {'external_reference', 'billing_status'}.issubset(hset) or (
            'preapproval_plan_id' in hset and ('last_charge_amount' in hset or 'next_payment_date' in hset)
        ):
            return 'mercadopago_sales'
        # SII RCV y documentos tributarios MP -> módulo contable 'oulalab_buk_sii_import'.
        if {'número de operación', 'referencia externa', 'cobro'}.issubset(hset) or 'mercadopago' in fname:
            return 'mercadopago_sales'
        if {'duración (días)', 'máx. prendas'}.issubset(hset) or 'plan' in fname:
            return 'plans'
        if {'código de reserva', 'origen de la reserva', 'arriendo asociado'}.issubset(hset) or 'reservation' in fname:
            return 'inventory_reservations'
        if {'sku', 'prenda', 'variante', 'id de variante'}.issubset(hset) or (
            'inventory' in fname and 'reservation' not in fname
        ):
            return 'inventory'
        if {'foto_1', 'marca', 'categorías'}.issubset(hset) or 'garment' in fname:
            return 'garments'
        if {'url del logo', 'slug', 'nombre'}.issubset(hset) or 'brand' in fname:
            return 'brands'
        if {'imagen', 'marca', 'categorías'}.issubset(hset) or 'collection' in fname:
            return 'collections'
        if {'hex', 'color padre'}.issubset(hset) or 'color' in fname:
            return 'colors'
        if {'descripción', 'orden', 'activo'}.issubset(hset) and 'slug' not in hset or 'occasion' in fname:
            return 'occasions'
        if hset == {'id', 'nombre', 'fecha de alta'} or 'categor' in fname:
            return 'categories'
        if {'nombre', 'apellido', 'activo'}.issubset(hset) or 'customer' in fname:
            return 'customers'
        if {'origen', 'comuna', 'estado'}.issubset(hset) or 'lead' in fname:
            return 'leads'
        if {'inicio', 'showroom', 'cliente'}.issubset(hset) or 'appointment' in fname:
            return 'appointments'
        if {'monto (clp)', 'método', 'referencia'}.issubset(hset) or 'payment' in fname:
            return 'payments'
        if {'cliente', 'plan de arriendo', 'expiración'}.issubset(hset) or 'subscription' in fname:
            return 'subscriptions'
        if {'código del pedido', 'skus de ítems'}.issubset(hset) or (fname.startswith('orders') and 'return' not in fname):
            return 'orders'
        if {'arriendo', 'activo'}.issubset(hset) or 'return' in fname:
            return 'return_orders'
        if {'prendas', 'fecha del arriendo'}.issubset(hset) or 'rental' in fname:
            return 'rentals'

        raise UserError(
            f"No se pudo detectar automáticamente el tipo de archivo para los encabezados: {', '.join(headers)}. "
            "Seleccione el 'Tipo de Registro' manualmente."
        )

    def _deduplicate_garment_rows(self, resolved_type, indexed_rows):
        if resolved_type != 'garments':
            return indexed_rows, 0

        ProdTmpl = self.env['product.template']
        id_fields = [f for f in ('bo_garment_id', 'x_bo_garment_id') if f in ProdTmpl._fields]
        existing_bo_ids = set()
        if id_fields:
            all_ids = [
                (row.get('Id') or row.get('ID') or '').strip()
                for _idx, row in indexed_rows
                if (row.get('Id') or row.get('ID') or '').strip()
            ]
            if all_ids:
                for fname in id_fields:
                    found = ProdTmpl.with_context(active_test=False).search([(fname, 'in', all_ids)])
                    existing_bo_ids.update(found.mapped(fname))

        grouped = {}
        order_keys = []
        unnamed_rows = []

        for idx, row in indexed_rows:
            name_val = (row.get('Nombre') or '').strip().lower()
            brand_val = (row.get('Marca') or '').strip().lower()
            if not name_val:
                unnamed_rows.append((idx, row))
                continue
            key = (name_val, brand_val)
            if key not in grouped:
                grouped[key] = []
                order_keys.append(key)
            grouped[key].append((idx, row))

        deduped = []
        skipped_dups = 0
        for key in order_keys:
            items = grouped[key]
            chosen = items[0]
            if len(items) > 1 and existing_bo_ids:
                for item in items:
                    row_id = (item[1].get('Id') or item[1].get('ID') or '').strip()
                    if row_id in existing_bo_ids:
                        chosen = item
                        break
            deduped.append(chosen)
            skipped_dups += len(items) - 1

        deduped.extend(unnamed_rows)
        deduped.sort(key=lambda x: x[0])
        return deduped, skipped_dups

    def _filter_inventory_zero_stock_rows(self, resolved_type, indexed_rows):
        """
        Omite filas de inventory-*.csv con Stock <= 0 cuya variante/SKU no exista
        previamente en Odoo, usando 1 sola consulta en bloque.
        """
        if resolved_type != 'inventory':
            return indexed_rows, 0

        ProdTmpl = self.env['product.template']
        has_bo_sku = 'x_bo_sku' in ProdTmpl._fields
        has_var_id = 'x_studio_id_bo_variante' in ProdTmpl._fields

        fields_to_read = ['default_code']
        if has_bo_sku:
            fields_to_read.append('x_bo_sku')
        if has_var_id:
            fields_to_read.append('x_studio_id_bo_variante')

        existing_records = ProdTmpl.with_context(active_test=False).search_read([], fields_to_read)
        existing_codes = set()
        existing_bo_skus = set()
        existing_var_ids = set()

        for rec in existing_records:
            code = (rec.get('default_code') or '').strip().lower()
            if code:
                existing_codes.add(code)
            if has_bo_sku:
                bsku = (rec.get('x_bo_sku') or '').strip().lower()
                if bsku:
                    existing_bo_skus.add(bsku)
            if has_var_id:
                vid = (rec.get('x_studio_id_bo_variante') or '').strip()
                if vid:
                    existing_var_ids.add(vid)

        filtered_rows = []
        skipped_zero = 0

        for idx, row in indexed_rows:
            try:
                bo_stock = float(str(row.get('Stock') or row.get('stock') or 0).replace(',', '.'))
            except ValueError:
                bo_stock = 0.0

            if bo_stock > 0:
                filtered_rows.append((idx, row))
                continue

            sku = (row.get('SKU') or row.get('sku') or '').strip().lower()
            var_id = (row.get('ID de variante') or row.get('id de variante') or '').strip()

            exists_in_odoo = False
            if sku:
                prefix = f'{sku}-'
                if (
                    sku in existing_bo_skus
                    or sku in existing_codes
                    or any(c.startswith(prefix) for c in existing_codes)
                ):
                    exists_in_odoo = True

            if not exists_in_odoo and var_id and var_id in existing_var_ids:
                exists_in_odoo = True

            if exists_in_odoo:
                filtered_rows.append((idx, row))
            else:
                skipped_zero += 1

        return filtered_rows, skipped_zero

    def _filter_bo_order_rows(self, resolved_type, indexed_rows):
        if resolved_type not in self.ORDER_FILTER_TYPES:
            return indexed_rows, 0, 0, 0

        cycle_sync = self.env['oulalab.bo.cycle.sync']
        filtered_rows = []
        skipped_cancelled = 0
        skipped_test = 0
        skipped_no_plan = 0

        for idx, row in indexed_rows:
            status_val = (row.get('Estado') or row.get('status') or '').strip().lower()
            if status_val in ('cancelled', 'canceled'):
                # Se procesan igual (regla dic-2026):
                #  - arriendos cancelados: pueden cancelar su orden aún no entregada y quedan trazados;
                #  - pedidos cancelados CON arriendo vinculado: BO deja "cancelled" pedidos que sí se
                #    despacharon; aportan las prendas del arriendo (solo se guardan como referencia).
                linked_rental = (row.get('Arriendo vinculado') or '').strip()
                keep = resolved_type == 'rentals' or (resolved_type == 'orders' and linked_rental)
                if not keep:
                    skipped_cancelled += 1
                    continue

            raw_skus = row.get('SKUs de ítems') or row.get('SKU') or ''
            bo_row = {
                'email': (row.get('Email del cliente') or row.get('Email') or row.get('email') or '').strip().lower(),
                'bo_channel': (row.get('Canal') or row.get('channel') or '').strip(),
                'skus': [s.strip() for s in raw_skus.split(';') if s.strip()],
            }
            mode, _sub = cycle_sync._classify_bo_order_for_sync(bo_row)
            if mode == 'skip_test':
                skipped_test += 1
                continue
            if mode == 'skip_no_plan':
                skipped_no_plan += 1
                continue
            filtered_rows.append((idx, row))

        return filtered_rows, skipped_cancelled, skipped_test, skipped_no_plan

    def action_import_csv(self):
        self.ensure_one()
        headers, indexed_rows = self._decode_input_file()
        resolved_type = self._detect_entity_type(headers)

        # Capa contable movida a 'oulalab_buk_sii_import' (un solo importador).
        if resolved_type in ('sii_rcv_sales', 'mp_tax_documents'):
            raise UserError(
                "La importación contable (SII RCV / documentos tributarios MP) ahora "
                "se realiza en el módulo 'Importador BUK, SII y Mercado Pago'. "
                "Usa sus asistentes en Contabilidad."
            )

        indexed_rows, skipped_dup_garments = self._deduplicate_garment_rows(resolved_type, indexed_rows)
        indexed_rows, skipped_zero_stock = self._filter_inventory_zero_stock_rows(resolved_type, indexed_rows)
        indexed_rows, skipped_cancelled, skipped_test, skipped_no_plan = self._filter_bo_order_rows(
            resolved_type, indexed_rows
        )
        # Registros de antes de la migración que ya no están vigentes, y registros que ya se
        # aplicaron en Odoo y BO trae sin cambios: no se vuelven a revisar.
        Fingerprint = self.env['oulalab.bo.sync.fingerprint']
        rows_before = len(indexed_rows)
        indexed_rows, skipped_pre_migration = Fingerprint.filter_pre_migration(resolved_type, indexed_rows)
        indexed_rows, skipped_unchanged = Fingerprint.filter_unchanged(resolved_type, indexed_rows)
        if rows_before and not indexed_rows:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'Sin registros nuevos ni cambiados',
                    'message': (
                        f"{self.file_name or resolved_type}: {skipped_unchanged} sin cambios desde su última "
                        f"aplicación y {skipped_pre_migration} anteriores a la migración. No se creó lote."
                    ),
                    'type': 'info',
                    'sticky': False,
                },
            }
        if not indexed_rows:
            raise UserError(
                f"No quedaron filas válidas para importar después del filtro "
                f"(Stock 0 sin existencia en Odoo: {skipped_zero_stock}, "
                f"Omitidas canceladas en BO: {skipped_cancelled}, "
                f"Omitidas por prueba/interno: {skipped_test}, "
                f"Omitidas sin OULAPLAN y no BTL: {skipped_no_plan})."
            )

        model_map = {
            'plans': 'oulalab.bo.plan.map',
            'categories': 'product.category',
            'brands': 'res.partner',
            'collections': 'product.tag',
            'colors': 'product.tag',
            'occasions': 'product.tag',
            'garments': 'product.template',
            'inventory': 'product.template',
            'customers': 'res.partner',
            'leads': 'crm.lead',
            'appointments': 'calendar.event',
            'subscriptions': 'sale.order',
            'payments': 'sale.order',
            'mercadopago_sales': 'sale.order',
            'rentals': 'sale.order',
            'orders': 'sale.order',
            'inventory_reservations': 'sale.order',
            'return_orders': 'sale.order',
            'btl_bookings': 'sale.order',
            'mp_preapproval': 'oulalab.mp.preapproval',
        }
        target_model = model_map.get(resolved_type)
        if not target_model:
            raise UserError(
                f"Tipo de entidad '{resolved_type}' detectado pero sin modelo destino "
                f"configurado en model_map del importador. No se puede importar hasta "
                f"agregar su mapeo."
            )

        filter_parts = []
        if skipped_dup_garments:
            filter_parts.append(f"Variantes/duplicados garments omitidos: {skipped_dup_garments}")
        if skipped_zero_stock:
            filter_parts.append(f"Stock 0 sin existencia en Odoo omitidos: {skipped_zero_stock}")
        if skipped_cancelled or skipped_test or skipped_no_plan:
            filter_parts.append(
                f"Canceladas BO: {skipped_cancelled}, Pruebas/internos: {skipped_test}, Sin OULAPLAN (no BTL): {skipped_no_plan}"
            )
        if skipped_pre_migration:
            filter_parts.append(f"Anteriores a la migración (no vigentes) omitidos: {skipped_pre_migration}")
        if skipped_unchanged:
            filter_parts.append(f"Ya aplicados y sin cambios en BO omitidos: {skipped_unchanged}")
        filter_note = f" | Filtro BO aplicado -> {' | '.join(filter_parts)}" if filter_parts else ''

        if self.execution_mode == 'review':
            batch = self.env['oulalab.bo.staging.batch'].create({
                'source_type': 'csv_upload',
                'file_name': self.file_name or f'{resolved_type}.csv',
                'entity_type': resolved_type,
                'auto_create_partner_from_lead': self.auto_create_partner_from_lead,
                'only_update_existing': self.only_update_existing,
                'notes': f"Encabezados detectados: {', '.join(headers)}{filter_note}",
            })
            line_vals_list = []
            for idx, row in indexed_rows:
                ext_key = (
                    row.get('ID reserva BTL')
                    or row.get('Folio')
                    or row.get('Número de operación')
                    or row.get('Código de reserva')
                    or row.get('Email')
                    or row.get('Email del cliente')
                    or row.get('Código del pedido')
                    or row.get('SKU')
                    or row.get('Cliente')
                    or row.get('Nombre')
                    or row.get('ID')
                    or row.get('Id')
                    or f'Fila {idx}'
                )
                line_vals_list.append({
                    'batch_id': batch.id,
                    'row_number': idx,
                    'effective_entity_type': resolved_type,
                    'external_key': str(ext_key)[:120],
                    'target_res_model': target_model,
                    'raw_payload_json': json.dumps(row, ensure_ascii=False),
                })
            lines = self.env['oulalab.bo.staging.line'].create(line_vals_list)
            lines._run_precheck_validation()

            return {
                'type': 'ir.actions.act_window',
                'name': 'Revisión Previa de Cambios e Incongruencias BO',
                'res_model': 'oulalab.bo.staging.batch',
                'res_id': batch.id,
                'view_mode': 'form',
                'target': 'current',
            }

        batch = self.env['oulalab.bo.staging.batch'].create({
            'source_type': 'csv_upload',
            'file_name': self.file_name or f'{resolved_type}.csv',
            'entity_type': resolved_type,
            'auto_create_partner_from_lead': self.auto_create_partner_from_lead,
            'only_update_existing': self.only_update_existing,
            'notes': f"Carga directa{filter_note}" if filter_note else False,
        })
        line_vals_list = []
        for idx, row in indexed_rows:
            ext_key = (
                row.get('ID reserva BTL')
                or row.get('Folio')
                or row.get('Número de operación')
                or row.get('Código de reserva')
                or row.get('Email')
                or row.get('Email del cliente')
                or row.get('Código del pedido')
                or row.get('SKU')
                or row.get('Cliente')
                or row.get('Nombre')
                or row.get('ID')
                or row.get('Id')
                or f'Fila {idx}'
            )
            line_vals_list.append({
                'batch_id': batch.id,
                'row_number': idx,
                'effective_entity_type': resolved_type,
                'external_key': str(ext_key)[:120],
                'target_res_model': target_model,
                'review_decision': 'approved',
                'raw_payload_json': json.dumps(row, ensure_ascii=False),
            })
        self.env['oulalab.bo.staging.line'].create(line_vals_list)
        return batch.action_apply_approved_lines()
