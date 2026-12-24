# -*- coding: utf-8 -*-
"""Formato de los datos que pide el portal de boletas de Mercado Pago.

Funciones puras (sin Odoo) que arman cada campo tal como se escribe en el portal, siguiendo
las boletas de ejemplo de OulaLab:

* Código: el código de barras del producto o, si no tiene, su referencia interna: el plan
  ("202605PREMIUM") o la prenda ("DRSALPMADMDM02"). Máximo 15 caracteres (ver codigo_portal).
  El contrato o pedido va en la referencia.
* Plan: detalle "1 mes 04112026 hasta 03122026"; referencia CONTRATO / OULAPLAN202611 / 04087.
* Book The Look: detalle "1000342 Conjunto Tavira" y debajo "Arriendo conjunto Tavira";
  referencia CONTRATO / BTLRO2026 / 1000342 (prefijo y número del pedido del arriendo). Valor
  unitario = precio público y, con tarifa de suscriptora, descuento del 20 %.
* Venta directa o subasta: igual que Book The Look, con "Venta" en vez de "Arriendo".
"""
import html
import re
from datetime import date, datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

# "1 mes 04-11-2026 hasta 03-12-2026" (glosa que la suscripción de Odoo pone en cada período).
GLOSA_RE = re.compile(
    r'(\d+)\s*mes(?:es)?\s+(\d{1,2})[-/](\d{1,2})[-/](\d{4})\s+hasta\s+(\d{1,2})[-/](\d{1,2})[-/](\d{4})',
    re.IGNORECASE,
)
REF_MENSUAL_RE = re.compile(r'^(OULAPLAN|LIQVTA|LIQSUB)-(\d{6})-(\d+)$')
REF_BTL_RE = re.compile(r'^BTL-RO-(\d{4})(\d+)$')
# Solo las referencias de cobros recurrentes terminan en el ID del pago de Mercado Pago; las de
# checkout terminan en una marca de tiempo.
MP_RECURRENTE_RE = re.compile(r'^mp-recurring:[^:]+:(\d+)$')
# Nota que deja el sync por cada pago BO en el contrato (sale_order.upsert_from_bo_payment):
# "Estado BO: <b>paid</b> ... Ref: <code>...</code> | Fecha: ...". Las notas antiguas dicen
# "Cobro Mensual BO ... Estado: <b>paid</b> ... | Fecha pago: ..." y algunas quedaron escapadas.
NOTA_PAGO_BO_RE = re.compile(
    r'Estado(?: BO)?:\s*<b>([^<]*)</b>.*?Ref:\s*<code>([^<]*)</code>'
    r'(?:\s*\|\s*Fecha(?: pago)?:\s*([^<\s|]+))?',
    re.DOTALL,
)
CODIGO_RE = re.compile(r'^\[[^\]]*\]\s*')
TALLA_RE = re.compile(r'\s+Talla\s+.*$', re.IGNORECASE)

TIPOS = {'OULAPLAN': 'plan', 'LIQVTA': 'venta', 'LIQSUB': 'venta'}
VERBOS = {'btl': 'Arriendo', 'venta': 'Venta'}


def tipo_de(origen):
    """'plan', 'btl', 'venta' u 'otro' según el nombre de la orden o contrato."""
    origen = (origen or '').strip()
    mensual = REF_MENSUAL_RE.match(origen)
    if mensual:
        return TIPOS[mensual.group(1)]
    if REF_BTL_RE.match(origen):
        return 'btl'
    return 'otro'


def referencia(origen):
    """(doc_ref, folio, cod_ref) de la sección "Referencias a otros documentos"."""
    origen = (origen or '').strip()
    mensual = REF_MENSUAL_RE.match(origen)
    if mensual:
        return 'CONTRATO', f'{mensual.group(1)}{mensual.group(2)}', mensual.group(3)
    btl = REF_BTL_RE.match(origen)
    if btl:
        return 'CONTRATO', f'BTLRO{btl.group(1)}', btl.group(2)
    return '', '', ''


def formato_rut(vat):
    """'11.111.111-1' / 'CL111111111' -> '11111111-1'. Vacío si no parece RUT."""
    limpio = re.sub(r'[^0-9kK]', '', re.sub(r'^CL', '', (vat or '').strip(), flags=re.IGNORECASE))
    if len(limpio) < 2 or not limpio[:-1].isdigit():
        return ''
    return f'{int(limpio[:-1])}-{limpio[-1].upper()}'


