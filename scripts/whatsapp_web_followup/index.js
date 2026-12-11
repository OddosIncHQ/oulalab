// Servicio WhatsApp Web <-> Odoo para OulaLab. Dos funciones:
//   1) AVISO: cuando aparecen leads nuevos en "Suscripción sin Pago", manda un
//      WhatsApp al responsable (OWNER_WHATSAPP). A los leads NO se les escribe;
//      su seguimiento es por correo desde el CRM.
//   2) TICKETS: los mensajes entrantes de un teléfono registrado en Contactos
//      generan (o actualizan) un Ticket en Helpdesk (Soporte al Cliente).
//
// Uso:
//   node index.js                -> servicio: escucha entrantes + avisa cada ALERT_INTERVAL_MIN
//   node index.js --once         -> solo corre el aviso de leads una vez y sale (para cron)
//   node index.js --login-only   -> solo vincula WhatsApp (QR) y sale
//
// SEGURIDAD: automatizar WhatsApp Web va contra los Términos de WhatsApp y puede
// causar el baneo del número. Mantén DRY_RUN=true al probar. Ver README.md.

import 'dotenv/config';
import { Odoo } from './src/odoo.js';
import { WhatsAppWeb } from './src/wa.js';
import { mensajeAvisoLeads, tituloTicket, cuerpoTicket } from './src/messages.js';

const args = process.argv.slice(2);
const LOGIN_ONLY = args.includes('--login-only');
const ONCE = args.includes('--once');

const cfg = {
  url: process.env.ODOO_URL,
  db: process.env.ODOO_DB,
  login: process.env.ODOO_LOGIN,
  apiKey: process.env.ODOO_API_KEY,
  stageName: process.env.STAGE_NAME || 'Suscripción sin Pago',
  alertTag: process.env.ALERT_TAG || 'WA aviso enviado',
  alertIntervalMin: parseInt(process.env.ALERT_INTERVAL_MIN || '30', 10),
  ownerWa: process.env.OWNER_WHATSAPP || '',
  helpdeskTeam: process.env.HELPDESK_TEAM || 'Atención al cliente',
  onlyKnown: String(process.env.TICKET_ONLY_KNOWN_CONTACTS || 'true').toLowerCase() !== 'false',
  dedupeHours: parseInt(process.env.TICKET_DEDUPE_HOURS || '24', 10),
  countryCode: process.env.DEFAULT_COUNTRY_CODE || '56',
  dryRun: String(process.env.DRY_RUN || 'true').toLowerCase() !== 'false',
  sessionDir: process.env.WA_SESSION_DIR || '.wwebjs_auth',
};

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------- Aviso de leads nuevos al responsable ----------
async function avisarLeads(odoo, wa) {
  const alertTagId = await odoo.ensureTag(cfg.alertTag);
  const leads = await odoo.leadsNuevosSinAvisar(cfg.stageName, alertTagId, 100);
  if (!leads.length) { console.log('ℹ️  Sin leads nuevos para avisar.'); return; }
  if (!cfg.ownerWa) { console.log('⚠️  Falta OWNER_WHATSAPP en .env.'); return; }
  const body = mensajeAvisoLeads(leads);
  if (cfg.dryRun) {
    console.log(`[DRY_RUN] Aviso que se enviaría a ${cfg.ownerWa}:\n${body}`);
    return;
  }
  const r = await wa.send(cfg.ownerWa, body);
  if (r.ok) {
    await odoo.marcarAvisado(leads.map((l) => l.id), alertTagId);
    console.log(`📨 Aviso enviado al responsable (${leads.length} lead/s).`);
  } else {
    console.log(`⚠️  No se pudo enviar el aviso (OWNER_WHATSAPP sin WhatsApp?).`);
  }
}

// ---------- Mensaje entrante -> Ticket Helpdesk ----------
async function manejarEntrante(odoo, teamId, { fromNumber, body }) {
  const partner = await odoo.partnerByPhone(fromNumber);
  if (!partner) {
    if (cfg.onlyKnown) {
      console.log(`↩️  Mensaje de ${fromNumber} (no registrado en Contactos): omitido.`);
      return;
    }
  }
  if (cfg.dryRun) {
    console.log(`[DRY_RUN] Ticket que se crearía — de ${partner ? partner.name : fromNumber}: "${body.slice(0, 60)}"`);
    return;
  }
  // Agrupar en un ticket reciente si existe.
  if (partner) {
    const existente = await odoo.ticketAbiertoReciente(partner.id, cfg.dedupeHours);
    if (existente) {
      await odoo.postChatter('helpdesk.ticket', existente, cuerpoTicket(body, fromNumber));
      console.log(`➕ Mensaje agregado al ticket #${existente} (${partner.name}).`);
      return;
    }
  }
  const ticketId = await odoo.createTicket({
    name: tituloTicket(partner ? partner.name : fromNumber),
    partnerId: partner ? partner.id : false,
    teamId,
    description: cuerpoTicket(body, fromNumber),
  });
  const tid = Array.isArray(ticketId) ? ticketId[0] : ticketId;
  console.log(`🎫 Ticket #${tid} creado (${partner ? partner.name : fromNumber}).`);
}

async function main() {
  const wa = new WhatsAppWeb({ sessionDir: cfg.sessionDir, defaultCountryCode: cfg.countryCode });
  await wa.init();
  if (LOGIN_ONLY) { console.log('Sesión lista. Ctrl+C para salir.'); return; }

  const odoo = new Odoo(cfg);
  await odoo.authenticate();
  console.log(`🔗 Conectado a Odoo (uid ${odoo.uid}).` + (cfg.dryRun ? '  [DRY_RUN]' : ''));

  if (ONCE) { await avisarLeads(odoo, wa); return; }

  // Modo servicio: tickets entrantes + aviso periódico de leads.
  const teamId = await odoo.teamIdByName(cfg.helpdeskTeam);
  if (!teamId) console.log(`⚠️  Equipo Helpdesk "${cfg.helpdeskTeam}" no encontrado; los tickets irán sin equipo.`);

  wa.onMessage((m) => manejarEntrante(odoo, teamId, m));
  console.log('👂 Escuchando mensajes entrantes (tickets de Helpdesk)...');

  await avisarLeads(odoo, wa); // al arrancar
  setInterval(() => avisarLeads(odoo, wa).catch((e) => console.log('Aviso falló:', e.message)),
    cfg.alertIntervalMin * 60 * 1000);

  // Mantener vivo el proceso.
  await new Promise(() => {});
}

main().catch((e) => {
  console.error('Fallo:', e.message);
  process.exit(1);
});
