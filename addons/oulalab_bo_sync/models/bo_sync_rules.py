"""Reglas puras (sin ORM) de la sincronización BO -> Odoo.

No importan Odoo, así que se pueden probar con Python solo.
"""

import html
import re
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo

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
    key = btl_status_key(status)
    for phase, states in BTL_PHASES.items():
        if key in states:
            return phase
    return 'unknown'


# --- Qué reservas BTL de BO se registran en Odoo -------------------------------------------
# Hasta el 30-11-2026, la historia de BO trae pruebas y errores de implementación: solo
# cuentan las órdenes BTL que ya están en Odoo. Desde el 01-12-2026 (hora de Chile), toda
# reserva de BO se registra en Odoo con su pago, también las canceladas o sin pagar, salvo
# las pruebas, simulaciones y ajustes de BO. Si no se sabe distinguir, se pregunta.
BTL_DESDE = '2026-12-01'

# Holds sin pagar que todavía se pueden pagar: su orden queda como presupuesto. El resto de
# los estados sin confirmar (vencido, abandonado, fallido) es una reserva desistida.
BTL_HOLDS_ABIERTOS = ('hold', 'held', 'pending', 'pending_payment', 'awaiting_payment', 'draft', 'pendiente')

# Correos de cuentas internas o de proveedores que prueban el sistema.
BTL_CORREOS_INTERNOS = ('@oulalab.com', '@aidadigital.', '@acidlabs.', '@acid-labs.')
# Palabras que delatan una prueba, una simulación o un ajuste en el nombre o el correo.
BTL_PRUEBA_RE = re.compile(
    r'(?<![a-z0-9])(test\w*|prueba\w*|demo|simulaci\w*|sandbox|dummy|fake|ejemplo|sample'
    r'|ajuste\w*|noreply)(?![a-z0-9])'
)

# Marca de las reservas que se registran solo si alguien aprueba la línea del lote. Si la
# línea se descarta a mano, la reserva no se vuelve a proponer.
BTL_PREGUNTA = 'Se registra solo si apruebas la línea'


def btl_status_key(status):
    """Estado BO normalizado ('Pending Payment' -> 'pending_payment')."""
    return re.sub(r'[\s-]+', '_', (status or '').strip().lower())


def btl_hold_abierto(status):
    """True si el hold sin pagar todavía se puede pagar (no venció ni se abandonó)."""
    return btl_status_key(status) in BTL_HOLDS_ABIERTOS


def btl_es_historia(fecha_bo):
    """True si la fecha BO (creación de la reserva o del pago) es anterior al 01-12-2026,
    hora de Chile: historia de BO. Sin fecha reconocible no es historia."""
    cuando = bo_parse_instant(fecha_bo)
    return bool(cuando) and cuando < bo_parse_instant(BTL_DESDE)


def btl_prueba(email, nombre):
    """Motivo por el que una reserva BTL es una prueba, una simulación o un ajuste, o de una
    cuenta interna ('' si no lo parece)."""
    correo = (email or '').strip().lower()
    if any(dominio in correo for dominio in BTL_CORREOS_INTERNOS):
        return f'cuenta interna o de prueba ({correo})'
    marca = BTL_PRUEBA_RE.search(f"{correo} {(nombre or '').strip().lower()}")
    if marca:
        return f'prueba o ajuste ("{marca.group(1)}" en el nombre o el correo)'
    return ''


