// Lógica del puente, sin WhatsApp ni red directa (recibe odoo por parámetro) para
// poder probarla. Todo lo que hace es leer o escribir en Odoo.

import { tituloTicket, cuerpoTicket, notaAvisoLead, notaSinCorreo } from './messages.js';

// Mensaje entrante -> ticket de Soporte.
//   - Contacto con un ticket de WhatsApp abierto: el mensaje se agrega a ese ticket.
//   - Si no: se crea un ticket nuevo. Si no hay correo al que responder, se deja una
//     nota interna para que el equipo lo sepa antes de contestar.
export async function manejarEntrante({ cfg, odoo, teamId, log = console.log }, { fromNumber, body, type }) {
  const partner = await odoo.partnerByPhone(fromNumber);
  if (!partner && cfg.onlyKnown) {
    log(`↩️  Mensaje de +${fromNumber} (no está en Contactos): omitido.`);
    return { accion: 'omitido' };
  }
  const html = cuerpoTicket(body, fromNumber, type);
  const quien = partner ? partner.name : `+${fromNumber}`;

  if (partner) {
    const abierto = await odoo.ticketAbiertoDeCliente(partner.id);
    if (abierto) {
      if (cfg.dryRun) {
        log(`[DRY_RUN] Se agregaría al ticket #${abierto} (${quien}).`);
        return { accion: 'agregar', ticketId: abierto };
      }
      await odoo.postMensajeCliente(abierto, partner.id, html);
      log(`➕ Agregado al ticket #${abierto} (${quien}).`);
      return { accion: 'agregado', ticketId: abierto };
    }
  }

  if (cfg.dryRun) {
    log(`[DRY_RUN] Se crearía un ticket para ${quien}.`);
    return { accion: 'crear' };
  }
  const res = await odoo.createTicket({
    name: tituloTicket(quien),
    partnerId: partner ? partner.id : false,
    teamId,
    description: html,
  });
  const ticketId = Array.isArray(res) ? res[0] : res;
  if (!partner || !partner.email) await odoo.postNotaInterna(ticketId, notaSinCorreo(!!partner));
  log(`🎫 Ticket #${ticketId} creado (${quien}).`);
  return { accion: 'creado', ticketId };
}

// Leads nuevos de la etapa -> nota en cada lead que menciona al responsable.
// Cada lead se avisa una sola vez (etiqueta cfg.alertTag).
export async function avisarLeads({ cfg, odoo, alertPartnerId, log = console.log }) {
  if (!alertPartnerId) return { avisados: 0 };
  const tagId = await odoo.tagId(cfg.alertTag, !cfg.dryRun);
  const leads = await odoo.leadsNuevosSinAvisar(cfg.stageName, tagId, 100, cfg.alertSinceDays);
  if (!leads.length) return { avisados: 0 };
  if (cfg.dryRun) {
    log(`[DRY_RUN] Se avisarían ${leads.length} lead/s nuevo/s en "${cfg.stageName}".`);
    return { avisados: 0, pendientes: leads.length };
  }
  for (const lead of leads) {
    await odoo.avisarEnLead(lead.id, alertPartnerId, notaAvisoLead(cfg.stageName));
  }
  await odoo.marcarAvisado(leads.map((l) => l.id), tagId);
  log(`🔔 Avisados ${leads.length} lead/s nuevo/s en Odoo.`);
  return { avisados: leads.length };
}
