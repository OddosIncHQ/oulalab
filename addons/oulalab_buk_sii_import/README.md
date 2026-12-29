# oulalab_buk_sii_import

Módulo de Odoo 18/19 (Localización Chile) para:
1. Importar la **Centralización Contable** de **BUK** (`.xlsx`) generando 1 asiento contable por trabajador.
2. Importar **RCV de Compras y Ventas** del **SII** (`.csv`) y **Boletas de Honorarios Electrónicas (BHE)**.
3. Sincronizar automáticamente el RCV vía **SimpleAPI-RCV** (opcional, con cron desactivado por defecto).

## Configuración inicial recomendada (según plan de cuentas de Oulalab)

### 1. Ajustes de Contabilidad -> Importación BUK y SII (Chile)
- **Diario de Remuneraciones (BUK)**: `Salarios`
- **Diarios SII**: Compras, Ventas y Boletas de Honorarios
- **Impuestos**: IVA 19% Compras, IVA 19% Ventas, Retención Honorarios (BHE)

### 2. Mapeo de Cuentas BUK (Contabilidad -> Configuración -> Mapeos BUK)
| Cuenta Contable BUK | Cuenta Contable Odoo | Aplicar Analítica |
|---|---|---|
| 1, 2, 5, 21, 23, 25, 61, 63, 69 | Sueldos Administración | Sí |
| 8, 10, 11, 22, 24, 26, 60, 62, 64, 70 | Cotizaciones Por Pagar | No |
| 12 | Impuesto Por Pagar | No |
| 30 | Sueldo Por Pagar | No |

### 3. Mapeo Analítico por Trabajador
Registrar el RUT de cada trabajador con su cuenta analítica correspondiente (ej. Andrés Klawer -> 373, Macarena Loy -> 374, Juan José Lasen -> 376).

## Boletas por emitir (portal de boletas de Mercado Pago)

El portal de boletas de Mercado Pago no tiene API ni carga por archivo, así que cada boleta se
emite a mano. **Contabilidad › Clientes › Boletas por emitir (portal MP)** junta lo que falta
emitir y deja cada dato en el formato del portal, con un botón para copiarlo:

- **Qué aparece:** los borradores de factura con documento 39 (los del plan los crea la
  suscripción en cada período) y las órdenes confirmadas sin factura (Book The Look, venta
  directa, subasta y contratos del plan que todavía no tienen el borrador del período).
- **Receptor:** RUT, nombre, dirección, comuna y correo del cliente. Si la boleta lleva RUT y
  el cliente no tiene dirección, la fila lo avisa (el portal la exige).
- **Detalle:** código = código de barras del producto o, si no tiene, su referencia interna:
  el plan ("202605PREMIUM") o la prenda. El portal acepta hasta 15 caracteres: si no cabe, se
  quitan los ceros a la izquierda del correlativo final, dejando al menos dos dígitos
  (DRSALPMADMDM00002 → DRSALPMADMDM02; …MDM00123 → …MDM123). Si aun así no cabe, se corta el
  texto antes del correlativo y la fila lo avisa. Plan: "1 mes 04112026 hasta 03122026",
  sacado de la glosa del período. Book The Look: "1000342 Conjunto Tavira" y debajo "Arriendo
  conjunto Tavira" (venta directa y subasta: "Venta …"). Montos con IVA. El descuento va también como porcentaje
  ("% Dcto.", que es lo que pide el portal); si el porcentaje no da el mismo monto, la fila lo
  avisa.
- **Precio de Book The Look:** valor unitario = precio público de la prenda (su precio de
  arriendo en Odoo) y la diferencia con lo cobrado como descuento. Si la prenda no tiene precio
  de arriendo y la clienta tenía tarifa de suscriptora, el precio público se calcula como lo
  cobrado más el 20 % de rebaja (solo si da un precio redondo), y la fila lo avisa. Un BTL es un
  arriendo puntual y no exige ser suscriptora; tiene la tarifa quien tiene un contrato del plan
  activo al reservar (la fecha de la orden BTL-RO), sin fecha de término o con término más de
  15 días después de la reserva.
- **Referencia:** CONTRATO / OULAPLAN202611 / 04087, o CONTRATO / BTLRO2026 / 1000342 (prefijo y
  número del pedido del arriendo).
- **Estado** (mandan los pagos registrados en Odoo, que se concilian con la cartola de Mercado
  Pago y el Banco de Chile; lo que informa el BO solo se muestra como aviso):
  - *Lista para emitir:* la boleta ya está conciliada con un pago de banco o caja, hay un pago
    en línea de Odoo, o la clienta tiene un pago sin asociar por el total que le corresponde a
    esta boleta según "un pago por período, en orden" (ver abajo). En Book The Look, el cobro
    de la reserva, buscado por su referencia (ver abajo).
  - *Folio ingresado: falta publicar:* el borrador ya tiene folio; publícalo en Odoo.
  - *Revisar el pago:* el pago está conciliado solo en parte; la liberación de Mercado Pago está
    en la cartola pero sin conciliar con la clienta; venta sin pago en Odoo; o Book The Look
    sin la referencia del pago en BO, con el cobro asociado a otro documento o en la cuenta de
    otro contacto, o con un monto que no calza con la boleta.
  - *Ya tiene boleta:* hay una boleta publicada para el mismo período u orden; no la emitas.
  - *Sin pago confirmado:* Odoo no tiene el pago del período. Si el BO lo informa como pagado,
    la fila lo dice, pero no queda lista hasta que el pago esté en Odoo.

