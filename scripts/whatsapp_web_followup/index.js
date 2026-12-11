// Orquestador: lee leads "Suscripción sin Pago" desde Odoo y les envía el
// seguimiento por WhatsApp Web; registra de vuelta en el chatter de Odoo.
//
// Uso:
//   node index.js                 -> corrida normal (respeta DRY_RUN del .env)
//   node index.js --login-only    -> solo abre sesión / escanea QR y sale
//   node index.js --mode=digest   -> manda a OWNER_WHATSAPP el resumen de pendientes
//
// SEGURIDAD: automatizar WhatsApp Web va contra los Términos de WhatsApp y
// puede causar el baneo del número. Mantén DRY_RUN=true hasta estar seguro,
// usa MAX_PER_RUN bajo y volúmenes pequeños. Ver README.md.

import 'dotenv/config';
import { Odoo } from './src/odoo.js';
import { WhatsAppWeb } from './src/wa.js';
import { mensajeSeguimiento, mensajeDigest } from './src/messages.js';

const args = process.argv.slice(2);
const LOGIN_ONLY = args.includes('--login-only');
const MODE = (args.find((a) => a.startsWith('--mode=')) || '').split('=')[1] || 'followup';

const cfg = {
  url: process.env.ODOO_URL,
  db: process.env.ODOO_DB,
  login: process.env.ODOO_LOGIN,
  apiKey: process.env.ODOO_API_KEY,
  stageName: process.env.STAGE_NAME || 'Suscripción sin Pago',
  sentTag: process.env.WA_SENT_TAG || 'WhatsApp seguimiento enviado',
  countryCode: process.env.DEFAULT_COUNTRY_CODE || '56',
  dryRun: String(process.env.DRY_RUN || 'true').toLowerCase() !== 'false',
  maxPerRun: parseInt(process.env.MAX_PER_RUN || '15', 10),
  minDelay: parseInt(process.env.MIN_DELAY_SEC || '12', 10),
  maxDelay: parseInt(process.env.MAX_DELAY_SEC || '35', 10),
  ownerWa: process.env.OWNER_WHATSAPP || '',
  sessionDir: process.env.WA_SESSION_DIR || '.wwebjs_auth',
};

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const randDelay = () => (cfg.minDelay + Math.random() * (cfg.maxDelay - cfg.minDelay)) * 1000;

async function main() {
  const wa = new WhatsAppWeb({ sessionDir: cfg.sessionDir, defaultCountryCode: cfg.countryCode });
  await wa.init();

  if (LOGIN_ONLY) {
    console.log('Sesión lista. Puedes cerrar (Ctrl+C).');
    return;
  }

  const odoo = new Odoo(cfg);
  await odoo.authenticate();
  console.log(`🔗 Conectado a Odoo (uid ${odoo.uid}).`);

  if (MODE === 'digest') {
    const sentTagId = await odoo.ensureTag(cfg.sentTag);
    const leads = await odoo.leadsPendientes(cfg.stageName, sentTagId, 100);
    if (!leads.length) { console.log('No hay pendientes para el digest.'); return; }
    if (!cfg.ownerWa) { console.log('Falta OWNER_WHATSAPP en .env.'); return; }
    const body = mensajeDigest(leads);
    if (cfg.dryRun) {
      console.log('[DRY_RUN] Digest que se enviaría a', cfg.ownerWa, '\n', body);
    } else {
      await wa.send(cfg.ownerWa, body);
      console.log('Digest enviado al responsable.');
    }
    return;
  }

  // Modo followup (default)
  const sentTagId = await odoo.ensureTag(cfg.sentTag);
  const leads = await odoo.leadsPendientes(cfg.stageName, sentTagId, cfg.maxPerRun);
  console.log(`📋 ${leads.length} lead(s) pendientes (tope ${cfg.maxPerRun}).` +
    (cfg.dryRun ? '  [DRY_RUN activo: no se envía nada]' : ''));

  let enviados = 0, sinWa = 0, errores = 0;
  for (const lead of leads) {
    const msg = mensajeSeguimiento(lead.contact_name, lead.id);
    if (cfg.dryRun) {
      console.log(`\n[DRY_RUN] -> ${lead.contact_name} (${lead.phone})\n${msg}`);
      continue;
    }
    try {
      const r = await wa.send(lead.phone, msg);
      if (!r.ok) {
        sinWa++;
        console.log(`⚠️  ${lead.contact_name}: ${lead.phone} no tiene WhatsApp. Omitido.`);
      } else {
        enviados++;
        await odoo.marcarEnviado(
          lead.id, sentTagId,
          `<b>Seguimiento enviado por WhatsApp Web</b><br/>A: ${lead.phone}<br/><i>${msg}</i>`,
        );
        console.log(`✅ Enviado a ${lead.contact_name} (${lead.phone}).`);
      }
    } catch (e) {
      errores++;
      console.log(`❌ Error con ${lead.contact_name}: ${e.message}`);
    }
    await sleep(randDelay()); // ritmo humano entre mensajes
  }
  console.log(`\nResumen: ${enviados} enviados, ${sinWa} sin WhatsApp, ${errores} errores.`);
}

main()
  .catch((e) => { console.error('Fallo:', e.message); process.exitCode = 1; })
  .finally(async () => { await sleep(1500); process.exit(process.exitCode || 0); });