def btl_dudas(email, monto, creada_bo, entrega_bo):
    """Motivos para preguntar antes de registrar una reserva BTL en Odoo ([] si no hay).

    Sin correo, BO no identifica a la clienta; un monto menor a $1.000 o una reserva creada
    después de su día de entrega suelen ser ajustes de BO."""
    dudas = []
    if not (email or '').strip():
        dudas.append('BO no identifica a la clienta (perfil sin correo)')
    if monto < 1000:
        dudas.append(f'monto de {monto:,.0f} CLP'.replace(',', '.'))
    creada, entrega = bo_parse_instant(creada_bo), bo_parse_instant(entrega_bo)
    if creada and entrega and creada >= entrega + timedelta(days=1):
        dia = creada.replace(tzinfo=timezone.utc).astimezone(ZoneInfo('America/Santiago'))
        dudas.append(f'BO la creó el {dia:%d-%m-%Y}, después de su entrega del '
                     f'{entrega_bo[8:10]}-{entrega_bo[5:7]}-{entrega_bo[:4]}: puede ser un ajuste')
    return dudas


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


# --- Malla por boletas (17-dic-2026) ------------------------------------------------------
# El día de cobro de cada mes sale de la glosa de su boleta ("1 mes 20-10-2026 hasta
# 19-11-2026"), no de la fecha de inicio del contrato: los cobros se corren de día (16-05,
# 17-06, 18-07...). Un mes sin boleta se estima con el calendario desde el último cobro conocido.
# Cada mes pagado (boleta emitida y no anulada por nota de crédito) lleva su Orden Inicial y su
# Swap; el bloque que terminó sin orden lo cubre una orden "gap" cancelada.
PLAN_GLOSA_RE = re.compile(
    r'(\d+)\s*mes(?:es)?\s+(\d{1,2})[-/](\d{1,2})[-/](\d{4})\s+hasta\s+(\d{1,2})[-/](\d{1,2})[-/](\d{4})',
    re.IGNORECASE,
)
# Dos boletas que parten a menos de estos días son del mismo mes (p. ej. boleta y factura).
PLAN_SAME_MONTH_DAYS = 10
PLAN_GAP_ORIGIN = 'Malla: mes sin uso'


def plan_glosa_period(text):
    """(inicio, fin) del período de la glosa '1 mes 16-05-2026 hasta 16-06-2026', o None."""
    from datetime import date

    found = PLAN_GLOSA_RE.search(text or '')
    if not found:
        return None
    try:
        start = date(int(found.group(4)), int(found.group(3)), int(found.group(2)))
        end = date(int(found.group(7)), int(found.group(6)), int(found.group(5)))
    except ValueError:
        return None
    return (start, end) if end >= start else None


def plan_months_between(a, b):
    """Meses de calendario de la fecha `a` a la fecha `b` (0 si b <= a), redondeados al día de
    cobro más cercano: 30-08 -> 02-10 es 1 mes aunque el cobro se haya corrido dos días."""
    if not a or not b or b <= a:
        return 0
    k = (b.year - a.year) * 12 + (b.month - a.month)
    best = max(k, 0)
    for cand in (k - 1, k, k + 1):
        if cand >= 0 and abs((cycle_add_months(a, cand) - b).days) < abs((cycle_add_months(a, best) - b).days):
            best = cand
    return best


def plan_assign_billed(contracts, billed):
    """Reparte los meses facturados de un cliente entre sus contratos.

    contracts: [(clave, inicio, fin o None)]; billed: [(clave del contrato de la boleta o None,
    inicio, fin, pagado)]. Cada mes va al contrato que lo cubre (desde CYCLE_EARLY_DAYS días
    antes de su inicio hasta su fin); si lo cubren varios, al de la boleta o al más reciente; si
    no lo cubre ninguno, al de la boleta. Devuelve {clave: [(inicio, fin, pagado)]}.
    """
    from datetime import timedelta

    early = timedelta(days=CYCLE_EARLY_DAYS)
    out = {key: [] for key, _start, _end in contracts}
    for key, start, end, paid in billed:
        covering = [k for k, c_start, c_end in contracts
                    if c_start and c_start - early <= start and (not c_end or start <= c_end)]
        target = key if key in covering else (covering[-1] if covering else key)
        if target in out:
            out[target].append((start, end, paid))
    return out