**Un pago por período, en orden:** la glosa de Odoo manda (es el período que se cobra) y el pago
puede ser anterior o posterior a la boleta. El pago más antiguo de la clienta que no está
asociado a ninguna boleta corresponde al período más antiguo que no tiene pago: las boletas sin
pago del mismo total (en borrador o publicadas) se ordenan por el inicio del período de la glosa
y los pagos por fecha. Un pago sin asociar es un saldo a favor de la clienta en su cuenta por
cobrar que viene de un diario de banco o caja; por ejemplo, la liberación de la cartola de
Mercado Pago conciliada con la clienta.

**Book The Look: el pago de la reserva, por su referencia.** La reserva de BO es el arriendo (la
orden BTL-RO-*, con su fecha de inicio y término) y guarda el ID de su pago, que el sync deja en
la orden. Mercado Pago trae ese mismo ID como referencia externa del cobro, y la carga de la
cartola (Reporte de Liberaciones) lo guarda en cada liberación y devolución (también en las que
ya estaban cargadas, cuando vuelven a venir en el reporte). El panel busca el cobro de la
reserva solo por esa referencia, nunca por monto: una suscriptora puede arrendar un BTL por el
mismo valor de su plan. Si Mercado Pago devolvió el cobro, la fila queda sin pago. Los cobros de
reservas no se usan para boletas del plan ni de otras ventas.

**Pago asociado al publicar:** cuando el panel registra el folio y publica la boleta, Odoo la
concilia con el pago sin asociar que le corresponde y lo anota en el chatter. Ya no hace falta
confirmar la boleta y devolverla a borrador para asociar el pago: cada confirmación le pone el
número siguiente de la secuencia, un folio que no existe en el portal.

La fila sale de la lista cuando la factura se publica con su folio o la orden queda facturada.
La lista se actualiza al abrir el menú, con el botón **Actualizar** y cada 2 horas.

**Folio y fecha de la boleta:** los pone el portal al emitirla; Odoo nunca numera una boleta
(39 o 41) por su cuenta. La facturación automática de suscripciones (acción programada, usuario
del sistema) deja la boleta del período en borrador, sin folio ni fecha, con una nota en el
chatter. Antes la publicaba con el número siguiente de la secuencia y la fecha de la
renovación, folios que no existían en el portal. Una boleta que ya trae su folio (la registra
el panel o una persona) se publica como siempre, y la fecha es la del día de emisión.

### Emisión en el portal (asistente del iPad)

Las filas "Lista para emitir" que tienen borrador se pueden **Aprobar para emitir**. Al aprobar
se guarda una foto de los datos. En modo **Asistido** (el de uso diario), el asistente del iPad
(`scripts/boletas_mp_robot/ipad`, un userscript de Safari) muestra las aprobadas en el portal de
boletas y llena el formulario. La persona presiona Previsualizar y Emitir con su propia sesión de
Mercado Pago, y el folio vuelve a Odoo, que lo escribe en el borrador y lo publica con la fecha
de emisión. La columna **Robot** muestra el estado y el detalle queda en
**Contabilidad › Clientes › Emisiones del robot**:

- *Aprobada* → *Emitiendo* (el iPad la está llenando) → *Emitida* (con folio).
- *Error*: no se emitió; corrige y **Volver a aprobar**.
- *Revisar en el portal*: quedó *Emitiendo* más de 30 minutos sin folio (o el robot de una VM
  presionó Emitir y algo no calzó). Nunca se reintenta sola.
- *Cancelada*: se quitó la aprobación, dejó de estar lista, cambiaron sus datos o se publicó
  a mano.

**Folio y PDF, solos:** después de Emitir, el portal muestra la boleta en la ventana
"Visualización del DTE" (un PDF, sin el folio en el texto de la página). El panel manda ese PDF
a Odoo, que lee el folio, la fecha, el RUT del emisor y del receptor y el total. Si todo calza
con la emisión y la fecha es de hoy (o de anoche, si se emitió antes de medianoche), registra
el folio, publica la boleta con esa fecha y le adjunta el PDF (queda como adjunto principal,
con una nota en el chatter). Si algo no calza, no registra nada: el panel muestra el motivo y
el folio leído (o el siguiente al último publicado) para registrarlo a mano, y el PDF se
adjunta igual si dice ese folio. Si la ventana del portal muestra una boleta que ya está
publicada en Odoo sin su PDF (por ejemplo, abierta desde Reportes), el panel se lo adjunta.

El PDF del portal usa fuentes Type0 (Identity-H) con un mapa /ToUnicode. Si la librería de PDF
de Odoo no encuentra la boleta en su texto (PyPDF2 1.26, en Python 3.10, lo devuelve vacío),
Odoo usa su lector propio (`models/pdf_texto.py`), que arma el texto con esos mapas. Con la
vista previa ("N° 0") en la ventana, el panel pide `asistente_probar_pdf`, que solo dice qué
leyó Odoo (sin registrar nada), y avisa antes de emitir si no puede leerla.

Antes de llenar, Odoo revisa que la boleta siga lista y con los mismos datos; el panel compara
el total del formulario con Odoo, y Odoo rechaza un folio que ya esté en otra boleta. En
**Contabilidad › Clientes › Robot de boletas MP** se elige el modo (Asistido / Pausado y, para el
robot de una VM, Ensayo / Emitir), los datos del emisor y a quién avisar.

El robot de una VM (`scripts/boletas_mp_robot`) hace todo solo, pero Mercado Pago no acepta
iniciar sesión desde servidores en la nube: queda para pruebas. Ver
`scripts/boletas_mp_robot/README.md`.
