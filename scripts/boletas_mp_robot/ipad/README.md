# Asistente de boletas (iPad o PC)

Un userscript (`oulalab-boletas.user.js`) que agrega un panel de OulaLab al portal de boletas de
Mercado Pago (gestion-boletas-mercadopago.qpos.cl). Funciona en Safari del iPad, con la app
Userscripts, y en Chrome o Edge de un PC, con Tampermonkey. El panel muestra las boletas
aprobadas en Odoo y llena el formulario "Boleta Afecta (39)" con sus datos. **Tú presionas
Previsualizar y Emitir**: el asistente nunca emite. Después toma la boleta emitida (el PDF que
el portal muestra en la ventana "Visualización del DTE") y la manda a Odoo, que lee el folio,
publica la boleta con ese número y le adjunta el PDF.

Funciona con tu sesión de Mercado Pago de siempre, en tu iPad. El robot de una VM no sirvió
porque Mercado Pago no acepta iniciar sesión desde servidores en la nube.

## Cómo se usa

1. En Odoo, **Contabilidad › Clientes › Boletas por emitir (portal MP)**: selecciona las
   "Lista para emitir" y presiona **Aprobar para emitir**.
2. En el iPad, abre el portal de boletas en **Safari**. Abajo a la derecha aparece el panel
   **OulaLab · Boletas** con las aprobadas.
3. Toca **Llenar**. Odoo la marca "Emitiendo" y el panel abre el formulario y lo completa:
   - medio de pago y datos del emisor;
   - receptor;
   - líneas, con descripción y % de descuento;
   - referencia del contrato.

   Al final compara el total del portal con el de Odoo. Si algo no calza, se detiene y lo dice.
4. Revisa y presiona **Previsualizar Documento** y **Emitir** en el portal.
5. El portal muestra la boleta emitida en una ventana. El panel dice "Leyendo la boleta…" y
   luego, por ejemplo, "✅ BEL 017046 quedó publicada en Odoo, con la boleta en PDF adjunta".
   Odoo solo la registra si el folio, la fecha (hoy o anoche), el RUT del emisor y del receptor
   y el total del PDF calzan con la boleta aprobada.
6. Cierra la ventana del portal. **Siguiente boleta** abre un formulario nuevo.

Al previsualizar, Odoo prueba que puede leer la vista previa de la ventana (no registra nada)
y el panel dice "✓ Odoo pudo leer la vista previa". Si no puede, lo avisa antes de emitir.

Si algo no calza o el panel no puede leer la ventana, no se registra nada: el panel dice el
motivo y abre **Registrar el folio a mano** con el folio escrito (el leído o el siguiente al
último publicado). Compáralo con el N° de la boleta en la ventana y toca **Registrar**: el PDF
se adjunta igual si dice ese folio. En esos casos el panel manda solo, una vez por boleta, el
diagnóstico de la ventana a Odoo (cómo está armada, qué tomó y qué leyó Odoo; sin datos de
clientes). **Enviar diagnóstico de la ventana** lo manda a mano.

Si abres en la ventana del portal una boleta que ya está publicada en Odoo sin su PDF (por
ejemplo, desde Reportes), el panel se la adjunta y dice "📎 Odoo adjuntó la boleta en PDF a …".

Otros botones del panel:

- **No la voy a emitir / Devolver a la cola**: la boleta vuelve a la lista de aprobadas en Odoo.
- **Registrar el folio a mano**: si el panel no ve la boleta emitida. El folio lo encuentras en
  la ventana del portal o en Reportes.
- **Diagnóstico**: manda a Odoo (Robot de boletas MP) la estructura del formulario vacío, con
  sus etiquetas y campos y sin datos de clientes. Sirve para ajustar el asistente si un campo
  no se encuentra.
- **⇅** mueve el panel arriba o abajo; **–** lo minimiza; **⚙︎** es la conexión con Odoo.

Si la página se recarga con una boleta a medias, el panel retoma donde iba. Una boleta que
queda "Emitiendo" más de 30 minutos sin folio pasa a "Revisar en el portal" y Odoo avisa. Aún
se le puede registrar el folio desde el panel.

## Instalación en el iPad (una vez)

1. **App:** instala **Userscripts**, de Justin Wasack, desde el App Store. Es gratuita y de
   código abierto.
2. **Extensión:** en **Ajustes › Apps › Safari › Extensiones › Userscripts** (en versiones
   anteriores de iPadOS, **Ajustes › Safari › Extensiones**), actívala. Dale permiso para
   **todos los sitios web**, o al menos para el portal de boletas y para tu Odoo, porque el
   panel habla con Odoo desde la extensión.
3. **Script:** en Safari, abre esta dirección:

   ```
   https://raw.githubusercontent.com/OddosIncHQ/oulalab/main/scripts/boletas_mp_robot/ipad/oulalab-boletas.user.js
   ```

   Toca el ícono de extensiones de la barra de direcciones (la pieza de rompecabezas o **Aa**)
   y luego **Userscripts › Install**.
