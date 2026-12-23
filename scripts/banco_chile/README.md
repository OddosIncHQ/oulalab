# Panel del Banco de Chile → Odoo

Un userscript que corre en **Banconexión 2.0** (portal empresas del Banco de Chile). Lee la tabla de *Movimientos de cuentas* que tienes a la vista y manda a Odoo los movimientos que faltan en el diario de esa cuenta.

- **Solo lee la página.** No hace clic en nada del banco, no pide la clave del banco ni la guarda. Entras tú al portal, con tu clave y tu verificación.
- **No duplica.** Odoo reconoce cada movimiento por cuenta, fecha y N° de documento, con el mismo esquema `BCH-AAAAMMDD-<documento>` de las cartolas cargadas antes. Las líneas cargadas a mano se reconocen por fecha y monto.
- **Compara el saldo.** Después de enviar, dice si el saldo de Odoo a la última fecha es igual al del banco.
- **Se actualiza a mano, a propósito.** Corre en la página del banco, así que no se actualiza solo desde GitHub. Cada versión nueva se instala de nuevo desde el enlace de abajo, después de revisarla.

## Instalar

1. **En el PC** (Edge o Chrome): instala la extensión Tampermonkey. **En el iPad** (Safari): usa la app Userscripts, igual que con el panel de boletas.
2. Abre este enlace; la extensión ofrece instalarlo:
   `https://raw.githubusercontent.com/OddosIncHQ/oulalab/main/scripts/banco_chile/oulalab-banco.user.js`
3. Entra a Banconexión. Abre **Movimientos de cuentas** y elige la cuenta.
4. En el panel (abajo a la izquierda), toca **⚙︎** y pon:
   - la dirección de Odoo;
   - una API Key de Odoo (Preferencias → Seguridad de la cuenta).

   Es la misma clase de API Key del panel de boletas; puede ser otra.
5. Toca **Enviar a Odoo**. Si la tabla tiene varias páginas, envía cada una.

Si el panel no reconoce la tabla, toca **mandar diagnóstico**. A Odoo llega cómo está armada la página, sin montos ni glosas, como nota en el diario del banco.

## Requisitos

- Módulo `oulalab_buk_sii_import` 1.7.5 o superior: modelo `oulalab.banco.panel`.
- En Odoo, el diario de la cuenta debe tener su cuenta bancaria, con el mismo número que muestra el portal.
- El usuario de la API Key necesita permiso para crear líneas de cartola: Contabilidad → Facturación y más.
- Si el banco lo permite, conviene entrar al portal con un usuario de solo consulta.

## Pruebas

`npm install && npm test`. Usa páginas simuladas del portal y un Odoo falso, con datos ficticios.
