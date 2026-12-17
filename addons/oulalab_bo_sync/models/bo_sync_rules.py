"""Reglas puras (sin ORM) de la sincronización BO -> Odoo.

No importan Odoo, así que se pueden probar con Python solo.
"""

import html
import re

# Estados de pago BO que son solo intentos (no hubo cobro ni movimiento de plata).
# Un intento nunca reemplaza a un pago real como "último pago" del contrato.
BO_WEAK_PAYMENT_STATUSES = ('abandoned', 'pending', 'in_process', 'created', '')

PAYMENT_NOTE_TITLE = 'Referencia de Pago BO'

# Arriendos BO vigentes: solo a estos se suman las prendas que BO reserva a mano.
BO_LIVE_RENTAL_STATES = ('active', 'overdue')

# Texto con que la selección de unidades avisa que no hay unidad libre en Racks.
NO_FREE_UNIT_MARK = 'Sin unidades libres'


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


def bo_manual_reservation_skip_reason(rental_uuid, rental_state):
    """Motivo para omitir una reserva manual de BO, o '' si se suma al arriendo.

    Una reserva manual (cambio de prenda o prenda agregada al arriendo en BO) entra al
    rental de Odoo que tiene ese ID de arriendo BO, siempre que BO traiga el arriendo
    asociado y ese arriendo siga vigente (activo o atrasado). La reserva de un arriendo
    ya devuelto o cancelado quedó pegada en BO: sumarla crearía una salida que no existe.
    """
    if not (rental_uuid or '').strip():
        return 'Reserva manual sin arriendo asociado'
    state = (rental_state or '').strip().lower()
    if state not in BO_LIVE_RENTAL_STATES:
        estado = f"en estado '{state}'" if state else 'sin estado'
        return f"Reserva manual de un arriendo {estado} en BO (no vigente): no se suma a la orden"
    return ''


def bo_manual_reservation_needs_review(origin_type, action, message):
    """True si una reserva manual que se suma a un arriendo debe quedar en revisión.

    Pasa cuando no hay unidad libre en Racks para esa prenda: puede estar ya con la
    clienta (salida no registrada en Odoo) o reservada por otra orden, y sumarla dejaría
    una salida pendiente que no se puede preparar.
    """
    return (
        (origin_type or '').strip().lower() == 'manual'
        and action == 'updated'
        and NO_FREE_UNIT_MARK in (message or '')
    )


# --- Reservas Book The Look (BTL) ------------------------------------------------------
# BO guarda las reservas BTL en su propio servicio (no vienen en pedidos, arriendos ni
# reservas de inventario). El export diario las baja a btl-bookings-*.csv y el sync las
# lleva a órdenes BTL-RO-* en Odoo.

# Mensaje de las filas BTL que no requieren nada en Odoo (holds vencidos, reservas
# canceladas que nunca llegaron a Odoo). Con este prefijo la línea se descarta sola en
# la revisión, sin quedar como alerta pendiente cada día.
BTL_NO_ACTION = 'Reserva BTL sin acción en Odoo'

# Estados BO de la reserva agrupados por lo que significan para la orden en Odoo.
BTL_PHASES = {
    'unconfirmed': (
        'hold', 'held', 'pending', 'pending_payment', 'awaiting_payment', 'hold_expired',
        'expired', 'abandoned', 'failed', 'draft', 'pendiente', 'expirada',
    ),
    'cancelled': ('cancelled', 'canceled', 'refunded', 'void', 'cancelada', 'anulada'),
    'reserved': ('confirmed', 'paid', 'scheduled', 'booked', 'confirmada', 'pagada'),
    'with_customer': (
        'delivered', 'in_use', 'active', 'picked_up', 'dispatched', 'shipped',
        'entregada', 'en_uso', 'activa',
    ),
    'overdue': ('overdue', 'late', 'atrasada'),
    'returned': ('returned', 'completed', 'finished', 'closed', 'devuelta', 'completada'),
}


def btl_booking_phase(status):
    """Fase de una reserva BTL según su estado en BO.

    'unconfirmed' (hold sin pagar o vencido), 'cancelled', 'reserved' (confirmada, aún no
    sale), 'with_customer' (entregada), 'overdue' (atrasada: la prenda sigue con la
    clienta), 'returned' o 'unknown' si BO trae un estado nuevo.
    """
    key = re.sub(r'[\s-]+', '_', (status or '').strip().lower())
    for phase, states in BTL_PHASES.items():
        if key in states:
            return phase
    return 'unknown'