4. **API Key:** en Odoo, en tu avatar › **Mis preferencias** › **Seguridad de la cuenta** ›
   **Nueva clave API**:
   - nombre: "iPad boletas";
   - la duración más larga que permita Odoo.

   Copia la clave: Odoo la muestra una sola vez. El usuario debe tener acceso a Contabilidad.
5. **Conexión:** abre el portal de boletas en Safari. En el panel, en **⚙︎**:
   - **Dirección de Odoo**: la de tu Odoo, por ejemplo `https://tu-empresa.odoo.com`;
   - **API Key**: pega la clave.

   Toca **Guardar y probar**. Debe decir "Conectado a Odoo como …".
6. **Modo:** en Odoo, en **Contabilidad › Clientes › Robot de boletas MP**, el modo debe ser
   **Asistido**. La actualización del módulo (1.7.0) lo deja así si estaba en Ensayo.

La API Key queda guardada solo en la extensión de este iPad. Para quitarla: **⚙︎ › Borrar la
API Key de este navegador**. También puedes revocarla en Odoo.

## Instalación en un PC (Chrome o Edge, una vez)

1. **Extensión:** instala **Tampermonkey** desde la tienda de extensiones del navegador (Chrome
   Web Store o Complementos de Edge).
2. **Permiso:** clic derecho en el ícono de Tampermonkey › **Administrar extensión** (o
   **Detalles**) y activa **Permitir scripts de usuario**. En versiones de Chrome o Edge
   anteriores a la 138, activa en cambio el **Modo de desarrollador** en `chrome://extensions`.
3. **Script:** abre la dirección del script (la misma del paso 3 del iPad). Tampermonkey muestra
   su página de instalación: **Instalar**.
4. **API Key y conexión:** igual que en el iPad (pasos 4 a 6), con una API Key nueva para el PC.
   El script ya declara los sitios `odoo.com`. Si Tampermonkey pregunta si puede conectarse a
   otro sitio (por ejemplo, el dominio propio de tu Odoo), elige **Permitir siempre el dominio**.

La API Key queda guardada en Tampermonkey, en ese navegador. Cada equipo (iPad o PC) tiene la
suya: puedes crear una API Key por equipo y revocarlas por separado en Odoo.

## Instalación en un PC (Chrome o Edge, una vez)

1. **Extensión:** instala **Tampermonkey** desde la tienda de extensiones del navegador (Chrome
   Web Store o Complementos de Edge).
2. **Permiso:** haz clic derecho en el ícono de Tampermonkey › **Administrar extensión** (o
   **Detalles**) y activa **Permitir scripts de usuario**. En versiones de Chrome o Edge anteriores
   a la 138, activa en cambio el **Modo de desarrollador** en `chrome://extensions`.
3. **Script:** abre la dirección del script (la misma del paso 3 del iPad). Tampermonkey muestra
   su página de instalación: **Instalar**.
4. **API Key y conexión:** igual que en el iPad (pasos 4 a 6). El script ya declara los sitios
   `odoo.com`. Si Tampermonkey pregunta si puede conectarse a otro sitio (por ejemplo, el dominio
   propio de tu Odoo), elige **Permitir siempre el dominio**.

La API Key queda guardada en Tampermonkey, en ese navegador. Cada navegador (iPad o PC) tiene la
suya: puedes crear una API Key por equipo y revocarlas por separado en Odoo.

## Problemas comunes

| El panel dice | Qué hacer |
| --- | --- |
| Odoo no aceptó la API Key | Venció o quedó mal copiada. Crea otra en Odoo y guárdala en ⚙︎. Odoo limita su duración, así que hay que renovarla cada cierto tiempo. |
| Sin conexión con Odoo | Revisa internet y que la extensión (Userscripts o Tampermonkey) tenga permiso para el sitio de Odoo. |
| El robot de boletas está en modo "…" | Cambia el modo a **Asistido** en Odoo. |
| No encontré "…" en el portal / … quedó como … | El portal cambió o tiene algo distinto. Toca **Enviar diagnóstico a Odoo** y avisa. No emitas ese formulario. |
| El total del portal no calza con Odoo | No emitas. Revisa la boleta en Odoo (precio, descuento, cliente) o **Devolver a la cola**. |

## Actualizaciones

El script declara `@updateURL` (`oulalab-boletas.meta.js`). Si sube `@version`, Userscripts
puede actualizarlo; si no lo hace solo, vuelve a abrir la dirección del paso 3 e instálalo de
nuevo.

## Pruebas

`npm test` (en `scripts/boletas_mp_robot`) incluye `test/asistente.test.js`. Carga el script en
Chrome sin ventana sobre el portal simulado, con la API de Userscripts simulada y un Odoo falso.
Prueba:

- la conexión;
- el llenado de un plan y de un Book The Look con descuento;
- que el total que no calza no se deja emitir;
- la boleta emitida en la ventana del portal (PDF en data: o blob:), sin confundirla con la
  vista previa, y el PDF de una boleta ya publicada;
- el folio a mano con el PDF cuando la boleta no calza, y el diagnóstico de la ventana;
- el folio que el portal muestra como texto, la API Key rechazada y el diagnóstico del
  formulario, siempre sin datos de clientes;
- una extensión que responde solo por `onload`, como Tampermonkey en algunas versiones.
