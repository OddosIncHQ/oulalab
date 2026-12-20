# Robot de boletas del portal de Mercado Pago

El portal de boletas de Mercado Pago (gestion-boletas-mercadopago.qpos.cl) no tiene API ni
carga por archivo. Este robot hace lo mismo que una persona en ese portal, con la sesión que
tú inicias, y solo con las boletas que apruebas en Odoo:

1. En Odoo, **Contabilidad › Clientes › Boletas por emitir (portal MP)**, seleccionas las
   boletas "Lista para emitir" y presionas **Aprobar para el robot**. Odoo guarda una foto de
   los datos aprobados.
2. Cada 10 minutos el robot pregunta a Odoo si hay boletas aprobadas. Antes de emitir, Odoo
   revisa que sigan listas y con los mismos datos; si algo cambió, la saca de la cola.
3. El robot busca en **Reportes** del portal si ya hay una boleta del mismo RUT y monto en el
   período (para no duplicar), llena el formulario "Boleta Afecta (39)" con los datos de la
   lista, compara el total con Odoo y abre la vista previa.
4. **Modo ensayo**: se detiene en la vista previa (no presiona Emitir) y deja la captura en
   **Emisiones del robot**. **Modo emitir**: presiona Emitir, lee el folio, lo confirma en
   Reportes y lo devuelve a Odoo, que lo escribe en el borrador y lo publica con la fecha de
   emisión (lo mismo que haces a mano).

El modo (Pausado / Ensayo / Emitir), el correo, el teléfono y el giro del emisor se cambian en
Odoo: **Contabilidad › Clientes › Robot de boletas MP**. No hace falta entrar a la VM.

## Seguridad

- **El robot nunca ve ni guarda tu contraseña.** El inicio de sesión lo haces tú, en el
  navegador del robot, a través de una vista remota que solo existe mientras inicias sesión.
- La sesión de Mercado Pago queda guardada en la VM (`~/.boletas_mp/perfil`). Con la cuenta
  principal, quien entre a la VM podría usar esa sesión: mantén el acceso al proyecto de
  Google Cloud solo para ti y con verificación en dos pasos. Para cortarla: cierra las sesiones
  abiertas desde la seguridad de tu cuenta de Mercado Pago y, en la VM,
  `rm -rf ~/.boletas_mp/perfil`.
- Si Mercado Pago pide iniciar sesión o un código, el robot se detiene, no emite nada y Odoo
  te avisa. No intenta saltarse ninguna verificación.
- En ensayo nunca presiona Emitir. Con un total distinto al de Odoo, un campo que no aparece
  o un error del portal, se detiene sin emitir ("Error").
- Desde el clic en Emitir, cualquier problema queda como **"Revisar en el portal"**: nunca se
  reintenta solo. Si el robot se cae a medias, a los 30 minutos Odoo la marca para revisar y
  te avisa.

## Instalación (una vez, en la VM del puente de WhatsApp)

Desde Cloud Shell, entra a la VM como siempre (`gcloud compute ssh wa-odoo`) y corre:

```bash
cd ~/oulalab && git pull
cd scripts/boletas_mp_robot && ./instalar.sh
```

Instala la pantalla virtual (Xvfb), la vista remota (x11vnc + noVNC), usa el Google Chrome que
ya tiene la VM, agrega swap si falta memoria y crea `.env` copiando la conexión a Odoo del
puente de WhatsApp. Al final dice si se conectó a Odoo (`npm run probar`).

## Iniciar sesión (desde el iPad)

1. Abre Cloud Shell **en el navegador**: https://shell.cloud.google.com (la misma cuenta de
   Google y el proyecto de la VM del puente de WhatsApp).
2. Pega este comando (abre un túnel seguro a la VM y el navegador del robot):

   ```bash
   echo "Abre: https://8080-$WEB_HOST" ; gcloud compute ssh wa-odoo -- -L 8080:localhost:6080 -t 'cd ~/oulalab/scripts/boletas_mp_robot && npm run login'
   ```

   Si pregunta la zona, elige la de la VM.
3. Toca el enlace que imprime (o **Vista previa web › Vista previa en el puerto 8080**). Verás
   el Chrome del robot. Solo tu cuenta de Google puede abrir esa dirección.
4. Inicia sesión en Mercado Pago con tu usuario. Para escribir: menú lateral de noVNC › ícono
   de teclado. Si pide un código, ingrésalo.
5. Después del inicio de sesión el robot abre Boletas y facturas › Emisión. Cuando aparece el
   portal ("Hola, Oulalab"), la terminal dice ✅, guarda la sesión y cierra todo.

Repite estos pasos cuando Odoo avise "El robot de boletas necesita que inicies sesión".

## Primer uso

```bash
pm2 start index.js --name boletas-mp --time && pm2 save
```

1. En **Robot de boletas MP**, completa el correo, el teléfono y el giro del emisor (los que
   usas en el portal) y deja el modo en **Ensayo**.
2. Presiona **Reconocer el portal**: en el próximo ciclo el robot deja en el chatter del robot
   la estructura de los formularios (sin datos de clientes) para ajustar lo que haga falta.
3. Aprueba una o dos boletas en "Boletas por emitir". En 10 minutos (o con `npm run ciclo`)
   quedan en **Emisiones del robot** como "Ensayo OK", con la captura de la vista previa.
   Compárala con lo que harías a mano.
4. Cuando estés conforme, cambia el modo a **Emitir las aprobadas**. Desde ahí, lo aprobado se
   emite en el próximo ciclo.

## Día a día

- Apruebas en "Boletas por emitir"; la columna **Robot** muestra cómo va cada una.
- **Error**: no se emitió (el mensaje dice por qué). Corrige en Odoo y usa **Volver a aprobar**.
- **Revisar en el portal**: puede haberse emitido. Búscala en Reportes del portal: si está,
  ingresa el folio en el borrador y publícalo; si no, **No se emitió: volver a aprobar**.
- Para detenerlo: modo **Pausado** en Odoo (o `pm2 stop boletas-mp` en la VM).
- Qué está haciendo: `pm2 logs boletas-mp`.

## Comandos

| Comando | Qué hace |
|---|---|
| `./instalar.sh` | Instala o actualiza dependencias y crea `.env` |
| `npm run probar` | Prueba la conexión a Odoo (solo lee) |
| `npm run login` | Iniciar sesión en Mercado Pago (vista remota, ver arriba) |
| `npm run ciclo` | Un ciclo ahora, sin esperar los 10 minutos |
| `npm run reconocer` | Reconocimiento del portal ahora |
| `pm2 start index.js --name boletas-mp --time` | Servicio: un ciclo cada `INTERVALO_MIN` minutos |
| `npm test` | Pruebas (las del portal simulado necesitan Chrome) |

## Cómo encuentra los campos

El portal no publica cómo está hecho por dentro. El robot busca cada campo por su etiqueta
visible ("Rut", "Folio Ref.", "Precio Venta") y toma el control que está justo debajo, como en
la pantalla. Las pruebas usan un portal simulado con la misma disposición
(`test/portal_simulado/portal.html`). Si el portal real cambia, el ensayo falla con un mensaje
como `No encontré "Cod. Ref." en el portal.` y el reconocimiento muestra cómo quedó.