def plan_periods(contract_start, contract_end, billed, until):
    """Meses del contrato según sus boletas.

    billed: [(inicio, fin o None, pagado)] de las boletas (y borradores) del contrato.
    Devuelve [{'month': n.º del mes (1, 2...), 'start': día de cobro, 'next': día de cobro
    siguiente, 'paid': bool, 'billed': bool}] en orden. Los meses sin boleta se estiman con el
    calendario desde el cobro anterior conocido, hasta el fin del contrato o hasta `until`.
    """
    from datetime import timedelta

    merged = []
    for start, end, paid in sorted((b for b in billed if b and b[0]), key=lambda b: (b[0], not b[2])):
        if merged and (start - merged[-1]['start']).days < PLAN_SAME_MONTH_DAYS:
            if paid and not merged[-1]['paid']:
                merged[-1].update(start=start, end=end, paid=True)
            continue
        merged.append({'start': start, 'end': end, 'paid': bool(paid)})
    anchor = contract_start or (merged[0]['start'] if merged else None)
    if not anchor:
        return []
    prev = None
    for item in merged:
        if prev is None:
            item['n'] = plan_months_between(anchor, item['start'])
        else:
            item['n'] = prev['n'] + max(1, plan_months_between(prev['start'], item['start']))
        prev = item

    def next_billing(item):
        return item['end'] + timedelta(days=1) if item.get('end') else cycle_add_months(item['start'], 1)

    by_n = {item['n']: item for item in merged}
    last_n = merged[-1]['n'] if merged else -1
    limit = contract_end if contract_end and (not until or contract_end < until) else until
    periods, base, base_n, n = [], anchor, 0, 0
    while n <= 600:
        item = by_n.get(n)
        if item:
            start = item['start']
            base, base_n = next_billing(item), n + 1
        else:
            start = cycle_add_months(base, n - base_n)
            if n > last_n and (not limit or start >= limit):
                break
        # Un mes estimado que choca con una boleta (cobros corridos) no existe.
        while item and periods and start <= periods[-1]['start'] and not periods[-1]['billed']:
            periods.pop()
        if periods and start <= periods[-1]['start']:
            n += 1
            continue
        periods.append({'month': n + 1, 'start': start, 'paid': bool(item and item['paid']),
                        'billed': bool(item), '_item': item})
        n += 1
    for i, per in enumerate(periods):
        item = per.pop('_item')
        if i + 1 < len(periods):
            per['next'] = periods[i + 1]['start']
        else:
            per['next'] = next_billing(item) if item else cycle_add_months(per['start'], 1)
    return periods


def plan_owner_window(period):
    """(desde, hasta) en fechas locales de las entregas que cuentan para el mes (hasta
    excluido): desde CYCLE_EARLY_DAYS días antes de su cobro hasta esos días antes del siguiente."""
    from datetime import timedelta

    early = timedelta(days=CYCLE_EARLY_DAYS)
    return period['start'] - early, period['next'] - early


def plan_period_blocks(period):
    """Bloques del mes (fechas locales, fin incluido): la Orden Inicial desde el día siguiente al
    cobro por 15 días y el Swap desde ahí hasta el cobro del mes siguiente.

    'initial_room' y 'swap_room' dicen si el bloque parte dentro del mes. Las entregas desde
    CYCLE_EARLY_DAYS días antes del cobro siguiente ya cuentan para ese mes (plan_owner_window),
    así que en un mes corto (cobros corridos, o el último mes de un contrato que terminó) el Swap
    parte en el mes siguiente: no tiene cupo propio y una gap suya caería en el otro mes.
    """
    from datetime import timedelta

    init_start = period['start'] + timedelta(days=1)
    init_end = init_start + timedelta(days=CYCLE_INITIAL_DAYS)
    swap_start = init_end + timedelta(days=1)
    _owner_from, owner_until = plan_owner_window(period)
    return {'initial': (init_start, init_end), 'swap': (swap_start, max(period['next'], swap_start)),
            'initial_room': init_start < owner_until, 'swap_room': swap_start < owner_until}


