# OulaLab — Puente WhatsApp Web ↔ Odoo

Servicio Node que conecta una sesión de **WhatsApp Web** de la empresa con Odoo, con
dos funciones:

1. **Aviso de leads al responsable.** Cuando aparecen leads nuevos en la etapa CRM
   **"Suscripción sin Pago"**, manda un WhatsApp al responsable (Andrés) avisándole.
   A los leads **no** se les escribe por WhatsApp: su seguimiento es por **correo**
   desde el CRM.
2. **Tickets desde mensajes entrantes.** Los mensajes que lleguen al WhatsApp de la
   empresa, desde un teléfono **registrado en Contactos**, generan (o actualizan) un
   **Ticket en Soporte al Cliente (Helpdesk)**, para registrar y atender las
   solicitudes especiales de los clientes.

Usa WhatsApp Web (no la API de WhatsApp **Business** del módulo de Odoo, que migra el
número y lo saca del teléfono): el número sigue funcionando en el celular como
cualquier dispositivo vinculado.

## ⚠️ Advertencia (léela)

Automatizar WhatsApp Web **va contra los Términos de Servicio de WhatsApp** y puede
provocar el **baneo del número**. No es un canal oficial. Mitiga:

- Mantén `DRY_RUN=true` hasta validar el comportamiento.
- El envío saliente es mínimo (solo avisos al responsable), no hay envío masivo.
- Úsalo con un número que puedas arriesgar, o acepta el riesgo de forma informada.

## Requisitos

- Una máquina **siempre encendida** (PC, mini-servidor o VPS) con **Node ≥ 18**. No
  corre en Odoo.sh (necesita navegador y sesión persistente).
- El **teléfono de la empresa** con WhatsApp, para escanear el QR la primera vez.
- Una **API Key de Odoo** (Ajustes › Usuarios › tu usuario › *Cuenta* › *Clave API*).

## Instalación

```bash
cd scripts/whatsapp_web_followup
npm install
cp .env.example .env
# edita .env: ODOO_*, OWNER_WHATSAPP (número de Andrés), HELPDESK_TEAM
```

## Vincular WhatsApp (una vez)

```bash
npm run login
```

Escanea el QR en el teléfono: **WhatsApp › Dispositivos vinculados › Vincular
dispositivo**. La sesión queda en `.wwebjs_auth/` y no hay que repetirlo.

## Correr el servicio

```bash
# En seco (no avisa ni crea tickets, solo muestra qué haría):
npm start

# Cuando estés conforme, pon DRY_RUN=false en .env y:
npm start
```

Mientras corre:

- **Escucha** los mensajes entrantes y, si el teléfono coincide con un contacto, crea
  un ticket de Helpdesk (o lo agrega a un ticket de WhatsApp abierto de las últimas
  `TICKET_DEDUPE_HOURS` horas).
- Cada `ALERT_INTERVAL_MIN` minutos revisa leads nuevos en "Suscripción sin Pago" y le
  avisa al responsable por WhatsApp (una sola vez por lead, dedupe por tag).

### Solo el aviso de leads (para cron)

```bash
npm run alert   # = node index.js --once
```

Ejemplo cron (cada hora en horario hábil):

```
0 9-19 * * 1-6  cd /ruta/scripts/whatsapp_web_followup && /usr/bin/node index.js --once >> wa.log 2>&1
```

Para la escucha de entrantes (tickets) el proceso debe quedar **corriendo** (`npm start`),
no por cron. Un gestor como `pm2` o un `systemd` service ayuda a mantenerlo vivo.

## Matcheo de teléfonos

- Los contactos deben tener el teléfono en `phone` o `mobile`. El matcheo compara los
  **últimos 8 dígitos**, así que tolera formato y código país.
- `TICKET_ONLY_KNOWN_CONTACTS=true`: si el remitente no está en Contactos, se omite (no
  crea ticket). Ponlo en `false` para crear ticket sin contacto asociado.

## Notas

- El dedupe del aviso de leads es por tag CRM (`ALERT_TAG`); quítalo de un lead para
  volver a avisarlo.
- Si WhatsApp pide re-vincular, corre `npm run login`.
- Ignora grupos, estados y los mensajes propios.
