# OulaLab — Puente WhatsApp Web → Odoo (solo lectura)

Servicio Node que lee el WhatsApp de la empresa y lo lleva a Odoo:

1. **Tickets desde WhatsApp.** Cada mensaje de un teléfono registrado en Contactos
   crea un ticket de Soporte, o se agrega al ticket de WhatsApp **abierto** de esa
   persona. Si su último ticket está cerrado, el mensaje abre uno nuevo.
2. **Aviso de leads.** Cada lead nuevo en la etapa CRM "Suscripción sin Pago" se avisa
   al responsable y a los seguidores con una nota en el lead que los menciona (les llega
   por correo o a su bandeja de Odoo, según su preferencia); los seguidores quedan
   siguiendo el lead.
3. **Teléfonos desde la agenda de WhatsApp.** Si quien escribe no tiene su número en
   Odoo, pero en el WhatsApp de la empresa está guardada con el mismo nombre que tiene en
   Contactos, se usa esa clienta y se le agrega el número. Para toda la agenda de una vez:
   `--sync-phones` (ver abajo).
4. **Leads desde WhatsApp.** Un número que no está en Contactos (ni se identifica por la
   agenda) se convierte en una oportunidad del CRM, con una nota que avisa al
   responsable. Ver "Números que no están en Contactos → leads".

**No envía nada por WhatsApp.** No tiene código para enviar mensajes ni para marcarlos
como leídos.

## Cómo se atiende

1. La clienta escribe al WhatsApp de la empresa.
2. Si su teléfono está en Contactos (o el nombre con que está guardada en el WhatsApp de
   la empresa calza exacto con una clienta), se crea el ticket. Soporte la deja como
   seguidora y Odoo le manda el acuse de recibo por correo (plantilla de la etapa inicial).
3. El equipo le responde desde el ticket con **Enviar mensaje**: Odoo se lo manda por
   correo. Las **notas internas** no le llegan.
4. Si ella responde ese correo, su respuesta vuelve al ticket, siempre que Odoo esté
   leyendo el correo del alias del equipo (ver "Requisitos en Odoo").

Los mensajes de números que no están en Contactos van al CRM como leads (abajo); con
`UNKNOWN_TO_LEAD=false` y `TICKET_ONLY_KNOWN_CONTACTS=true` se ignoran y se atienden desde
el teléfono. Si el contacto no tiene correo, o se identificó por su nombre guardado, el
ticket queda con una nota interna que lo dice.

## ⚠️ Riesgo

Aunque solo lea, vincular la cuenta a un cliente no oficial como éste va contra los
Términos de WhatsApp y puede terminar en un bloqueo temporal o permanente del número.
El riesgo es menor que si enviara mensajes, porque WhatsApp detecta sobre todo envíos
automáticos y reportes de usuarios, pero no es cero. Mantén `DRY_RUN=true` hasta validar.

## Requisitos en Odoo

- **Equipo de Soporte:** define `HELPDESK_TEAM_ID`. Hay varios equipos con el mismo
  nombre, cada uno con su correo (alias).
- **Correo entrante del buzón que recibe el alias del equipo** (Ajustes › Servidores de
  correo entrante). Si la dirección del equipo es un alias de Google que llega al
  buzón de otra cuenta, lo que se activa es el servidor de ese buzón, no uno para el alias. Sin eso,
  las respuestas de las clientas por correo no vuelven al ticket.
- **Plantilla de la etapa inicial** ("Helpdesk: Ticket Received"): es el acuse que recibe
  la clienta por correo.
- **Contactos con teléfono y correo.** El teléfono se compara por `phone_sanitized`
  (formato internacional), así que da lo mismo si está guardado con espacios.