def plan_find_period(timeline, day, prefer_key=None):
    """Índice del mes de `timeline` ([(clave del contrato, período)]) al que pertenece una
    entrega del día local `day`, o None si cae fuera de los contratos. Si dos contratos se
    traslapan, gana `prefer_key` (el contrato de la orden) y si no, el más reciente."""
    hits = []
    for i, (_key, per) in enumerate(timeline):
        lo, hi = plan_owner_window(per)
        if lo <= day < hi:
            hits.append(i)
    if not hits:
        return None
    for i in hits:
        if timeline[i][0] == prefer_key:
            return i
    return hits[-1]


def plan_month_slots(blocks, orders, paid, today):
    """Orden Inicial, Swaps y órdenes gap de un mes del plan.

    orders: [{'id', 'day', 'cancelled', 'cycle', 'gap'}] del mes, sin presupuestos. Las vigentes
    ocupan los cupos: la primera es la Orden Inicial y las siguientes, Swap; pero si la primera
    parte en la mitad del Swap y el mes está pagado, la Inicial quedó sin usar y la primera es un
    Swap. En un mes pagado, el bloque con cupo en el mes que terminó (antes de `today`) sin orden
    lo cubre una cancelada del mes (primero las gaps del motor; por su ciclo o, sin ciclo, por la
    mitad en que parte) o una gap nueva.
    Devuelve {'initial': id, 'new' (gap nueva) o None, 'swaps': [ids], 'new_gaps':
    [(ciclo, inicio, fin)], 'kept_gaps': {id: ciclo}, 'obsolete_gaps': [ids de gaps del motor
    que sobran]}.
    """
    real = sorted((o for o in orders if not o.get('cancelled')), key=lambda o: (o['day'], o['id']))
    ini_block, swap_block = blocks['initial'], blocks['swap']

    def slot_of(order):
        if order.get('cycle') in (CYCLE_INITIAL, CYCLE_SWAP):
            return order['cycle']
        return CYCLE_INITIAL if order['day'] < swap_block[0] else CYCLE_SWAP

    spare = {CYCLE_INITIAL: [], CYCLE_SWAP: []}
    for order in sorted((o for o in orders if o.get('cancelled')),
                        key=lambda o: (not o.get('gap'), o['day'], o['id'])):
        spare[slot_of(order)].append(order['id'])
    # Un bloque que parte en el mes siguiente no tiene cupo en este (ver plan_period_blocks).
    can_gap_initial = bool(paid) and blocks.get('initial_room', True) and ini_block[1] < today
    can_gap_swap = bool(paid) and blocks.get('swap_room', True) and swap_block[1] < today
    kept, new_gaps = {}, []
    if real and (real[0]['day'] < swap_block[0] or not can_gap_initial):
        initial, swaps = real[0]['id'], [o['id'] for o in real[1:]]
    else:
        initial, swaps = None, [o['id'] for o in real]
        if can_gap_initial:
            if spare[CYCLE_INITIAL]:
                initial = spare[CYCLE_INITIAL][0]
                kept[initial] = CYCLE_INITIAL
            else:
                initial = 'new'
                new_gaps.append((CYCLE_INITIAL,) + tuple(ini_block))
    if not swaps and initial is not None and can_gap_swap:
        if spare[CYCLE_SWAP]:
            kept[spare[CYCLE_SWAP][0]] = CYCLE_SWAP
        else:
            new_gaps.append((CYCLE_SWAP,) + tuple(swap_block))
    obsolete = sorted(o['id'] for o in orders if o.get('cancelled') and o.get('gap') and o['id'] not in kept)
    return {'initial': initial, 'swaps': swaps, 'new_gaps': new_gaps, 'kept_gaps': kept,
            'obsolete_gaps': obsolete}


