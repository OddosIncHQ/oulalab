// Lógica del puente, sin WhatsApp ni red directa (recibe odoo por parámetro) para
// poder probarla. Todo lo que hace es leer o escribir en Odoo.

import {
  tituloTicket, cuerpoTicket, notaAvisoLead, notaSinCorreo, notaIdentificadoPorNombre, notaPosiblesClientes,
  tituloLead, notaNuevoProspecto, notaTicketNuevo,
} from './messages.js';

// A quién avisar. aviso = { responsable: partnerId|null, seguidores: [partnerId] }.
const avisados = (aviso) => [...new Set([aviso && aviso.responsable, ...((aviso && aviso.seguidores) || [])].filter(Boolean))];
const seguidoresDe = (aviso) => ((aviso && aviso.seguidores) || []).filter(Boolean);
import { buscarPorNombre, planTelefonos, prepararDirectorio, tieneTelefono } from './nombres.js';
import { clasificarMensaje } from './filtro.js';

// Contactos de Odoo para identificar por nombre, leídos una vez por hora (no en cada
// mensaje). Devuelve una función async que entrega el directorio preparado.
export function crearDirectorio(odoo, { ttlMin = 60, log = console.log } = {}) {
  let dir = null;
  let vence = 0;
  return async () => {
    if (!dir || Date.now() > vence) {
      try {
        dir = prepararDirectorio(await odoo.partnersIndividuos());
        vence = Date.now() + ttlMin * 60000;
      } catch (e) {
        log('⚠️  No se pudo leer Contactos de Odoo para identificar por nombre:', e.message);
        if (!dir) return prepararDirectorio([]);
      }
    }
    return dir;
  };
}

