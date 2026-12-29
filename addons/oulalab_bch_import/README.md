# oulalab_bch_import

Ingesta de movimientos de **Banco de Chile** (leídos por el panel del
navegador desde Banconexión 2.0) a `account.bank.statement.line` en Odoo,
**sin descargar archivo** y **sin duplicar**.

La categorización (partner / contrapartida) la siguen resolviendo los
modelos de conciliación de Odoo, igual que las líneas que ya tienes en el
diario `BCH`.

## Instalación

1. Copia la carpeta `oulalab_bch_import/` a tu ruta de addons (en Odoo.sh, al
   repo `OddosIncHQ/oulalab`, junto a `oulalab_bo_sync`).
2. Actualiza la lista de apps e instala **OulaLab · Importador Banco de Chile**.
3. Agrega el campo `x_bch_import_ref` a la cuenta 604 ya queda disponible en
   `account.bank.statement.line` (no requiere configuración).

Depende sólo de `account`.

## Cómo lo usa el panel

El panel (pestaña/extensión con tu sesión de Odoo iniciada) hace un `POST`
a `/oulalab/bch/import` con la lista de movimientos que scrapeó. Como es
`auth="user"`, **tú ya pasaste el MFA del banco a mano** y Odoo autentica con
tu propia sesión; no se guardan credenciales en ningún lado.

### Contrato JSON (entrada)

```json
{
  "jsonrpc": "2.0",
  "method": "call",
  "params": {
    "journal_code": "BCH",
    "movements": [
      {
        "date": "22/12/2026",
        "payment_ref": "Pago: Facebk *msmhxqsh6",
        "amount": -201287,
        "external_id": ""
      },
      {
        "date": "28/12/2026",
        "payment_ref": "Traspaso De: Oulalab Chile Spa",
        "amount": 149000
      }
    ]
  }
}
```

Campos por movimiento:

| Campo | Obligatorio | Notas |
|---|---|---|
| `date` / `fecha` | sí | `DD/MM/YYYY` o `YYYY-MM-DD` |
| `amount` | sí* | con signo: **+ abono / − cargo** |
| `cargo` + `abono` | sí* | alternativa a `amount` (ambos positivos) |
| `payment_ref` / `description` / `glosa` | no | glosa; si falta, "Movimiento Banco de Chile" |
| `external_id` / `nro_docto` / `doc` | no | id único del banco → **dedupe exacto** (recomendado) |

\* Debes enviar `amount`, **o bien** `cargo`/`abono`.

### Respuesta

```json
{
  "journal_id": 55,
  "journal_code": "BCH",
  "created": [2744, 2745],
  "created_count": 2,
  "created_lines": [
    {"id": 2744, "date": "2026-12-22", "amount": -201287.0, "payment_ref": "Pago: Facebk *msmhxqsh6"}
  ],
  "skipped": 0,
  "errors": []
}
```

### Snippet de ejemplo (fetch desde el panel)

```javascript
async function enviarAOdoo(movimientos) {
  const r = await fetch("https://we.oulalab.com/oulalab/bch/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "include", // usa tu sesión de Odoo
    body: JSON.stringify({
      jsonrpc: "2.0",
      method: "call",
      params: { journal_code: "BCH", movements: movimientos },
    }),
  });
  const data = await r.json();
  console.log("Creadas:", data.result.created_count, "Omitidas:", data.result.skipped);
  return data.result;
}
```

> Si el panel vive en el portal del banco (otro origen), necesitarás resolver
> CORS/sesión. Lo más simple es que el panel corra como pestaña/extensión que
> hable con Odoo con tu cookie de sesión (`credentials: "include"`).

### Llamada por ORM / RPC (alternativa al controller)

```python
env["account.bank.statement.line"].import_bch_movements(movimientos, journal_code="BCH")
```

## Deduplicación

- **Con `external_id`:** no se crea si ya existe una línea con ese ref en el
  diario. Idempotente de forma exacta. Úsalo si el banco te da el Nº de
  documento u otro id estable.
- **Sin `external_id`:** se deduplica por `(fecha, monto)` contando cuántas
  líneas con ese día y monto ya existen en el diario, y creando sólo el
  excedente. Se usa `(fecha, monto)` y **no** la glosa a propósito: así un
  movimiento reetiquetado en Odoo (p. ej. `Compra de Dólares` vs
  `Cambios y Comercio Exterior`, mismo día y monto) **no se duplica**.
  **Para que sea exacto, el panel debe enviar el SET COMPLETO de la ventana**
  (p. ej. todos los movimientos del día o de los últimos N días), no sólo los
  nuevos. Así, reenviar la misma ventana no duplica, y un movimiento realmente
  nuevo del mismo día y monto que otro también se crea (por conteo).
  Caso límite: dos transacciones distintas con **idéntico día y monto** no se
  pueden distinguir sin `external_id`; se crea el número correcto de líneas,
  pero si necesitas trazabilidad exacta, envía `external_id`.

## Notas

- El diario se resuelve por **código** (`BCH`), no por id fijo.
- Las líneas quedan posteadas y **sin conciliar** (`is_reconciled = false`),
  listas para que las reglas de conciliación les asignen contrapartida.
- Montos en CLP (enteros). El signo manda: negativo = cargo, positivo = abono.

## Panel del navegador (userscript)

`static/panel/oulalab_bch_panel.user.js` es un userscript que corre en el portal
de Banco de Chile, lee la tabla de movimientos **por el nombre de sus columnas**
(robusto a cambios de clases CSS) y la envía a Odoo. No descarga archivo.

Gestores compatibles:
- **Chrome / Edge:** Tampermonkey.
- **Safari (macOS y iPad/iOS 15.1+):** extensión *Userscripts* (de Quoid).

Como la página del banco es **otro origen** que Odoo y la cookie de sesión no
viaja en un POST cross-site (SameSite), el userscript usa el endpoint público
`POST /oulalab/bch/push` autenticado por **token**. Además, usa `GM.xmlHttpRequest`
(con `@connect we.oulalab.com`), que corre en el contexto de la extensión y por
eso **evade el CSP del portal** (un `fetch` normal desde la página sería bloqueado
por `connect-src`).

### Configuración del token (una vez)

1. En Odoo: **Ajustes → Técnico → Parámetros del sistema**, crea:
   - Clave: `oulalab_bch.import_token`
   - Valor: un token aleatorio (p. ej. `openssl rand -hex 24`).
2. En el userscript, pon ese mismo valor en `CONFIG.TOKEN`.
3. Instala el userscript en tu gestor (Tampermonkey en Chrome, *Userscripts* en
   Safari/iPad). Debe conservar el `@connect we.oulalab.com`.
   En iPad: instala la app *Userscripts*, define una carpeta, activa la extensión
   en Ajustes → Safari → Extensiones y concédele permiso en el portal del banco.

### Uso

Abre el portal, ve a los movimientos de la cuenta (ajusta el rango de fechas
que quieras cargar), y pulsa el botón flotante **"Enviar a Odoo"**. El panel
scrapea la tabla visible y la envía; Odoo crea solo lo que falta (dedupe) y te
muestra creados / omitidos.

> Para dedupe exacto, deja en pantalla el **set completo de la ventana** (p. ej.
> todo el mes), no solo los nuevos. Reenviar no duplica.

### Seguridad

- El token vive en el userscript (tu máquina) y en un parámetro de Odoo. Puedes
  rotarlo cuando quieras cambiando ambos.
- El endpoint `push` sólo **crea líneas de extracto**; no lee ni expone otros
  datos. Aun así, trátalo como un secreto.
