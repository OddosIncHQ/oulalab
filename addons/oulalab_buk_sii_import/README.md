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
- **Receptor:** RUT, nombre, dirección y comuna del cliente.
- **Detalle:** código = código del producto (referencia interna): el plan ("202605PREMIUM") o
  la prenda ("PV26SHN-…"). Plan: "1 mes 04112026 hasta 03122026", sacado de la glosa del
  período. Book The Look: "1000342 Conjunto Tavira" y debajo "Arriendo conjunto Tavira" (venta
  directa y subasta: "Venta …"). Montos con IVA.
- **Precio de Book The Look:** valor unitario = precio público de la prenda (su precio de
  arriendo en Odoo) y la diferencia con lo cobrado como descuento. Si la prenda no tiene precio
  de arriendo y la clienta era suscriptora activa, el precio público se calcula como lo cobrado
  más el 20 % de rebaja de suscriptora (solo si da un precio redondo), y la fila lo avisa.
- **Referencia:** CONTRATO / OULAPLAN202611 / 04087, o CONTRATO / BTLRO2026 / 1000342 (prefijo y
  número del pedido del arriendo).
- **Estado:**
  - *Lista para emitir:* pago confirmado por la nota del pago BO en "paid" con la misma
    referencia de Mercado Pago, por la liberación en la cartola o por un pago en línea de Odoo.
  - *Folio ingresado: falta publicar:* el borrador ya tiene folio; publícalo en Odoo.
  - *Revisar el pago:* Book The Look o venta sin referencia de pago en Odoo.
  - *Ya tiene boleta:* hay una boleta publicada para el mismo período u orden; no la emitas.
  - *Sin pago confirmado:* el período no tiene pago, o BO lo informa como no pagado.

La fila sale de la lista cuando la factura se publica con su folio o la orden queda facturada.
La lista se actualiza al abrir el menú, con el botón **Actualizar** y cada 2 horas.