def periodo_glosa(texto):
    """(meses, inicio, fin) de la glosa "1 mes 04-11-2026 hasta 03-12-2026", o None."""
    hallado = GLOSA_RE.search(texto or '')
    if not hallado:
        return None
    g = [int(x) for x in hallado.groups()]
    try:
        inicio = datetime(g[3], g[2], g[1]).date()
        fin = datetime(g[6], g[5], g[4]).date()
    except ValueError:
        return None
    return (g[0], inicio, fin) if fin >= inicio else None


def detalle_plan(texto):
    """Detalle del plan como en la boleta: "1 mes 04112026 hasta 03122026"."""
    periodo = periodo_glosa(texto)
    if not periodo:
        return ''
    meses, inicio, fin = periodo
    unidad = 'mes' if meses == 1 else 'meses'
    return f"{meses} {unidad} {inicio.strftime('%d%m%Y')} hasta {fin.strftime('%d%m%Y')}"


def nombre_prenda(nombre, marca=''):
    """'The Iq Collection Conjunto Tavira Talla L' + marca 'The IQ Collection' -> 'Conjunto Tavira'."""
    texto = CODIGO_RE.sub('', (nombre or '').split('\n')[0]).strip()
    marca = (marca or '').strip()
    if marca and texto.casefold().startswith(marca.casefold()):
        texto = texto[len(marca):].strip(' -—')
    texto = ' '.join(TALLA_RE.sub('', texto).split())
    if texto.isupper():
        texto = texto.title()
    return texto


def detalle_prenda(tipo, cod_ref, nombre):
    """('1000342 Conjunto Tavira', 'Arriendo conjunto Tavira') para Book The Look y ventas."""
    nombre = (nombre or '').strip()
    detalle = ' '.join(x for x in (cod_ref, nombre) if x)
    verbo = VERBOS.get(tipo)
    adicional = f'{verbo} {nombre[:1].lower()}{nombre[1:]}' if verbo and nombre else ''
    return detalle, adicional


def montos_linea(precio_total, cantidad, descuento_pct=0.0):
    """(cantidad, valor unitario, descuento, subtotal) en pesos, IVA incluido como en la boleta."""
    cantidad = cantidad or 1
    cant = int(cantidad) if float(cantidad).is_integer() else cantidad
    subtotal = int(round(precio_total or 0))
    pct = descuento_pct or 0.0
    if 0 < pct < 100:
        unitario = int(round((precio_total or 0) / cantidad / (1 - pct / 100.0)))
        descuento = int(round(unitario * cantidad - subtotal))
    else:
        unitario = int(round((precio_total or 0) / cantidad))
        descuento = 0
    return cant, unitario, descuento, subtotal


# El portal no acepta un código de producto de más de 15 caracteres ("Máximo 15 caracteres").
LARGO_CODIGO = 15
# El correlativo de la unidad: los dígitos del final (5 como máximo; antes puede venir la talla).
CORRELATIVO_RE = re.compile(r'^(.*?)(\d{1,5})$')


def codigo_portal(barcode, referencia, limite=LARGO_CODIGO):
    """(código, recortado) de un producto para el portal: su código de barras o, si no tiene,
    su referencia interna.

    Si no cabe en 15 caracteres, se quitan los ceros a la izquierda del correlativo final (sus
    últimos 5 dígitos como máximo), dejando al menos dos dígitos: DRSALPMADMDM00002 ->
    DRSALPMADMDM02, …MDM00123 -> …MDM123. Si aun así no cabe, se corta el texto que va antes
    del correlativo y ``recortado`` es True (la fila lo avisa)."""
    codigo = (barcode or referencia or '').strip()
    if len(codigo) <= limite:
        return codigo, False
    partes = CORRELATIVO_RE.match(codigo)
    if not partes:
        return codigo[:limite], True
    texto, numero = partes.groups()
    numero = numero.lstrip('0').rjust(min(2, len(numero)), '0')
    if len(texto) + len(numero) <= limite:
        return texto + numero, False
    return texto[:max(limite - len(numero), 0)] + numero, True


# Book The Look: con tarifa de suscriptora se paga el precio público menos este porcentaje.
DESCUENTO_SUSCRIPTORA = 20.0
# Días que el contrato del plan debe seguir después de la reserva para la tarifa de suscriptora.
DIAS_SUSCRIPTORA_BTL = 15


def tarifa_suscriptora(contratos, reserva):
    """¿Tarifa de suscriptora en un Book The Look reservado el día ``reserva``?

    Un BTL es un arriendo puntual y no exige ser suscriptora, pero tiene la tarifa quien tiene un
    contrato del plan activo al reservar: iniciado a más tardar ese día y sin fecha de término, o
    con término más de 15 días después de la reserva. ``contratos``: [(inicio, término o None)]."""
    if not reserva:
        return False
    limite = reserva + timedelta(days=DIAS_SUSCRIPTORA_BTL)
    return any(inicio and inicio <= reserva and (not termino or termino > limite)
               for inicio, termino in contratos)