def btl_order_code(order_uuid):
    """Código del pedido BO de la reserva: los 8 primeros caracteres de su ID en
    mayúsculas, como lo muestra BO (se cumple en los 293 pedidos del export del 16-dic)."""
    raw = (order_uuid or '').strip()
    return raw.split('-')[0][:8].upper() if raw else ''


def btl_cycle_value(values):
    """Valor de la opción Book The Look del campo Studio "Ciclo" (x_studio_ciclo).

    El 16-dic-2026 la opción pasó de 'BLT' a 'BTL'; se usa la que exista en el campo
    para no escribir un valor que Odoo rechaza. '' si el campo no tiene ninguna.
    """
    available = set(values or ())
    for candidate in ('BTL', 'BLT'):
        if candidate in available:
            return candidate
    return ''


def btl_parse_clock(value, default):
    """(hora, minuto) del primer 'HH:MM' de un texto de configuración
    ('10:00-14:00' -> (10, 0)); si no hay una hora válida, devuelve default."""
    m = re.search(r'(?<!\d)(\d{1,2}):(\d{2})(?!\d)', str(value or ''))
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
        if hour < 24 and minute < 60:
            return hour, minute
    return default


def btl_window_utc(delivery_on, return_on, start_clock=(10, 0), return_clock=(18, 0),
                   tz_name='America/Santiago'):
    """(inicio, devolución) de la reserva como datetimes UTC sin zona, como los guarda Odoo.

    BO entrega solo fechas ('2026-12-16'); la hora sale de la configuración BTL (ventana
    de entrega y horario límite de devolución), en hora de Chile. Una fecha inválida
    devuelve False en esa posición.
    """
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    zone = ZoneInfo(tz_name)

    def _to_utc(day, clock):
        try:
            base = datetime.strptime(str(day or '').strip()[:10], '%Y-%m-%d')
        except ValueError:
            return False
        local = base.replace(hour=clock[0], minute=clock[1], tzinfo=zone)
        return local.astimezone(timezone.utc).replace(tzinfo=None)

    return _to_utc(delivery_on, start_clock), _to_utc(return_on, return_clock)


# --- Malla de ciclos de suscripción (16-dic-2026) -----------------------------------------
# Regla de OulaLab: cada ciclo parte el día de cobro del contrato OULAPLAN (su fecha de inicio
# en Odoo) y se repite ese mismo día cada mes, aunque los pagos de BO caigan otro día.
#   * Orden Inicial: desde el día siguiente al día del ciclo, por 15 días.
#   * Swap: desde el día siguiente al fin de la Inicial hasta el día del ciclo del mes siguiente.
# Ej. (contrato desde el 22-10): Inicial 23-10..07-11, Swap 08-11..22-11, Inicial 23-11..08-12,
#     Swap 09-12..22-12. La primera orden de cada ciclo es la Orden Inicial; las siguientes, Swap.
CYCLE_INITIAL = 'Orden Inicial'
CYCLE_SWAP = 'Swap'
CYCLE_INITIAL_DAYS = 15
CYCLE_START_CLOCK = (10, 0)    # hora de Chile en que parte cada bloque
CYCLE_END_CLOCK = (10, 30)     # hora de Chile de devolución (la que BO usa por defecto)
# Una entrega hasta 5 días antes del día de cobro es la Orden Inicial del ciclo siguiente
# (la clienta renueva y retira antes; p. ej. retira el 20 y su día de cobro es el 22).
CYCLE_EARLY_DAYS = 5


def cycle_add_months(anchor, months):
    """El día del ciclo `months` meses después del ancla. Siempre se calcula desde el ancla
    original (31-ene -> 28-feb -> 31-mar); en meses cortos queda el último día del mes."""
    import calendar
    from datetime import date

    total = anchor.year * 12 + (anchor.month - 1) + months
    year, month0 = divmod(total, 12)
    month = month0 + 1
    return date(year, month, min(anchor.day, calendar.monthrange(year, month)[1]))


