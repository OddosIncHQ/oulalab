// Puente WhatsApp Web -> Odoo para OulaLab, en modo SOLO LECTURA:
//   1) TICKETS: los mensajes que llegan al WhatsApp de la empresa desde un teléfono
//      registrado en Contactos se convierten en tickets de Soporte (o se agregan al
//      ticket de WhatsApp abierto de esa persona).
//   2) AVISO DE LEADS: cada lead nuevo en "Suscripción sin Pago" se avisa al
//      responsable con una nota en el lead (le llega por correo o a su bandeja de Odoo).
//   3) TELÉFONOS: si el número de quien escribe no está en Odoo pero en el WhatsApp de la
//      empresa está guardado con el nombre exacto de un cliente, se usa ese cliente y se
//      le agrega el número. Con --sync-phones se hace lo mismo para toda la agenda.
//   4) PROSPECTOS: un número que no está en Contactos (ni se identifica por la agenda) se
//      convierte en un lead del CRM, con aviso al responsable (UNKNOWN_TO_LEAD).
//
// No envía NADA por WhatsApp. Las respuestas a clientes se escriben en el ticket con
// "Enviar mensaje" y Odoo se las manda por correo.
//
// Uso:
//   node index.js                -> servicio (tickets + aviso periódico de leads)
//   node index.js --once         -> solo aviso de leads, una vez (cron; no abre WhatsApp)
//   node index.js --login-only   -> solo vincula WhatsApp (QR)
//   node index.js --sync-phones  -> agenda de WhatsApp -> teléfonos en Odoo, una vez
//                                   (+ --include-probable para aplicar también las
//                                   coincidencias parciales de nombre). Deja un reporte
//                                   CSV en reportes/. Con DRY_RUN=true no escribe.
//
// RIESGO: aunque solo lea, vincular la cuenta a un cliente no oficial va contra los
// Términos de WhatsApp y puede costar el bloqueo del número. Ver README.md.

import 'dotenv/config';
import { mkdirSync, writeFileSync } from 'node:fs';
import { Odoo } from './src/odoo.js';
import { manejarEntrante, avisarLeads, crearDirectorio, sincronizarTelefonos } from './src/bridge.js';
import { conReintentos } from './src/cola.js';
import { filasACsv } from './src/nombres.js';

const args = process.argv.slice(2);
const LOGIN_ONLY = args.includes('--login-only');
const ONCE = args.includes('--once');
const SYNC_PHONES = args.includes('--sync-phones');
const INCLUDE_PROBABLE = args.includes('--include-probable');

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
  matchByName: bool(process.env.MATCH_BY_CONTACT_NAME, true),
  filterCourtesy: bool(process.env.FILTER_COURTESY, true),
  skipInternal: bool(process.env.SKIP_INTERNAL_USERS, true),
  noTicketTag: (process.env.NO_TICKET_TAG || 'Sin tickets WhatsApp').trim(),
  noTicketTagId: null,
  unknownToLead: bool(process.env.UNKNOWN_TO_LEAD, true),
  // Un "Hola" suelto de un número nuevo crea lead (false: cuenta como cortesía).
  greetingToLead: bool(process.env.GREETING_TO_LEAD, true),
  leadTeamId: int(process.env.LEAD_TEAM_ID, 0) || null,
  leadTeam: (process.env.LEAD_TEAM || '').trim(),
  leadStage: (process.env.LEAD_STAGE || 'Interesadas Y Requieren Asist.').trim(),
  leadTag: (process.env.LEAD_TAG || 'WhatsApp').trim(),
  leadClosedStages: (process.env.LEAD_CLOSED_STAGES || 'Cancelado,Perdido').split(',').map((s) => s.trim()).filter(Boolean),
  // Quién atiende (responsable de leads; se le avisa de tickets y leads nuevos) y quiénes
  // solo siguen la mensajería. ALERT_USER_LOGIN queda como seguidor, por compatibilidad.
  responsibleLogin: (process.env.RESPONSIBLE_LOGIN || process.env.ODOO_LOGIN || '').trim(),
  followerLogins: [...new Set(
    `${process.env.FOLLOWER_LOGINS || ''},${process.env.ALERT_USER_LOGIN || ''}`.split(',').map((s) => s.trim()).filter(Boolean),
  )],
  stageName: process.env.STAGE_NAME || 'Suscripción sin Pago',
  alertTag: process.env.ALERT_TAG || 'Aviso lead enviado',
  alertIntervalMin: int(process.env.ALERT_INTERVAL_MIN, 30),
  alertSinceDays: int(process.env.ALERT_SINCE_DAYS, 3),
  dryRun: bool(process.env.DRY_RUN, true),
  sessionDir: process.env.WA_SESSION_DIR || '.wwebjs_auth',
};

// Si Odoo no responde al arrancar (p. ej. el servidor se reinició mientras Odoo.sh
// reconstruía), espera unos minutos en vez de salir; una clave mala sí sale de inmediato.
async function conectarOdoo() {
  const odoo = new Odoo(cfg);
  await conReintentos(() => odoo.authenticate(), { que: 'Conexión con Odoo' });
  console.log(`🔗 Conectado a Odoo (uid ${odoo.uid}).` + (cfg.dryRun ? '  [DRY_RUN]' : ''));
  return odoo;
}