def montos_btl(precio_total, cantidad, publico=None, suscriptora=False):
    """(cantidad, valor unitario, descuento, subtotal, origen) de una prenda Book The Look con el
    precio público como valor unitario y la rebaja como descuento, como en la boleta.

    * ``publico``: precio público con IVA de la prenda, si Odoo lo tiene; si es mayor que lo
      cobrado, la diferencia va como descuento (origen 'precio').
    * Sin precio público, si la clienta tenía tarifa de suscriptora se reconstruye el público
      como cobrado / 0,8, pero solo si da un precio redondo (múltiplo de $1.000) (origen
      'suscriptora').
    * Si no, el valor unitario es lo cobrado, sin descuento (origen '').
    """
    cant, unitario, descuento, subtotal = montos_linea(precio_total, cantidad)
    n = cantidad or 1
    if publico and round(publico) * n > subtotal + 1:
        unitario = int(round(publico))
        return cant, unitario, int(round(unitario * n - subtotal)), subtotal, 'precio'
    if suscriptora and subtotal > 0:
        reconstruido = int(round(subtotal / n / (1 - DESCUENTO_SUSCRIPTORA / 100.0)))
        if reconstruido % 1000 == 0 and \
                abs(round(reconstruido * (1 - DESCUENTO_SUSCRIPTORA / 100.0)) * n - subtotal) <= 1:
            return cant, reconstruido, int(round(reconstruido * n - subtotal)), subtotal, 'suscriptora'
    return cant, unitario, descuento, subtotal, ''


def porcentaje_descuento(unitario, cantidad, descuento):
    """(porcentaje, exacto): el portal pide el descuento como porcentaje ("% Dcto.", hasta 2
    decimales) y calcula el monto. ``exacto`` dice si ese porcentaje vuelve a dar el mismo monto
    en pesos (p. ej. $23.000 sobre $115.000 = 20 %; $10.000 sobre $149.000 no da exacto)."""
    base = (unitario or 0) * (cantidad or 1)
    if not descuento or base <= 0:
        return 0.0, True
    pct = round(descuento * 100.0 / base, 2)
    return pct, int(round(base * pct / 100.0)) == int(round(descuento))


def texto_porcentaje(pct):
    """20.0 -> '20'; 12.5 -> '12,5' (coma decimal, como el portal)."""
    if not pct:
        return ''
    texto = f'{pct:.2f}'.rstrip('0').rstrip('.')
    return texto.replace('.', ',')


# Tipo de documento de la referencia en el portal (lista "Tipo Documento").
DOC_REF_PORTAL = {'CONTRATO': '803'}


def mp_payment_id(ref):
    """ID del pago de Mercado Pago de una referencia 'mp-recurring:<preaprobación>:<id>'."""
    hallado = MP_RECURRENTE_RE.match((ref or '').strip())
    return hallado.group(1) if hallado else ''


def emparejar_en_orden(periodos, pagos):
    """Un pago por período, en orden: el pago más antiguo que no está asociado a ninguna boleta
    corresponde al período más antiguo que no tiene pago, aunque el pago sea anterior o
    posterior a la boleta (la glosa manda: es el período que se cobra).

    periodos: [(inicio del período, id de la boleta)]; pagos: [(fecha del pago, id del pago)].
    Devuelve {id de la boleta: id del pago}. Los períodos que sobran quedan sin pago y los
    pagos que sobran quedan libres para el período siguiente."""
    return {periodo[-1]: pago[-1] for periodo, pago in zip(sorted(periodos), sorted(pagos))}


def estado_pago_reserva(total, cobrado, devuelto, por_asociar):
    """Estado del pago de una reserva Book The Look, buscado por su referencia (nunca por monto).

    total: total de la boleta; cobrado: suma de los cobros de la cartola de Mercado Pago con la
    referencia de la reserva; devuelto: lo que Mercado Pago devolvió de esos cobros (positivo);
    por_asociar: saldo de esos cobros aún sin asociar en la cuenta de la clienta, o None si el
    cobro no está conciliado con ella.

    Devuelve 'sin_cobro', 'devuelto', 'sin_conciliar', 'asociado' (ya está en otro documento),
    'devolucion_parcial', 'monto_distinto' u 'ok'."""
    if cobrado < 0.5:
        return 'sin_cobro'
    if devuelto > cobrado - 0.5:
        return 'devuelto'
    if por_asociar is None:
        return 'sin_conciliar'
    if por_asociar < 0.5:
        return 'asociado'
    if devuelto >= 0.5:
        return 'devolucion_parcial'
    if abs(por_asociar - total) >= 0.5:
        return 'monto_distinto'
    return 'ok'