def cycle_index(anchor, day):
    """Número del ciclo (0 = el que parte en el ancla) que contiene la fecha local `day`.
    El ciclo k va desde su día (incluido) hasta el día del ciclo siguiente (excluido); una
    fecha anterior al ancla cuenta como ciclo 0."""
    if not anchor or not day or day <= anchor:
        return 0
    k = (day.year - anchor.year) * 12 + (day.month - anchor.month)
    while k > 0 and cycle_add_months(anchor, k) > day:
        k -= 1
    while cycle_add_months(anchor, k + 1) <= day:
        k += 1
    return k


def cycle_blocks(anchor, k):
    """Bloques del ciclo k como fechas locales (fin incluido):
    {'cycle', 'day', 'next_day', 'initial': (inicio, fin), 'swap': (inicio, fin)}."""
    from datetime import timedelta

    day = cycle_add_months(anchor, k)
    next_day = cycle_add_months(anchor, k + 1)
    init_start = day + timedelta(days=1)
    init_end = init_start + timedelta(days=CYCLE_INITIAL_DAYS)
    return {
        'cycle': k,
        'day': day,
        'next_day': next_day,
        'initial': (init_start, init_end),
        'swap': (init_end + timedelta(days=1), next_day),
    }


def cycle_of_delivery(anchor, day):
    """Ciclo al que pertenece una entrega (arriendo BO) de la fecha local `day`: el ciclo k
    recibe las entregas desde CYCLE_EARLY_DAYS días antes de su día de cobro hasta esos mismos
    días antes del cobro siguiente (una entrega cerca del cobro es la Inicial que viene)."""
    from datetime import timedelta

    if not anchor or not day:
        return 0
    return cycle_index(anchor, day + timedelta(days=CYCLE_EARLY_DAYS))


def cycle_owner_window(anchor, k):
    """(desde, hasta) en fechas locales de las órdenes que cuentan para el ciclo k (hasta
    excluido): las que parten entre CYCLE_EARLY_DAYS días antes de su cobro y esos mismos días
    antes del cobro siguiente. Los bloques de la malla siempre caen dentro."""
    from datetime import timedelta

    early = timedelta(days=CYCLE_EARLY_DAYS)
    return cycle_add_months(anchor, k) - early, cycle_add_months(anchor, k + 1) - early


def cycle_slot(anchor, rental_day, orders_in_cycle):
    """Ciclo y bloque de una orden nueva para un arriendo de la fecha local `rental_day`.

    orders_in_cycle: órdenes vigentes (no canceladas, no BTL) que la suscripción ya tiene en
    ese ciclo. Sin ninguna, es la Orden Inicial; si ya hay, es el Swap (aunque el arriendo
    caiga dentro del bloque de la Inicial: la clienta puede cambiar antes).
    Devuelve (ciclo, inicio, fin, bloques)."""
    blocks = cycle_blocks(anchor, cycle_of_delivery(anchor, rental_day))
    if orders_in_cycle:
        return (CYCLE_SWAP,) + blocks['swap'] + (blocks,)
    return (CYCLE_INITIAL,) + blocks['initial'] + (blocks,)


def local_day(instant_utc, tz_name='America/Santiago'):
    """Fecha de Chile de un instante UTC sin zona (como los guarda Odoo)."""
    from datetime import timezone
    from zoneinfo import ZoneInfo

    if not instant_utc:
        return None
    return instant_utc.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz_name)).date()


def cycle_window_utc(start_day, end_day, tz_name='America/Santiago'):
    """(inicio, devolución) de un bloque como datetimes UTC sin zona, a las horas de la malla."""
    return btl_window_utc(start_day.isoformat(), end_day.isoformat(),
                          CYCLE_START_CLOCK, CYCLE_END_CLOCK, tz_name)


def local_day_start_utc(day, tz_name='America/Santiago'):
    """Medianoche de Chile de la fecha `day`, como datetime UTC sin zona (para dominios)."""
    return btl_window_utc(day.isoformat(), day.isoformat(), (0, 0), (0, 0), tz_name)[0]


def btl_net_price(gross, tax_percent):
    """Precio unitario sin IVA a partir del monto BO (CLP, IVA incluido).

    Las órdenes BTL que se crearon a mano guardan así el precio (115.000 -> 96.638,655462
    con IVA 19 %), y Odoo suma el impuesto de la línea encima.
    """
    try:
        amount = float(gross or 0)
        rate = float(tax_percent or 0)
    except (TypeError, ValueError):
        return 0.0
    if rate <= 0:
        return round(amount, 6)
    return round(amount / (1 + rate / 100.0), 6)