def plan_month_targets(slots, days, customer_reals):
    """Ciclo y Orden Anterior de cada orden de un mes, según plan_month_slots.

    days: {id: día} de las órdenes vigentes del mes; customer_reals: [(día, id)] de todas las
    entregas vigentes del cliente. La Orden Anterior de un Swap es la Orden Inicial del mes; si la
    Inicial del mes quedó sin usar (gap), es la entrega real anterior (la caja que la clienta
    cambia). Una gap Swap apunta a la Inicial del mes.
    Devuelve ({id: (ciclo, anterior)}, anterior de la gap Swap nueva); anterior es un id, 'new'
    (la gap Inicial nueva del mes) o None.
    """
    initial, kept = slots['initial'], slots['kept_gaps']
    initial_real = initial not in (None, 'new') and initial not in kept
    out = {}
    if initial_real:
        out[initial] = (CYCLE_INITIAL, None)
    reals = sorted(customer_reals)
    for sid in slots['swaps']:
        if initial_real:
            out[sid] = (CYCLE_SWAP, initial)
            continue
        before = [oid for day, oid in reals if (day, oid) < (days[sid], sid)]
        out[sid] = (CYCLE_SWAP, before[-1] if before else initial)
    for gid, cycle in kept.items():
        out[gid] = (cycle, initial if cycle == CYCLE_SWAP else None)
    return out, initial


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


# ---------------------------------------------------------------------------
# SKUs del catálogo OulaLab. Dos formatos vigentes (el tramo de unidad final,
# «-00001», es opcional):
#   a) temporada-marca-tipo-modelo-talla   PV26-AAA-BLZ-MODELOUNO-M-00002
#      (las prendas de Book The Look usan la temporada terminada en «SHN»:
#      PV26SHN-BBB-CJT-MODELODOS-L-00001)
#   b) tipo-marca-canal-modelo-talla        PNT-CCC-MAD-MODELOTRES-L-00002
#      (canal = MAD, SCL u ONL)
BO_SKU_CANALES = {'MAD', 'SCL', 'ONL'}
_SKU_TEMPORADA_RE = re.compile(r'^[A-Z]{2}\d')  # PV26, PV26SHN, OI25…


def parse_bo_sku(sku):
    """(formato, marca_codigo, tipo_codigo) de un SKU BO, o (None, '', '').

    formato: 'a' (temporada-marca-tipo), 'b' (tipo-marca-canal) o None cuando
    no calza ninguno. Los códigos son los de BO (siglas), no el nombre."""
    partes = [p for p in (sku or '').upper().strip().split('-') if p]
    if len(partes) < 4:
        return None, '', ''
    if _SKU_TEMPORADA_RE.match(partes[0]):
        return 'a', partes[1], partes[2]
    if len(partes) >= 3 and partes[2] in BO_SKU_CANALES:
        return 'b', partes[1], partes[0]
    return None, '', ''


def bo_sku_marca_codigo(sku):
    """Solo el código de marca del SKU (tramo 2 en ambos formatos), o ''."""
    return parse_bo_sku(sku)[1]


def is_btl_sku(sku):
    """Una prenda es Book The Look si el SKU trae «-btl-» o si su temporada
    termina en «SHN» (ej. PV26SHN-…). Hoy ninguna unidad usa «-btl-»; las 44
    unidades activas de BTL son del tipo PV26SHN-…; el resto es The Collection."""
    low = (sku or '').lower()
    if '-btl-' in low:
        return True
    primero = (sku or '').upper().strip().split('-', 1)[0]
    return bool(_SKU_TEMPORADA_RE.match(primero)) and primero.endswith('SHN')


# ---------------------------------------------------------------------------
# Planes BO -> oulalab.bo.plan.map (dic-2026)
# ---------------------------------------------------------------------------
# La compañía de OulaLab Chile SpA en Odoo. Todo lo que el sync lee o crea para los planes
# (productos del plan, contratos) se fija a esta compañía; se puede cambiar con el parámetro
# del sistema ``oulalab_bo_sync.company_id``.
OULALAB_COMPANY_ID = 2
COMPANY_PARAM = 'oulalab_bo_sync.company_id'


