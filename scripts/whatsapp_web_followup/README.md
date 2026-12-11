# OulaLab — Seguimiento por WhatsApp Web

Servicio Node que lee los leads de OulaLab en la etapa **"Suscripción sin Pago"**
desde Odoo y les envía un mensaje de seguimiento por **WhatsApp Web**, registrando
el envío de vuelta en el chatter del lead y marcándolo con un tag para no repetir.

A diferencia del módulo WhatsApp de Odoo (API de WhatsApp **Business**, que migra el
número y lo saca del teléfono), esto usa una sesión de **WhatsApp Web** normal: el
número sigue funcionando en el celular, igual que cualquier dispositivo vinculado.

## ⚠️ Advertencia (léela)

Automatizar WhatsApp Web **va contra los Términos de Servicio de WhatsApp** y puede
provocar el **baneo del número**. Esto no es un canal oficial. Para reducir el riesgo:

- Mantén `DRY_RUN=true` hasta validar los mensajes.
- Empieza con `MAX_PER_RUN` bajo (5–15) y volúmenes pequeños.
- Deja las demoras aleatorias entre mensajes (`MIN_DELAY_SEC`/`MAX_DELAY_SEC`).
- Solo se contacta a quienes **iniciaron un checkout** (no es envío en frío).
- Usa un número que no sea crítico, o acepta el riesgo de forma informada.

No nos hacemos responsables de un bloqueo de la cuenta. Úsalo con criterio.

## Requisitos

- Una máquina **siempre encendida** (un PC, un mini-servidor o una VPS) con **Node ≥ 18**.
  No corre en Odoo.sh (necesita navegador y sesión persistente).
- El **teléfono de la empresa** con WhatsApp, para escanear el QR la primera vez.
- Una **API Key de Odoo** del usuario de seguimiento (Ajustes › Usuarios › tu usuario ›
  pestaña *Cuenta* › *Clave API*). No uses la contraseña real.

## Instalación

```bash
cd scripts/whatsapp_web_followup
npm install
cp .env.example .env
# edita .env con tu ODOO_URL, ODOO_DB, ODOO_LOGIN, ODOO_API_KEY y OWNER_WHATSAPP
```

## Primer uso (vincular WhatsApp)

```bash
npm run login
```

Aparece un QR en la terminal. En el teléfono: **WhatsApp › Dispositivos vinculados ›
Vincular dispositivo** y escanéalo. La sesión queda guardada en `.wwebjs_auth/`, así que
no hay que repetirlo cada vez.

## Enviar los seguimientos

```bash
# Primero en seco (no envía, solo muestra qué haría):
npm start

# Cuando estés conforme, pon DRY_RUN=false en .env y:
npm start
```

Qué hace cada corrida:

1. Autentica en Odoo y busca leads en la etapa `STAGE_NAME` con teléfono y **sin** el tag
   `WA_SENT_TAG` (hasta `MAX_PER_RUN`).
2. A cada uno le manda un mensaje personalizado (3 variantes rotadas por nombre).
3. Tras enviar: agrega el tag "enviado" y deja una **nota en el chatter** del lead.
4. Espera un tiempo aleatorio entre mensajes.

## Recordatorio al responsable (digest)

```bash
npm run digest
```

Manda al número `OWNER_WHATSAPP` el listado de pendientes (para que la persona que hace
los seguimientos reciba el recordatorio por WhatsApp de la empresa).

## Automatizarlo (opcional)

En Linux/Mac con `cron`, por ejemplo cada día a las 10:00:

```
0 10 * * *  cd /ruta/scripts/whatsapp_web_followup && /usr/bin/node index.js >> wa.log 2>&1
0 9  * * *  cd /ruta/scripts/whatsapp_web_followup && /usr/bin/node index.js --mode=digest >> wa.log 2>&1
```

Mantén la máquina encendida y la sesión vinculada.

## Notas

- El dedupe es por tag en Odoo: para reenviarle a alguien, quítale el tag
  "WhatsApp seguimiento enviado" en el lead.
- Si WhatsApp pide re-vincular, vuelve a correr `npm run login`.
- Los números se normalizan a código país `DEFAULT_COUNTRY_CODE` (56 = Chile); revisa que
  los teléfonos de los contactos estén bien cargados.