def btl_link_reason(order_ref, unit_codes, start_day, same_partner, booking_code, sku,
                    delivery_day, max_days=3):
    """Por qué una orden BTL creada a mano en Odoo es la misma reserva, o '' si no lo es.

    - 'pedido': la referencia de la orden (o su código BO) trae el código del pedido BO
      de la reserva (las órdenes manuales lo tienen como referencia del cliente).
    - 'ventana': misma prenda (código de unidad = SKU o SKU + '-0000N') y la fecha de
      inicio a no más de max_days de la entrega que informa BO, con la misma clienta.
      same_partner=None (BO no identifica a la clienta: 4 perfiles de reservas BTL dan
      404 en BO) no la exige: una misma unidad física no puede estar en dos arriendos
      en las mismas fechas.
    """
    code = (booking_code or '').strip().upper()
    if code and code in (order_ref or '').upper():
        return 'pedido'
    if same_partner is False or not (sku and start_day and delivery_day):
        return ''
    sku_up = sku.strip().upper()
    if not any(
        (c or '').strip().upper() == sku_up or (c or '').strip().upper().startswith(sku_up + '-')
        for c in unit_codes
    ):
        return ''
    return 'ventana' if abs((start_day - delivery_day).days) <= max_days else ''


def btl_set_piece_count(sku, unit_count, bo_stock):
    """Cuántas unidades de Odoo forman UNA prenda reservada en BO.

    Un conjunto (SKU con '-CJT-') es una sola prenda en BO, pero en Odoo cada pieza (top,
    falda, pantalón) es una unidad con su propio código: SKU-00001, SKU-00002 (Aubrey L:
    stock BO 1, en Odoo "Top" y "Falda"). Si BO tiene un solo conjunto, todas las unidades
    son sus piezas; si tiene varios, se reparten parejo. 0 si no se puede saber (el número
    de unidades no se divide por el stock BO).
    """
    if '-CJT-' not in (sku or '').upper() or unit_count <= 1:
        return 1
    try:
        stock = int(float(bo_stock or 0))
    except (TypeError, ValueError):
        stock = 0
    if stock <= 1:
        return unit_count
    return unit_count // stock if unit_count % stock == 0 else 0


# --- Fecha de migración y registros sin cambios ------------------------------------------
# El 24-ago-2026 se cargaron en BO los datos del sistema anterior y la operación pasó a BO
# el 30-ago-2026. Lo anterior ya está conciliado en Odoo y, cada día, sumaba cientos de
# líneas "omitidas" o "pendientes" a los lotes (pagos, pedidos, arriendos, devoluciones y
# las suscripciones de la carga del 24-ago, canceladas y sin expiración).
BO_MIGRATION_DATE = '2026-08-30'

# Columnas de fecha de cada módulo transaccional, por preferencia. Clientes, leads,
# inventario y preapprovals de MP no se filtran por fecha: siguen vigentes.
BO_MIGRATION_DATE_COLUMNS = {
    'payments': ('Fecha de pago', 'Fecha de alta'),
    'orders': ('Fecha de creación',),
    'rentals': ('Fecha del arriendo', 'Fecha de alta'),
    'return_orders': ('Fecha de alta',),
    'inventory_reservations': ('Fecha',),
    'appointments': ('Inicio', 'Fecha de alta'),
    'btl_bookings': ('Fecha de creación',),
    'subscriptions': ('Inicio', 'Fecha de alta'),
}
SUBSCRIPTION_ENDED_STATES = ('cancelled', 'canceled', 'expired', 'churned')


def bo_row_value(row, name):
    """Valor de una columna sin importar mayúsculas, espacios o BOM en el encabezado."""
    wanted = name.strip().lower()
    for key, value in (row or {}).items():
        if key is not None and str(key).lstrip('﻿').strip().lower() == wanted:
            return '' if value is None else str(value).strip()
    return ''


