// Servicio WhatsApp Web <-> Odoo para OulaLab. Funciones:
//   1) AVISO: leads nuevos en "Suscripción sin Pago" -> WhatsApp al responsable.
//      A los leads NO se les escribe; su seguimiento es por correo (CRM).
//   2) TICKETS ENTRANTES: mensajes de un teléfono registrado en Contactos ->
//      Ticket de Helpdesk. Si hay un ticket de WhatsApp ABIERTO del cliente, se le
//      agrega; si el último está cerrado, se abre uno nuevo.
//   3) RESPUESTAS SALIENTES: cuando un agente responde al cliente en el ticket
//      (subtipo Discusiones), esa respuesta se le envía al cliente por WhatsApp.
//
// Uso:
//   node index.js                -> servicio (entrantes + respuestas + aviso periódico)
//   node index.js --once         -> solo aviso de leads una vez (cron)
//   node index.js --login-only   -> solo vincula WhatsApp (QR)
//
// SEGURIDAD: automatizar WhatsApp Web va contra los ToS de WhatsApp y puede causar
// el baneo del número. Mantén DRY_RUN=true al probar. Ver README.md.

import 'dotenv/config';
import fs from 'node:fs';
import path from 'node:path';
import { Odoo } from './src/odoo.js';
import { WhatsAppWeb } from './src/wa.js';
import { mensajeAvisoLeads, tituloTicket, cuerpoTicket, htmlToText } from './src/messages.js';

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
  sendReplies: String(process.env.SEND_TICKET_REPLIES || 'true').toLowerCase() !== 'false',
  replyPollSec: parseInt(process.env.REPLY_POLL_SEC || '20', 10),
  countryCode: process.env.DEFAULT_COUNTRY_CODE || '56',
  dryRun: String(process.env.DRY_RUN || 'true').toLowerCase() !== 'false',
  sessionDir: process.env.WA_SESSION_DIR || '.wwebjs_auth',
};

const STATE_FILE = path.resolve(process.cwd(), '.state.json');
const readState = () => { try { return JSON.parse(fs.readFileSync(STATE_FILE, 'utf8')); } catch { return {}; } };
const writeState = (s) => { try { fs.writeFileSync(STATE_FILE, JSON.stringify(s)); } catch { /* ignore */ } };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------- 1) Aviso de leads nuevos ----------
async function avisarLeads(odoo, wa) {
  const alertTagId = await odoo.ensureTag(cfg.alertTag);
  const leads = await odoo.leadsNuevosSinAvisar(cfg.stageName, alertTagId, 100);
  if (!leads.length) { console.log('ℹ️  Sin leads nuevos para avisar.'); return; }
  if (!cfg.ownerWa) { console.log('⚠️  Falta OWNER_WHATSAPP en .env.'); return; }
  const body = mensajeAvisoLeads(leads);
  if (cfg.dryRun) { console.log(`[DRY_RUN] Aviso a ${cfg.ownerWa}:\n${body}`); return; }
  const r = await wa.send(cfg.ownerWa, body);
  if (r.ok) { await odoo.marcarAvisado(leads.map((l) => l.id), alertTagId); console.log(`📨 Aviso enviado (${leads.length} lead/s).`); }
  else console.log('⚠️  No se pudo enviar el aviso (OWNER_WHATSAPP sin WhatsApp?).');
}

// ---------- 2) Mensaje entrante -> Ticket ----------
async function manejarEntrante(odoo, teamId, { fromNumber, body }) {
  const partner = await odoo.partnerByPhone(fromNumber);
  if (!partner && cfg.onlyKnown) {
    console.log(`↩️  Mensaje de ${fromNumber} (no registrado): omitido.`);
    return;
  }
  if (cfg.dryRun) {
    console.log(`[DRY_RUN] Ticket de ${partner ? partner.name : fromNumber}: "${body.slice(0, 60)}"`);
    return;
  }
  if (partner) {
    const abierto = await odoo.ticketAbiertoDeCliente(partner.id);
    if (abierto) {
      await odoo.postChatter('helpdesk.ticket', abierto, cuerpoTicket(body, fromNumber));
      console.log(`➕ Agregado al ticket abierto #${abierto} (${partner.name}).`);
      return;
    }
  }
  const tid = await odoo.createTicket({
    name: tituloTicket(partner ? partner.name : fromNumber),
    partnerId: partner ? partner.id : false,
    teamId,
    description: cuerpoTicket(body, fromNumber),
  });
  console.log(`🎫 Ticket #${Array.isArray(tid) ? tid[0] : tid} creado (${partner ? partner.name : fromNumber}).`);
}