def plan_name_key(name):
    """Clave para comparar nombres de plan BO: sin mayúsculas ni espacios repetidos.

    BO puede guardar el nombre con espacios dobles o al borde ("Premium  Summer"); para el
    sync es el mismo plan que "Premium Summer".
    """
    return ' '.join(str(name or '').split()).casefold()


def plan_pick(plans, uuid=None, name=None):
    """Elige el plan que corresponde a una fila BO.

    ``plans`` es una lista de ``(id, bo_plan_uuid, bo_plan_code)``. Devuelve ``(id, motivo)``:

    * Primero manda el UUID.
    * Si no hay plan con ese UUID, el nombre normalizado, pero solo si un único plan lo tiene
      y ese plan no tiene otro UUID: con dos planes BO del mismo nombre (BO tiene dos "Premium")
      no se adivina ni se pisa el UUID de uno con el del otro.
    * ``id`` es ``None`` si no hay plan; ``motivo`` dice por qué (``''`` si simplemente no existe).
    """
    uuid = (uuid or '').strip().lower()
    if uuid:
        for pid, puuid, _name in plans:
            if (puuid or '').strip().lower() == uuid:
                return pid, ''
    key = plan_name_key(name)
    if not key:
        return None, ''
    hits = [(pid, (puuid or '').strip().lower()) for pid, puuid, pname in plans
            if plan_name_key(pname) == key]
    if len(hits) > 1:
        return None, f"hay {len(hits)} planes en Odoo con el nombre '{key}'"
    if not hits:
        return None, ''
    pid, puuid = hits[0]
    if uuid and puuid and puuid != uuid:
        return None, (f"el plan de Odoo con el nombre '{key}' tiene otro UUID ({puuid}); "
                      f"BO tiene más de un plan con ese nombre")
    return pid, ''


def company_id_from_param(raw):
    """Compañía del sync desde el parámetro del sistema; 2 si falta o no es un número."""
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return OULALAB_COMPANY_ID
    return value if value > 0 else OULALAB_COMPANY_ID


# --------------------------------------------------------------- Lotes de revisión BO
# Omisiones esperadas (historia, ruido de BO, cuentas internas): en el lote quedan como
# "Omitido" y no como alerta. Una omisión que no calce con estos textos sigue como alerta.
BO_SKIP_INTERNAL = 'Cuenta interna'
BO_SKIP_ALIAS = 'Alias genérico'
# Segunda cuenta BO de una persona que ya existe: alerta (puede ser una clienta real).
BO_SKIP_OTHER_BO_ACCOUNT = 'Otra cuenta BO de la misma persona'
BO_SKIP_CLOSED_CONTRACT = 'ya cancelado en Odoo'
BO_SAFE_SKIP_MARKERS = (
    'Ciclo histórico omitido',
    'Ciclo futuro pre-creado omitido',
    'Suscripción cancelada de vigencia corta omitida',
    'Suscripción sin pago ni arriendo en Odoo omitida',
    'Suscripción de prueba/sospechosa omitida',
    'Suscripción de prueba omitida',
    'no prueba la baja; el estado real es el del preapproval',
    'Cuenta BO purgada',
    BO_SKIP_CLOSED_CONTRACT,
    BO_SKIP_INTERNAL,
    BO_SKIP_ALIAS,
)


def bo_safe_skip(message):
    """True si una omisión del sync es esperada y va como "Omitido", sin alerta."""
    text = message or ''
    return any(marker in text for marker in BO_SAFE_SKIP_MARKERS)


# Cuentas del equipo, proveedores y agencias: nunca son clientas.
BO_INTERNAL_EMAIL_DOMAINS = ('oulalab.com', 'oddosinc.com', 'acidlabs.com', 'acid-labs.com',
                             'aidadigital.cl')