def bo_parse_instant(value, tz_name='America/Santiago'):
    """Instante UTC (sin zona) de una fecha BO: ISO ('2026-08-24T13:30:00.000Z',
    '2026-04-01T10:52:35.000-04:00'), 'AAAA-MM-DD' o 'DD-MM-AAAA' (estas dos, a medianoche
    de Chile). None si no se reconoce."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    raw = str(value or '').strip()
    if not raw:
        return None
    if re.match(r'^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}', raw):
        try:
            moment = datetime.fromisoformat(raw.replace('Z', '+00:00').replace(' ', 'T', 1))
        except ValueError:
            moment = None
        if moment is not None:
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            return moment.astimezone(timezone.utc).replace(tzinfo=None)
    m = re.match(r'^(\d{4})-(\d{2})-(\d{2})$', raw) or re.match(r'^(\d{2})[-/](\d{2})[-/](\d{4})$', raw)
    if not m:
        return None
    parts = m.groups()
    year, month, day = (parts[0], parts[1], parts[2]) if len(parts[0]) == 4 else (parts[2], parts[1], parts[0])
    try:
        local = datetime(int(year), int(month), int(day), tzinfo=ZoneInfo(tz_name))
    except ValueError:
        return None
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def bo_row_before_migration(entity, row, cutoff):
    """True si la fila es anterior a la migración y ya no está vigente: no se sincroniza.

    cutoff: instante UTC de la migración (bo_parse_instant('2026-08-30')); None la apaga.
    Se mantienen siempre: los arriendos activos o atrasados (y los pedidos y reservas de
    inventario de esos arriendos), y las suscripciones que no terminaron o que terminaron
    después de la migración. Una fila sin fecha reconocible se procesa como hoy.
    """
    columns = BO_MIGRATION_DATE_COLUMNS.get(entity)
    if not columns or not cutoff:
        return False
    when = next((t for t in (bo_parse_instant(bo_row_value(row, c)) for c in columns) if t), None)
    if not when or when >= cutoff:
        return False
    if entity == 'subscriptions':
        if bo_row_value(row, 'Estado').lower() not in SUBSCRIPTION_ENDED_STATES:
            return False
        ended = bo_parse_instant(bo_row_value(row, 'Expiración'))
        return not ended or ended < cutoff
    live_column = {
        'rentals': 'Estado',
        'orders': 'Estado del arriendo vinculado',
        'inventory_reservations': 'Estado del arriendo',
    }.get(entity)
    if live_column and bo_row_value(row, live_column).lower() in BO_LIVE_RENTAL_STATES:
        return False
    return True


# Módulos cuyos registros ya aplicados y sin cambios en BO no se vuelven a revisar. Quedan
# fuera: suscripciones (su resultado depende también del estado en Mercado Pago), inventario
# (su lote es la comparación diaria de stock BO vs Odoo) y reservas BTL (sus alertas
# dependen de la fecha: entrega pasada sin salida registrada).
BO_SKIP_UNCHANGED_ENTITIES = (
    'customers', 'leads', 'appointments', 'mp_preapproval', 'payments', 'orders', 'rentals',
    'inventory_reservations', 'return_orders',
)

# Columnas que identifican el registro BO en cada módulo. Cada opción es una combinación;
# se usa la primera que venga completa.
BO_RECORD_KEY_COLUMNS = {
    'customers': (('Email',),),
    'leads': (('Email',),),
    'appointments': (('Email', 'Inicio'),),
    'mp_preapproval': (('id',),),
    'payments': (('ID',),),
    'orders': (('ID interno',), ('Código del pedido',)),
    'rentals': (('ID',),),
    'inventory_reservations': (('Código de reserva',),),
    'return_orders': (('ID',),),
    'subscriptions': (('ID',),),
    'btl_bookings': (('ID reserva BTL',),),
    'inventory': (('SKU',),),
}


def bo_record_key(entity, row):
    """Clave del registro BO de la fila ('' si no trae sus columnas de identificación)."""
    for combo in BO_RECORD_KEY_COLUMNS.get(entity, ()):
        parts = [bo_row_value(row, column) for column in combo]
        if all(parts):
            return '|'.join(parts).lower() if entity in ('customers', 'leads', 'appointments') else '|'.join(parts)
    return ''


def bo_row_hash(entity, row, salt=''):
    """Huella del contenido de la fila. salt (la versión del módulo) hace que, al cambiar
    las reglas del sync, todo se vuelva a revisar una vez."""
    import hashlib
    import json

    canon = json.dumps(
        {str(k).lstrip('﻿').strip(): '' if v is None else str(v).strip() for k, v in (row or {}).items() if k is not None},
        sort_keys=True, ensure_ascii=False,
    )
    return hashlib.sha256(f"{salt}|{entity}|{canon}".encode('utf-8')).hexdigest()
