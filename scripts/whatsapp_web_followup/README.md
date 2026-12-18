# OulaLab — Puente WhatsApp Web → Odoo (solo lectura)

Servicio Node que lee el WhatsApp de la empresa y lo lleva a Odoo:

1. **Tickets desde WhatsApp.** Cada mensaje de un teléfono registrado en Contactos
   crea un ticket de Soporte, o se agrega al ticket de WhatsApp **abierto** de esa
   persona. Si su último ticket está cerrado, el mensaje abre uno nuevo.
2. **Aviso de leads.** Cada lead nuevo en la etapa CRM "Suscripción sin Pago" se avisa
   al responsable con una nota en el lead que lo menciona (le llega por correo o a su
   bandeja de Odoo, según su preferencia).

**No envía nada por WhatsApp.** No tiene código para enviar mensajes ni para marcarlos
como leídos.

## Cómo se atiende

1. La clienta escribe al WhatsApp de la empresa.
2. Si su teléfono está en Contactos, se crea el ticket. Soporte la deja como seguidora y,
   si la etapa inicial tiene plantilla, Odoo le manda el acuse de recibo por correo.
3. El equipo le responde desde el ticket con **Enviar mensaje**: Odoo se lo manda por
   correo. Las **notas internas** no le llegan.
4. Si ella responde ese correo, su respuesta vuelve al ticket, siempre que Odoo esté
   leyendo el correo del alias del equipo (ver "Requisitos en Odoo").

Los mensajes de números que no están en Contactos se ignoran (con
`TICKET_ONLY_KNOWN_CONTACTS=true`): se atienden desde el teléfono. Si el contacto no tiene
correo, el ticket queda con una nota interna que lo advierte.

## ⚠️ Riesgo

Aunque solo lea, vincular la cuenta a un cliente no oficial como éste va contra los
Términos de WhatsApp y puede terminar en un bloqueo temporal o permanente del número.
El riesgo es menor que si enviara mensajes, porque WhatsApp detecta sobre todo envíos
automáticos y reportes de usuarios, pero no es cero. Mantén `DRY_RUN=true` hasta validar.

## Requisitos en Odoo

- **Equipo de Soporte:** define `HELPDESK_TEAM_ID`. Hay varios equipos con el mismo
  nombre, cada uno con su correo (alias).
- **Correo entrante del alias de ese equipo activo** (Ajustes › Servidores de correo
  entrante). Sin eso, las respuestas de las clientas por correo no vuelven al ticket.
- **Plantilla de la etapa inicial** ("Helpdesk: Ticket Received"): revisa el texto,
  porque es el acuse que recibe la clienta por correo.
- **Contactos con teléfono y correo.** El teléfono se compara por `phone_sanitized`
  (formato internacional), así que da lo mismo si está guardado con espacios.
- **Usuario de los avisos de leads:** `ALERT_USER_LOGIN`.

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
nano .env   # ODOO_*, HELPDESK_TEAM_ID, ALERT_USER_LOGIN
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

## Detalles

- **Notificaciones del teléfono:** con una sesión web activa, WhatsApp deja de mandar
  notificaciones push al teléfono. El puente marca su sesión como "no disponible" al
  conectar y cada 10 minutos, para que el teléfono siga avisando.
- **Remitentes "@lid":** muchos mensajes llegan con un identificador de privacidad en
  vez del número. El puente le pide a WhatsApp el número real antes de buscar el
  contacto; si no lo obtiene, omite el mensaje y lo deja en el log.
- **Adjuntos:** no se copian a Odoo; el ticket indica que hay uno para revisarlo en el
  teléfono.
- Ignora grupos, estados, canales, avisos del sistema y los mensajes propios.
- Pruebas de la lógica (sin WhatsApp ni Odoo): `npm test`.

## Recomendado: mensaje de bienvenida en WhatsApp Business

Para que las clientas sepan que la respuesta llega por correo, configura en el teléfono
**Configuración › Herramientas para la empresa › Mensaje de bienvenida**. Lo envía la app
oficial (no el puente) al primer mensaje de cada persona y cuando vuelve a escribir tras
14 días sin conversación.