def estado_nota_pago(body, ref):
    """(estado, fecha ISO) de la nota de pago BO con esa referencia, o None."""
    ref = (ref or '').strip()
    for hallado in NOTA_PAGO_BO_RE.finditer(html.unescape(body or '')):
        if hallado.group(2).strip() == ref:
            return hallado.group(1).strip().lower(), (hallado.group(3) or '').strip()
    return None


def dia_chile(fecha_iso):
    """'2026-12-16T23:02:39.183Z' -> date en hora de Chile (el 16 queda 16 aunque sea de noche)."""
    texto = (fecha_iso or '').strip()
    if not texto:
        return None
    try:
        momento = datetime.fromisoformat(texto.replace('Z', '+00:00'))
    except ValueError:
        return None
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    if ZoneInfo is not None:
        momento = momento.astimezone(ZoneInfo('America/Santiago'))
    return momento.date()


# Representación de la boleta que muestra el portal después de emitirla (el PDF de la ventana
# "Visualización del DTE", hecho desde HTML). Su texto trae, en este orden:
#   R.U.T.:11.111.111-1 / BOLETA ELECTRÓNICA / N°17046 / Domingo  20 de Diciembre del 2026 /
#   RECEPTOR / RUT : 22222222-2 / ... / TOTAL $ 149.000
# La vista previa dice "N° 0". La boleta exenta (41) dice "BOLETA EXENTA ELECTRÓNICA".
MESES = {
    'enero': 1, 'febrero': 2, 'marzo': 3, 'abril': 4, 'mayo': 5, 'junio': 6, 'julio': 7,
    'agosto': 8, 'septiembre': 9, 'setiembre': 9, 'octubre': 10, 'noviembre': 11, 'diciembre': 12,
}
DTE_DOCUMENTO_RE = re.compile(
    r'BOLETA\s+(EXENTA\s+)?ELECTR[ÓO]NICA\s*N\s*[°º.]*\s*(\d{1,10})', re.IGNORECASE)
DTE_FECHA_RE = re.compile(
    r'(\d{1,2})\s+de\s+([A-Za-zÁÉÍÓÚáéíóú]+)\s+del?\s+(\d{4})', re.IGNORECASE)
RUT_TEXTO = r'(\d{1,2}(?:\.?\d{3}){2}-[\dkK])'
DTE_RUT_EMISOR_RE = re.compile(r'R\.\s*U\.\s*T\.?\s*:?\s*' + RUT_TEXTO, re.IGNORECASE)
DTE_RUT_RECEPTOR_RE = re.compile(r'\bRUT\s*:?\s*' + RUT_TEXTO, re.IGNORECASE)
DTE_RECEPTOR_RE = re.compile(r'\bRECEPTOR\b', re.IGNORECASE)
DTE_TOTAL_RE = re.compile(r'\bTOTAL\s*\$\s*:?\s*(\d{1,3}(?:\.\d{3})+|\d+)', re.IGNORECASE)


def leer_dte(texto):
    """Datos de la boleta que mostró el portal, desde el texto de su PDF:
    {'folio': int (0 en la vista previa) o None, 'exenta': bool, 'fecha': date o None,
     'rut_emisor': '11111111-1' o '', 'rut_receptor': '22222222-2' o '', 'total': int o None}."""
    texto = texto or ''
    datos = {'folio': None, 'exenta': False, 'fecha': None, 'rut_emisor': '',
             'rut_receptor': '', 'total': None}
    documento = DTE_DOCUMENTO_RE.search(texto)
    if documento:
        datos['folio'] = int(documento.group(2))
        datos['exenta'] = bool(documento.group(1))
    emisor = DTE_RUT_EMISOR_RE.search(texto)
    if emisor:
        datos['rut_emisor'] = formato_rut(emisor.group(1))
    # La fecha de emisión va debajo del folio ("Domingo  20 de Diciembre del 2026").
    for hallada in DTE_FECHA_RE.finditer(texto, documento.end() if documento else 0):
        mes = MESES.get(hallada.group(2).lower())
        if not mes:
            continue
        try:
            datos['fecha'] = date(int(hallada.group(3)), mes, int(hallada.group(1)))
        except ValueError:
            continue
        break
    receptor = DTE_RECEPTOR_RE.search(texto)
    if receptor:
        rut = DTE_RUT_RECEPTOR_RE.search(texto, receptor.end())
        if rut:
            datos['rut_receptor'] = formato_rut(rut.group(1))
    totales = DTE_TOTAL_RE.findall(texto)
    if totales:
        datos['total'] = int(totales[-1].replace('.', ''))
    return datos