// Mensaje entrante -> ticket de Soporte.
//   - El remitente se busca por teléfono en Contactos. Si no está, y en el WhatsApp de la
//     empresa está guardado con un nombre que calza EXACTO con un solo cliente, se usa ese
//     cliente y, si no tenía teléfono, se le agrega este número.
//   - No abren ticket: mensajes del equipo (usuarios internos de Odoo), contactos con la
//     etiqueta cfg.noTicketTag, y mensajes de cortesía (un saludo suelto incluido) o
//     stickers (ver filtro.js).
//   - Contacto con un ticket de WhatsApp abierto: el mensaje se agrega a ese ticket
//     (también un "gracias"; los stickers no).
//   - Si no: se crea un ticket nuevo, con una nota interna cuando hay algo que revisar
//     (identificado por nombre, sin correo al que responder, posibles clientes).
export async function manejarEntrante(
  { cfg, odoo, teamId, directorio = null, lead = null, aviso = null, log = console.log },
  { fromNumber, body, type, contactName = null, profileName = null },
) {
  let partner = await odoo.partnerByPhone(fromNumber);
  let porNombre = null; // { completado } cuando se identificó por el nombre guardado
  let sugeridos = [];

  if (!partner && contactName && directorio && cfg.matchByName !== false) {
    const m = buscarPorNombre(contactName, await directorio());
    if (m.tipo === 'exacto') {
      partner = m.partner;
      porNombre = { completado: false };
      if (!tieneTelefono(partner)) {
        if (cfg.dryRun) log(`[DRY_RUN] Se agregaría el teléfono +${fromNumber} a ${partner.name}.`);
        else porNombre.completado = await odoo.setTelefonoSiVacio(partner.id, `+${fromNumber}`);
      }
    } else if (m.tipo === 'probable') {
      sugeridos = [m.partner];
    } else if (m.tipo === 'ambiguo') {
      sugeridos = m.candidatos;
    }
  }

  if (partner && partner.partner_share === false && cfg.skipInternal !== false) {
    log(`🚫 Mensaje de +${fromNumber} (${partner.name}): es del equipo, sin ticket.`);
    return { accion: 'interno' };
  }
  if (partner && cfg.noTicketTagId && (partner.category_id || []).includes(cfg.noTicketTagId)) {
    log(`🏷️  Mensaje de +${fromNumber} (${partner.name}): contacto con la etiqueta «${cfg.noTicketTag}», sin ticket.`);
    return { accion: 'etiqueta' };
  }
  if (!partner && cfg.unknownToLead && lead) {
    return manejarProspecto({ cfg, odoo, lead, aviso, log }, { fromNumber, body, type, contactName, profileName }, sugeridos);
  }
  if (!partner && cfg.onlyKnown) {
    const pista = sugeridos.length ? ` Posible cliente: ${sugeridos.map((p) => `${p.name} (#${p.id})`).join(', ')}.` : '';
    log(`↩️  Mensaje de +${fromNumber} (no está en Contactos): omitido.${pista}`);
    return { accion: 'omitido', sugeridos: sugeridos.map((p) => p.id) };
  }
  const html = cuerpoTicket(body, fromNumber, type);
  const quien = partner ? partner.name : `+${fromNumber}`;
  const clase = cfg.filterCourtesy === false ? null : clasificarMensaje(body, type);
  const abierto = partner ? await odoo.ticketAbiertoDeCliente(partner.id) : null;
  const cortesia = clase === 'cortesia' || clase === 'saludo';

  if (clase === 'sticker' || (cortesia && !abierto)) {
    log(`💬 Mensaje de cortesía de ${quien}: sin ticket.`);
    return { accion: 'cortesia' };
  }
  if (abierto) {
    if (cfg.dryRun) {
      log(`[DRY_RUN] Se agregaría al ticket #${abierto} (${quien}).`);
      return { accion: 'agregar', ticketId: abierto };
    }
    await odoo.postMensajeCliente(abierto, partner.id, html);
    log(`➕ Agregado al ticket #${abierto} (${quien}).`);
    return { accion: 'agregado', ticketId: abierto };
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

  // Los seguidores (p. ej. por seguir al equipo de Soporte) ya reciben el aviso de Odoo;
  // la nota menciona al responsable, que es quien atiende y no lo recibiría si el puente
  // entra a Odoo con su propio usuario.
  const seguidores = seguidoresDe(aviso);
  if (seguidores.length) await odoo.seguir('helpdesk.ticket', ticketId, seguidores);
  const responsable = aviso && aviso.responsable ? [aviso.responsable] : [];
  const nota = [];
  if (porNombre) nota.push(notaIdentificadoPorNombre(contactName, fromNumber, porNombre.completado));
  if (!partner && sugeridos.length) nota.push(notaPosiblesClientes(contactName, sugeridos));
  if (!partner || !partner.email) nota.push(notaSinCorreo(!!partner));
  if (responsable.length) nota.unshift(notaTicketNuevo());
  if (nota.length) await odoo.postNotaInterna(ticketId, nota.join(''), responsable);
  log(`🎫 Ticket #${ticketId} creado (${quien}).`);
  return { accion: 'creado', ticketId };
}

// Número que no está en Contactos -> lead en el CRM (prospecto).
//   - Si ya hay un lead abierto con ese teléfono, el mensaje se agrega como nota.
//   - Si no, se crea una oportunidad (equipo, etapa, responsable y etiqueta de lead) con
//     el mensaje, y una nota que avisa al responsable.
//   - Un saludo suelto ("Hola", "Buenas tardes") SÍ crea lead: así suele empezar una
//     consulta, y la persona puede quedar esperando respuesta (cfg.greetingToLead).
//   - Un "gracias", un "ok" o una despedida sueltos no crean lead (sí se agregan a uno
//     abierto); los stickers nunca se agregan.
// Al prospecto no le llega nada: no tiene correo y el puente no envía por WhatsApp.
async function manejarProspecto({ cfg, odoo, lead, aviso, log }, { fromNumber, body, type, contactName, profileName }, sugeridos) {
  const nombre = contactName || profileName || null;
  const quien = nombre ? `${nombre} (+${fromNumber})` : `+${fromNumber}`;
  const clase = cfg.filterCourtesy === false ? null : clasificarMensaje(body, type);
  const abierto = await odoo.leadAbiertoPorTelefono(fromNumber, cfg.leadClosedStages || []);
  const cortesia = clase === 'cortesia' || (clase === 'saludo' && cfg.greetingToLead === false);

  if (clase === 'sticker' || (cortesia && !abierto)) {
    log(`💬 Mensaje de cortesía de ${quien} (no está en Contactos): sin lead.`);
    return { accion: 'cortesia' };
  }
  const html = cuerpoTicket(body, fromNumber, type);
  const avisar = avisados(aviso);
  if (abierto) {
    if (cfg.dryRun) {
      log(`[DRY_RUN] Se agregaría al lead #${abierto} (${quien}).`);
      return { accion: 'agregar_lead', leadId: abierto };
    }
    await odoo.notaEnLead(abierto, html, avisar);
    log(`➕ Agregado al lead #${abierto} (${quien}).`);
    return { accion: 'lead_agregado', leadId: abierto };
  }
  if (cfg.dryRun) {
    log(`[DRY_RUN] Se crearía un lead para ${quien}.`);
    return { accion: 'crear_lead' };
  }
  const leadId = await odoo.crearLead({
    name: tituloLead(nombre || `+${fromNumber}`),
    contactName: nombre,
    phone: `+${fromNumber}`,
    teamId: lead.teamId,
    stageId: lead.stageId,
    userId: lead.userId,
    tagIds: lead.tagIds,
    description: html,
  });
  const seguidores = seguidoresDe(aviso);
  if (seguidores.length) await odoo.seguir('crm.lead', leadId, seguidores);
  await odoo.notaEnLead(leadId, notaNuevoProspecto(fromNumber, sugeridos), avisar);
  log(`🧲 Lead #${leadId} creado (${quien}).`);
  return { accion: 'lead_creado', leadId };
}

// Contactos guardados en WhatsApp -> teléfonos en Odoo.
// Solo agrega el número a clientes SIN teléfono; nunca reemplaza uno existente.
// Por defecto aplica solo las coincidencias exactas de nombre; las probables quedan en el
// reporte para revisarlas (o se aplican con incluirProbables). En DRY_RUN no escribe.
export async function sincronizarTelefonos({ cfg, odoo, contactos, partners, incluirProbables = false, log = console.log }) {
  const filas = planTelefonos(contactos, prepararDirectorio(partners));
  const aplicar = filas.filter((f) => f.accion === 'completar' && (f.criterio === 'exacto' || incluirProbables));
  let aplicadas = 0;
  if (!cfg.dryRun) {
    for (const f of aplicar) {
      if (await odoo.setTelefonoSiVacio(f.partnerId, `+${f.telefono}`)) {
        f.aplicado = true;
        aplicadas += 1;
      }
    }
  }
  const resumen = {};
  for (const f of filas) {
    const k = f.accion === 'completar' ? `completar_${f.criterio}` : f.accion;
    resumen[k] = (resumen[k] || 0) + 1;
  }
  log(
    (cfg.dryRun ? `[DRY_RUN] Se agregarían ${aplicar.length}` : `📇 Agregados ${aplicadas}`) +
      ` teléfono/s a clientes de Odoo (de ${filas.length} contactos de WhatsApp).`,
  );
  return { filas, resumen, aplicadas, pendientes: cfg.dryRun ? aplicar.length : aplicar.length - aplicadas };
}

// Leads nuevos de la etapa -> nota en cada lead que menciona al responsable y a los
// seguidores, que además quedan siguiendo el lead. Cada lead se avisa una sola vez
// (etiqueta cfg.alertTag).
export async function avisarLeads({ cfg, odoo, aviso, log = console.log }) {
  const avisar = avisados(aviso);
  if (!avisar.length) return { avisados: 0 };
  const tagId = await odoo.tagId(cfg.alertTag, !cfg.dryRun);
  const leads = await odoo.leadsNuevosSinAvisar(cfg.stageName, tagId, 100, cfg.alertSinceDays);
  if (!leads.length) return { avisados: 0 };
  if (cfg.dryRun) {
    log(`[DRY_RUN] Se avisarían ${leads.length} lead/s nuevo/s en "${cfg.stageName}".`);
    return { avisados: 0, pendientes: leads.length };
  }
  for (const lead of leads) {
    const seguidores = seguidoresDe(aviso);
    if (seguidores.length) await odoo.seguir('crm.lead', lead.id, seguidores);
    await odoo.avisarEnLead(lead.id, avisar, notaAvisoLead(cfg.stageName));
  }
  await odoo.marcarAvisado(leads.map((l) => l.id), tagId);
  log(`🔔 Avisados ${leads.length} lead/s nuevo/s en Odoo.`);
  return { avisados: leads.length };
}