// ---------- 3) Respuesta del agente en el ticket -> WhatsApp ----------
async function procesarRespuestas(odoo, wa, state, subtypeId) {
  const msgs = await odoo.ticketRepliesSince(state.lastMsgId || 0, subtypeId);
  for (const m of msgs) {
    state.lastMsgId = Math.max(state.lastMsgId || 0, m.id);
    const partner = await odoo.ticketPartner(m.res_id);
    if (!partner || !partner.phone) continue;
    // No reenviar un mensaje escrito por el propio cliente.
    if (m.author_id && m.author_id[0] === partner.id) continue;
    const texto = htmlToText(m.body);
    if (!texto) continue;
    if (cfg.dryRun) {
      console.log(`[DRY_RUN] Respuesta de ticket #${m.res_id} -> ${partner.name} (${partner.phone}): "${texto.slice(0, 60)}"`);
      continue;
    }
    const r = await wa.send(partner.phone, texto);
    if (r.ok) {
      await odoo.postChatter('helpdesk.ticket', m.res_id, '✅ Respuesta enviada al cliente por WhatsApp.');
      console.log(`📤 Respuesta del ticket #${m.res_id} enviada a ${partner.name}.`);
    } else {
      console.log(`⚠️  ${partner.name}: ${partner.phone} sin WhatsApp; respuesta no enviada.`);
    }
    await sleep(2000);
  }
  writeState(state);
}

async function main() {
  const wa = new WhatsAppWeb({ sessionDir: cfg.sessionDir, defaultCountryCode: cfg.countryCode });
  await wa.init();
  if (LOGIN_ONLY) { console.log('Sesión lista. Ctrl+C para salir.'); return; }

  const odoo = new Odoo(cfg);
  await odoo.authenticate();
  console.log(`🔗 Conectado a Odoo (uid ${odoo.uid}).` + (cfg.dryRun ? '  [DRY_RUN]' : ''));

  if (ONCE) { await avisarLeads(odoo, wa); return; }

  const teamId = await odoo.teamIdByName(cfg.helpdeskTeam);
  if (!teamId) console.log(`⚠️  Equipo Helpdesk "${cfg.helpdeskTeam}" no encontrado; tickets sin equipo.`);

  // Entrantes -> tickets
  wa.onMessage((m) => manejarEntrante(odoo, teamId, m));
  console.log('👂 Escuchando mensajes entrantes (tickets)...');

  // Respuestas de tickets -> WhatsApp
  if (cfg.sendReplies) {
    const subtypeId = await odoo.commentSubtypeId();
    const state = readState();
    if (state.lastMsgId == null) {
      // Primera vez: no reenviar históricos; partir desde el último mensaje existente.
      const ultimos = await odoo.ticketRepliesSince(0, subtypeId);
      state.lastMsgId = ultimos.length ? ultimos[ultimos.length - 1].id : 0;
      writeState(state);
    }
    setInterval(() => procesarRespuestas(odoo, wa, state, subtypeId).catch((e) => console.log('Respuestas:', e.message)),
      cfg.replyPollSec * 1000);
    console.log(`📨 Reenviando respuestas de tickets al cliente cada ${cfg.replyPollSec}s.`);
  }

  // Aviso periódico de leads
  await avisarLeads(odoo, wa);
  setInterval(() => avisarLeads(odoo, wa).catch((e) => console.log('Aviso:', e.message)),
    cfg.alertIntervalMin * 60 * 1000);

  await new Promise(() => {}); // mantener vivo
}

main().catch((e) => { console.error('Fallo:', e.message); process.exit(1); });