- **Quién atiende y quién sigue:** `RESPONSIBLE_LOGIN` (por defecto, el usuario de
  `ODOO_LOGIN`) atiende tickets y leads; `FOLLOWER_LOGINS` siguen la mensajería. Para que
  los tickets se asignen solo al responsable, deja solo a esa persona como miembro de los
  equipos de Soporte; los seguidores conviene que sigan esos equipos (subtipo "Ticket
  creado") para quedar siguiendo cada ticket nuevo.

## Servidor

Necesita una máquina Linux **siempre encendida** con Node ≥ 18 (no corre en Odoo.sh ni
en un iPad). Por ejemplo, una VM e2-small de Google Cloud con Debian, administrada desde
el navegador (botón SSH de la consola):

```bash
sudo apt-get update && sudo apt-get install -y git curl
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt-get install -y nodejs
# Chrome trae las librerías que necesita el navegador de whatsapp-web.js:
curl -fsSLO https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
sudo apt-get install -y ./google-chrome-stable_current_amd64.deb

git clone https://github.com/OddosIncHQ/oulalab.git
cd oulalab/scripts/whatsapp_web_followup
npm install
cp .env.example .env
nano .env   # ODOO_*, HELPDESK_TEAM_ID, RESPONSIBLE_LOGIN, FOLLOWER_LOGINS
```

## Vincular WhatsApp (una vez)

```bash
npm run login
```

Escanea el QR con el **teléfono principal** de la empresa: **WhatsApp › Configuración ›
Dispositivos vinculados › Vincular un dispositivo**. La sesión queda en `.wwebjs_auth/`.

- La app Business admite hasta 4 dispositivos vinculados además del teléfono.
- Si el teléfono principal pasa más de 14 días sin usarse, WhatsApp desconecta todos
  los vinculados y hay que volver a correr `npm run login`.

## Correr

```bash
npm start          # con DRY_RUN=true: solo muestra lo que haría
```

Cuando estés conforme, pon `DRY_RUN=false` y déjalo corriendo con pm2:

```bash
sudo npm install -g pm2
pm2 start index.js --name wa-odoo
pm2 save && pm2 startup   # sigue el comando que imprime, para que arranque solo
pm2 logs wa-odoo          # ver qué está haciendo
```

Solo el aviso de leads (para cron, sin abrir WhatsApp): `npm run alert`.

## Qué mensajes no abren ticket

- **Cortesía:** saludos, gracias, "ok", "dale", risas o solo emojis ("Hola", "Muchas
  gracias 😊", "jajaja", "👍"). Si la persona tiene un ticket abierto, el texto se agrega
  igual a ese ticket (p. ej. el "gracias" final); si no, no se crea uno nuevo. Si un
  agradecimiento trae una pregunta o un problema ("gracias, pero no me llegó") sí abre
  ticket. Solo se evalúa texto: fotos, audios, documentos y ubicaciones siempre pasan.
  Esto vale para clientas registradas: con un número nuevo, un saludo sí crea lead (ver
  la sección siguiente).
- **Stickers:** nunca abren ticket ni se agregan.
- **Equipo:** mensajes de personas con usuario interno en Odoo.
- **Contactos excluidos:** los que tienen la etiqueta de contacto `Sin tickets WhatsApp`
  (proveedores, conocidos, etc.). Se crea en Contactos › Configuración › Etiquetas y se
  agrega al contacto; el puente la lee al arrancar (`pm2 restart wa-odoo`).

Cada mensaje filtrado queda en el log (`pm2 logs wa-odoo`) con 💬, 🚫 o 🏷️, para revisar
qué se está dejando fuera. Se desactivan con `FILTER_COURTESY=false`,
`SKIP_INTERNAL_USERS=false` o cambiando `NO_TICKET_TAG`.

## Números que no están en Contactos → leads

- **Lead nuevo:** una oportunidad "WhatsApp: <nombre>" con el teléfono, el nombre y el
  mensaje, en la etapa `LEAD_STAGE` (Interesadas Y Requieren Asist.), con la etiqueta
  `LEAD_TAG` (WhatsApp), a cargo de `RESPONSIBLE_LOGIN` y con `FOLLOWER_LOGINS` como
  seguidores; equipo de ventas opcional (`LEAD_TEAM`). Una nota interna les avisa a todos
  (a su bandeja de Odoo o por correo, según su preferencia). El nombre es el guardado en
  la agenda del teléfono de la empresa o, si no está guardado, el de su perfil de
  WhatsApp.
- **Lead abierto:** si ya hay un lead activo con ese teléfono (no ganado, en una etapa
  no plegada y que no sea `LEAD_CLOSED_STAGES`: Cancelado, Perdido), cada mensaje nuevo
  se agrega a ese lead como nota, también con aviso.
- **Saludo:** un "Hola" o un "Buenas tardes" suelto **sí** crea lead, porque así suele
  empezar una consulta y la persona puede quedar esperando respuesta. Con
  `GREETING_TO_LEAD=false` cuenta como cortesía.
- **Cortesía:** un "gracias", un "ok" o una despedida sueltos no crean lead (sí se
  agregan a un lead abierto); los stickers nunca.
- Si el nombre guardado se parece a una clienta de Contactos, la nota la sugiere para
  que el equipo le agregue el teléfono a su ficha.
- Al prospecto no le llega nada: no tiene correo y el puente no envía por WhatsApp. Se
  le responde desde el teléfono de la empresa.
- Se desactiva con `UNKNOWN_TO_LEAD=false`. En `DRY_RUN` solo se anota en el log.

## Teléfonos desde la agenda de WhatsApp

Muchos teléfonos de clientas están guardados en el WhatsApp de la empresa y no en Odoo.

- **Al llegar un mensaje** de un número que no está en Odoo, el puente mira con qué
  nombre está guardado ese número en la agenda. Si calza **exacto** con una sola persona
  de Contactos (mismas palabras, sin importar tildes, mayúsculas ni orden), crea el ticket
  a su nombre y, si ella no tenía teléfono, le agrega este. Si calza solo en parte
  ("Camila Torres" con "Camila Andrea Torres Pérez") o con varias personas, no la asigna:
  lo deja en el log o en una nota del ticket como posible clienta.
- **Toda la agenda de una vez** (detén el servicio antes: usan la misma sesión):

  ```bash
  pm2 stop wa-odoo
  DRY_RUN=true  npm run sync-phones     # solo el reporte, no escribe
  # revisa reportes/telefonos-AAAAMMDDHHMM.csv
  DRY_RUN=false npm run sync-phones     # agrega los teléfonos de coincidencia exacta
  pm2 start wa-odoo
  ```

  Con `npm run sync-phones -- --include-probable` también se aplican las coincidencias
  parciales únicas (revísalas antes en el reporte). La columna `accion` del reporte dice qué pasa con cada
  contacto: `completar` (se agrega), `distinto` (la clienta ya tiene otro teléfono: no se
  toca), `ya_registrado`, `ambiguo` (más de una persona con ese nombre), `conflicto` (dos
  números para la misma persona), `sin_cliente` y `sin_telefono`.

Reglas: solo se usa el nombre **guardado en la agenda** (lo escribió el equipo), nunca el
nombre de perfil que cada persona se pone en WhatsApp; se exigen al menos dos palabras;
nunca se reemplaza un teléfono que ya existe. La agenda se lee de lo que el navegador ya
tiene cargado, sin consultar a WhatsApp por cada contacto. Para desactivar la
identificación por nombre: `MATCH_BY_CONTACT_NAME=false`. El reporte tiene datos
personales: queda solo en el servidor (`reportes/` no se sube al repositorio).

## Detalles

- **Notificaciones del teléfono:** con una sesión web activa, WhatsApp deja de mandar
  notificaciones push al teléfono. El puente marca su sesión como "no disponible" al
  conectar y cada 10 minutos, para que el teléfono siga avisando.
- **Remitentes "@lid":** muchos mensajes llegan con un identificador de privacidad en
  vez del número. El puente le pide a WhatsApp el número real antes de buscar el
  contacto; si no lo obtiene, omite el mensaje y lo deja en el log.
- **Adjuntos:** no se copian a Odoo; el ticket indica que hay uno para revisarlo en el
  teléfono.
- **Orden:** los mensajes se procesan de a uno y en el orden en que llegan. Así, varios
  mensajes seguidos de la misma persona van al mismo ticket o lead en vez de abrir uno
  por mensaje.
- **Odoo no disponible:** si Odoo no responde (por ejemplo, los minutos de 503 mientras
  Odoo.sh reconstruye después de un merge a `main`), el mensaje se reintenta durante unos
  6 minutos (`⏳ … reintento n/8` en el log) y los siguientes esperan su turno. Si sigue
  sin responder, queda `⚠️ Error procesando el mensaje de +…` en el log: ese mensaje hay
  que revisarlo en el teléfono.
- Ignora grupos, estados, canales, avisos del sistema y los mensajes propios.
- Pruebas de la lógica (sin WhatsApp ni Odoo): `npm test`.

## Recomendado: mensaje de bienvenida en WhatsApp Business

Para que las clientas sepan que la respuesta llega por correo, configura en el teléfono
**Configuración › Herramientas para la empresa › Mensaje de bienvenida**. Lo envía la app
oficial (no el puente) al primer mensaje de cada persona y cuando vuelve a escribir tras
14 días sin conversación.