# Buzones de rol (no de una persona): regla genérica por la parte local del email.
BO_ROLE_ALIASES = frozenset({
    'admin', 'administrador', 'administracion', 'hello', 'hola', 'info', 'contacto', 'contact',
    'ventas', 'sales', 'contabilidad', 'finanzas', 'facturacion', 'billing', 'soporte',
    'support', 'ayuda', 'help', 'noreply', 'no-reply', 'no_reply', 'rrhh', 'marketing',
    'prensa', 'pagos', 'cobranza', 'test', 'tests', 'prueba', 'pruebas', 'demo', 'dev',
})


def bo_email_parts(email):
    """(parte local sin +etiqueta, dominio) en minúsculas; ('', '') si no es un email."""
    text = (email or '').strip().lower()
    if text.count('@') != 1:
        return '', ''
    local, domain = text.split('@')
    return local.split('+', 1)[0], domain


def bo_customer_exclusion(email):
    """Motivo para no crear ni actualizar un cliente BO, o '' si es una persona normal."""
    local, domain = bo_email_parts(email)
    if not domain:
        return ''
    if any(domain == d or domain.endswith('.' + d) for d in BO_INTERNAL_EMAIL_DOMAINS):
        return f"{BO_SKIP_INTERNAL} ({email}): el dominio {domain} es del equipo o de un proveedor"
    if local in BO_ROLE_ALIASES:
        return f"{BO_SKIP_ALIAS} ({email}): es un buzón de rol, no una persona"
    return ''


def bo_name_key(name):
    """Nombre comparable: minúsculas, sin tildes, sin puntuación ni espacios repetidos."""
    import unicodedata
    text = unicodedata.normalize('NFKD', name or '').encode('ascii', 'ignore').decode()
    return ' '.join(re.sub(r'[^a-z0-9 ]', ' ', text.lower()).split())


def bo_pick_link_partner(full_name, phone_digits, candidates):
    """Contacto existente al que vincular un cliente BO con otro email, o ninguno.

    ``candidates``: dicts con ``id``, ``name``, ``phone_digits`` (solo dígitos) y ``protected``
    (empresa, usuario interno o la compañía). ``phone_digits`` del cliente BO ya debe venir
    validado (vacío si es un teléfono genérico). Se vincula solo con una coincidencia única:
      1. mismo teléfono (8 últimos dígitos) y mismo nombre o mismo nombre y apellido iniciales;
      2. si no hay teléfono, el mismo nombre completo (al menos nombre y apellido).
    Devuelve (id, motivo) o (None, motivo).
    """
    usable = [c for c in candidates if not c.get('protected')]
    key = bo_name_key(full_name)
    tokens = key.split()
    if len(tokens) < 2:
        return None, 'el nombre de BO no tiene nombre y apellido'
    same_name = [c for c in usable if bo_name_key(c['name']) == key]
    if phone_digits:
        tail = phone_digits[-8:]
        by_phone = [c for c in usable if (c.get('phone_digits') or '')[-8:] == tail]
        by_phone = [c for c in by_phone if bo_name_key(c['name']).split()[:2] == tokens[:2]
                    or c in same_name]
        if len(by_phone) == 1:
            return by_phone[0]['id'], 'mismo teléfono y nombre'
        if len(by_phone) > 1:
            return None, f'{len(by_phone)} contactos con el mismo teléfono y nombre'
    if len(same_name) == 1:
        return same_name[0]['id'], 'mismo nombre y apellido'
    if len(same_name) > 1:
        return None, f'{len(same_name)} contactos con el mismo nombre'
    return None, 'ningún contacto con el mismo nombre completo'


def bo_subscription_closed(order_state, subscription_state, bo_status):
    """True si BO informa una baja de un contrato que en Odoo ya está cancelado o terminado."""
    if (bo_status or '').strip().lower() not in SUBSCRIPTION_ENDED_STATES:
        return False
    return order_state == 'cancel' or subscription_state == '6_churn'
