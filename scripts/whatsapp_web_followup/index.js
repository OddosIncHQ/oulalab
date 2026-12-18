// Puente WhatsApp Web -> Odoo para OulaLab, en modo SOLO LECTURA:
//   1) TICKETS: los mensajes que llegan al WhatsApp de la empresa desde un teléfono
//      registrado en Contactos se convierten en tickets de Soporte (o se agregan al
//      ticket de WhatsApp abierto de esa persona).
//   2) AVISO DE LEADS: cada lead nuevo en "Suscripción sin Pago" se avisa al
//      responsable con una nota en el lead (le llega por correo o a su bandeja de Odoo).
//
// No envía NADA por WhatsApp. Las respuestas a clientes se escriben en el ticket con
// "Enviar mensaje" y Odoo se las manda por correo.
//
// Uso:
//   node index.js                -> servicio (tickets + aviso periódico de leads)
//   node index.js --once         -> solo aviso de leads, una vez (cron; no abre WhatsApp)
//   node index.js --login-only   -> solo vincula WhatsApp (QR)
//
// RIESGO: aunque solo lea, vincular la cuenta a un cliente no oficial va contra los
// Términos de WhatsApp y puede costar el bloqueo del número. Ver README.md.

import 'dotenv/config';
import { Odoo } from './src/odoo.js';
import { manejarEntrante, avisarLeads } from './src/bridge.js';

const args = process.argv.slice(2);
const LOGIN_ONLY = args.includes('--login-only');
const ONCE = args.includes('--once');

const bool = (v, def) => (v == null || v === '' ? def : String(v).toLowerCase() !== 'false');
const int = (v, def) => {
  const n = parseInt(v, 10);
  return Number.isFinite(n) ? n : def;
};

const cfg = {
  url: process.env.ODOO_URL,
  db: process.env.ODOO_DB,
  login: process.env.ODOO_LOGIN,
  apiKey: process.env.ODOO_API_KEY,
  helpdeskTeamId: int(process.env.HELPDESK_TEAM_ID, 0) || null,
  helpdeskTeam: process.env.HELPDESK_TEAM || 'Atención al cliente',
  onlyKnown: bool(process.env.TICKET_ONLY_KNOWN_CONTACTS, true),
  alertUserLogin: (process.env.ALERT_USER_LOGIN || '').trim(),
  stageName: process.env.STAGE_NAME || 'Suscripción sin Pago',
  alertTag: process.env.ALERT_TAG || 'Aviso lead enviado',
  alertIntervalMin: int(process.env.ALERT_INTERVAL_MIN, 30),
  alertSinceDays: int(process.env.ALERT_SINCE_DAYS, 3),
  dryRun: bool(process.env.DRY_RUN, true),
  sessionDir: process.env.WA_SESSION_DIR || '.wwebjs_auth',
};

async function conectarOdoo() {
  const odoo = new Odoo(cfg);
  await odoo.authenticate();
  console.log(`🔗 Conectado a Odoo (uid ${odoo.uid}).` + (cfg.dryRun ? '  [DRY_RUN]' : ''));
  return odoo;
}

async function responsableDeLeads(odoo) {
  if (!cfg.alertUserLogin) {
    console.log('ℹ️  Sin ALERT_USER_LOGIN: no se avisan leads.');
    return null;
  }
  const pid = await odoo.partnerDeUsuario(cfg.alertUserLogin);
  if (!pid) console.log(`⚠️  ALERT_USER_LOGIN=${cfg.alertUserLogin} no es un usuario de Odoo: no se avisan leads.`);
  return pid;
}

async function equipoDeSoporte(odoo) {
  if (cfg.helpdeskTeamId) {
    if (await odoo.teamExiste(cfg.helpdeskTeamId)) return cfg.helpdeskTeamId;
    console.log(`⚠️  HELPDESK_TEAM_ID=${cfg.helpdeskTeamId} no existe: tickets sin equipo.`);
    return null;
  }
  const id = await odoo.teamIdByName(cfg.helpdeskTeam);
  if (!id) console.log(`⚠️  Equipo "${cfg.helpdeskTeam}" no encontrado: tickets sin equipo.`);
  return id;
}

async function main() {
  if (ONCE) {
    const odoo = await conectarOdoo();
    await avisarLeads({ cfg, odoo, alertPartnerId: await responsableDeLeads(odoo) });
    return;
  }

  // WhatsApp se carga solo aquí, para que --once no necesite el navegador.
  const { WhatsAppWeb } = await import('./src/wa.js');
  const wa = new WhatsAppWeb({ sessionDir: cfg.sessionDir });
  await wa.init();
  if (LOGIN_ONLY) {
    console.log('Sesión lista. Ctrl+C para salir.');
    return;
  }

  const odoo = await conectarOdoo();
  const teamId = await equipoDeSoporte(odoo);
  wa.onMessage((m) => manejarEntrante({ cfg, odoo, teamId }, m));
  console.log('👂 Escuchando mensajes entrantes (solo lectura)...');

  const alertPartnerId = await responsableDeLeads(odoo);
  if (alertPartnerId) {
    const ciclo = () => avisarLeads({ cfg, odoo, alertPartnerId }).catch((e) => console.log('Aviso:', e.message));
    await ciclo();
    setInterval(ciclo, cfg.alertIntervalMin * 60 * 1000);
  }

  await new Promise(() => {}); // mantener vivo
}

main().catch((e) => {
  console.error('Fallo:', e.message);
  process.exit(1);
});
