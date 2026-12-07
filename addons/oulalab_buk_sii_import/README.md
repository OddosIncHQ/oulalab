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