// Responsable y seguidores -> { responsable, responsableUid, seguidores } (partners/usuario).
async function configurarAvisos(odoo) {
  const responsableUid = await odoo.usuarioId(cfg.responsibleLogin);
  const responsable = await odoo.partnerDeUsuario(cfg.responsibleLogin);
  if (cfg.responsibleLogin && !responsable) console.log(`⚠️  RESPONSIBLE_LOGIN=${cfg.responsibleLogin} no es un usuario de Odoo.`);
  const seguidores = (await odoo.partnersDeUsuarios(cfg.followerLogins)).filter((p) => p !== responsable);
  if (seguidores.length < cfg.followerLogins.filter((l) => l !== cfg.responsibleLogin).length) {
    console.log(`⚠️  Algún login de FOLLOWER_LOGINS no es un usuario de Odoo: ${cfg.followerLogins.join(', ')}.`);
  }
  console.log(`👤 Responsable: ${cfg.responsibleLogin || '(nadie)'} · 👀 Seguidores: ${cfg.followerLogins.filter((l) => l !== cfg.responsibleLogin).join(', ') || '(nadie)'}`);
  return { responsable, responsableUid, seguidores };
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

// Dónde quedan los leads de números que no están en Contactos (null = desactivado).
async function configurarLeads(odoo, aviso) {
  if (!cfg.unknownToLead) return null;
  const teamId = cfg.leadTeamId || (cfg.leadTeam ? await odoo.crmTeamId(cfg.leadTeam) : null);
  if (cfg.leadTeam && !teamId) console.log(`⚠️  No existe el equipo de ventas «${cfg.leadTeam}»: los leads quedan sin equipo.`);
  const stageId = cfg.leadStage ? await odoo.crmStageId(cfg.leadStage) : null;
  if (cfg.leadStage && !stageId) console.log(`⚠️  No existe la etapa «${cfg.leadStage}»: los leads quedan en la primera etapa.`);
  const tagId = cfg.leadTag ? await odoo.tagId(cfg.leadTag, !cfg.dryRun) : null;
  console.log(`🧲 Números que no están en Contactos -> leads (${cfg.leadStage}${cfg.leadTeam ? `, ${cfg.leadTeam}` : ''}).`);
  return { teamId, stageId, tagIds: tagId ? [tagId] : [], userId: aviso.responsableUid };
}

// Agenda de WhatsApp -> teléfonos de clientes en Odoo (una vez) y reporte CSV.
async function sincronizarDesdeWhatsApp(wa) {
  const odoo = await conectarOdoo();
  console.log('📇 Leyendo la agenda de WhatsApp...');
  const contactos = await wa.contactosGuardados();
  await wa.destroy();
  const partners = await odoo.partnersIndividuos();
  const r = await sincronizarTelefonos({ cfg, odoo, contactos, partners, incluirProbables: INCLUDE_PROBABLE });
  mkdirSync('reportes', { recursive: true });
  const archivo = `reportes/telefonos-${new Date().toISOString().slice(0, 16).replace(/[-:T]/g, '')}.csv`;
  writeFileSync(archivo, filasACsv(r.filas));
  console.log('Resumen:', JSON.stringify(r.resumen));
  console.log(`📄 Reporte: ${archivo}`);
  if (cfg.dryRun) console.log('Revisa el reporte; para aplicar, corre de nuevo con DRY_RUN=false.');
}

async function main() {
  if (ONCE) {
    const odoo = await conectarOdoo();
    await avisarLeads({ cfg, odoo, aviso: await configurarAvisos(odoo) });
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
  if (SYNC_PHONES) {
    await sincronizarDesdeWhatsApp(wa);
    process.exit(0);
  }

  const odoo = await conectarOdoo();
  const teamId = await equipoDeSoporte(odoo);
  cfg.noTicketTagId = await odoo.categoriaContactoId(cfg.noTicketTag);
  if (cfg.noTicketTag && !cfg.noTicketTagId) {
    console.log(`ℹ️  No existe la etiqueta de contacto «${cfg.noTicketTag}»: créala en Odoo para excluir contactos.`);
  }
  const directorio = cfg.matchByName ? crearDirectorio(odoo) : null;
  const aviso = await configurarAvisos(odoo);
  const lead = await configurarLeads(odoo, aviso);
  // Si Odoo no responde (p. ej. Odoo.sh reconstruyendo tras un merge), el mensaje se
  // reintenta unos minutos en vez de perderse; ver src/cola.js.
  wa.onMessage((m) => conReintentos(
    () => manejarEntrante({ cfg, odoo, teamId, directorio, lead, aviso }, m),
    { que: `Mensaje de +${m.fromNumber}` },
  ));
  console.log('👂 Escuchando mensajes entrantes (solo lectura)...');

  if (aviso.responsable || aviso.seguidores.length) {
    const ciclo = () => avisarLeads({ cfg, odoo, aviso }).catch((e) => console.log('Aviso:', e.message));
    await ciclo();
    setInterval(ciclo, cfg.alertIntervalMin * 60 * 1000);
  }

  await new Promise(() => {}); // mantener vivo
}

main().catch((e) => {
  console.error('Fallo:', e.message);
  process.exit(1);
});
