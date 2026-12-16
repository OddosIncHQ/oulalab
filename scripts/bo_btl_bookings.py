"""Reservas Book The Look (BTL) de BO -> btl-bookings-AAAA-MM-DD.csv para el sync de Odoo.

Ninguna exportación diaria de BO trae las reservas BTL (no están en pedidos, arriendos
ni reservas de inventario) y el botón "Exportar CSV" de /book-the-look/bookings las
baja con Prenda, Clienta, Ventana y Monto vacíos (revisado el 16-dic-2026). Por eso el
export las lee desde la API que usa esa misma pantalla:

  - BOOKINGS_PATH  reservas (estado, fechas, tarifa, monto, perfil, variante)
  - INVENTORY_PATH variante -> SKU, nombre de la prenda y stock (un conjunto es 1 en BO)
  - PROFILES_PATH  perfil -> email y nombre (la lista no trae todos los perfiles: los
                   que faltan se piden uno a uno con PROFILES_PATH/<id>)

Este módulo solo arma las filas, sin red ni Playwright, para poder probarlo sin BO.
"""
import csv

BOOKINGS_PATH = '/api/v1/ms/rental/admin/book-the-look/bookings'
INVENTORY_PATH = '/api/v1/ms/catalog/admin/inventory'
PROFILES_PATH = '/api/v1/ms/profile/admin/profiles'

COLUMNS = [
    'ID reserva BTL', 'Estado', 'Canal',
    'Email', 'Nombre del cliente', 'ID perfil',
    'SKU', 'Prenda', 'Talla', 'ID de variante', 'Stock BO',
    'SKU clutch', 'Clutch', 'ID de variante clutch',
    'Fecha de entrega', 'Fin de uso', 'Fecha de devolución', 'Buffer hasta',
    'Tarifa', 'Monto (CLP)', 'Moneda',
    'ID pedido BO', 'Código pedido BO', 'ID pago BO', 'ID hold',
    'Fecha de creación', 'Última actualización',
]


def list_items(payload):
    """Ítems de una respuesta de la API: lista directa o dict con la lista adentro."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ('items', 'data', 'results', 'rows'):
            if isinstance(payload.get(key), list):
                return payload[key]
        return next((v for v in payload.values() if isinstance(v, list)), [])
    return []


def variants_index(inventory_payload):
    """{variantId: {'sku', 'name', 'stock'}} desde el inventario de BO."""
    out = {}
    for item in list_items(inventory_payload):
        if isinstance(item, dict) and item.get('variantId'):
            out[item['variantId']] = {
                'sku': (item.get('sku') or '').strip(),
                'name': (item.get('garmentName') or item.get('title') or '').strip(),
                'stock': item.get('stockedQuantity'),
            }
    return out


def profiles_index(profiles_payload):
    """{id de perfil: perfil} desde la lista de perfiles de BO."""
    return {
        p['id']: p for p in list_items(profiles_payload)
        if isinstance(p, dict) and p.get('id')
    }


def missing_profile_ids(bookings, profiles_by_id):
    """IDs de perfil de las reservas que no vinieron en la lista de perfiles."""
    return sorted({
        b.get('profileId') for b in bookings
        if isinstance(b, dict) and b.get('profileId') and b.get('profileId') not in profiles_by_id
    })


def profile_contact(profile):
    """(email, nombre) de un perfil BO."""
    if not isinstance(profile, dict):
        return '', ''
    email = (profile.get('email') or '').strip()
    name = (profile.get('displayName') or '').strip()
    if not name:
        name = ' '.join(
            part for part in ((profile.get('firstName') or '').strip(), (profile.get('lastName') or '').strip())
            if part
        )
    return email, name


def order_code(order_id):
    """Código del pedido BO: los 8 primeros caracteres de su ID en mayúsculas."""
    raw = (order_id or '').strip()
    return raw.split('-')[0][:8].upper() if raw else ''


def _line(booking, key):
    line = booking.get(key)
    return line if isinstance(line, dict) else {}


def build_rows(bookings, profiles_by_id, variants_by_id):
    """Filas del CSV, una por reserva (en el orden de la API)."""
    rows = []
    for b in bookings:
        if not isinstance(b, dict) or not b.get('id'):
            continue
        garment = _line(b, 'garmentLine')
        clutch = _line(b, 'clutchLine')
        g_var = variants_by_id.get(garment.get('variantId')) or {}
        c_var = variants_by_id.get(clutch.get('variantId')) or {}
        email, name = profile_contact(profiles_by_id.get(b.get('profileId')))
        rows.append({
            'ID reserva BTL': b['id'],
            'Estado': (b.get('status') or '').strip(),
            'Canal': (b.get('channel') or '').strip(),
            'Email': email or (b.get('customerEmail') or '').strip(),
            'Nombre del cliente': name or (b.get('customerName') or '').strip(),
            'ID perfil': b.get('profileId') or '',
            'SKU': g_var.get('sku', ''),
            'Prenda': g_var.get('name') or (b.get('productName') or '').strip(),
            'Talla': (garment.get('sizeLabel') or '').strip(),
            'ID de variante': garment.get('variantId') or '',
            'Stock BO': '' if g_var.get('stock') is None else g_var.get('stock'),
            'SKU clutch': c_var.get('sku', ''),
            'Clutch': c_var.get('name', ''),
            'ID de variante clutch': clutch.get('variantId') or '',
            'Fecha de entrega': b.get('deliveryOn') or '',
            'Fin de uso': b.get('useEndOn') or '',
            'Fecha de devolución': b.get('returnOn') or '',
            'Buffer hasta': b.get('bufferUntil') or '',
            'Tarifa': (b.get('priceTier') or '').strip(),
            'Monto (CLP)': '' if b.get('amountClp') is None else b.get('amountClp'),
            'Moneda': b.get('currency') or '',
            'ID pedido BO': b.get('orderId') or '',
            'Código pedido BO': order_code(b.get('orderId')),
            'ID pago BO': b.get('paymentId') or '',
            'ID hold': b.get('holdId') or '',
            'Fecha de creación': b.get('createdAt') or '',
            'Última actualización': b.get('updatedAt') or '',
        })
    return rows


def write_csv(path, rows):
    """Escribe el CSV con BOM, igual que los exports de BO."""
    with open(path, 'w', encoding='utf-8-sig', newline='') as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
