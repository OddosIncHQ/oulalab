// Textos que el puente escribe en Odoo. Nunca se escribe nada en WhatsApp.

// Nota en el lead para avisar al responsable.
export function notaAvisoLead(stageName) {
  return (
    `<p>🔔 Nuevo lead en la etapa <b>${escapeHtml(stageName)}</b>.</p>` +
    '<p>Haz el seguimiento por correo desde este registro.</p>'
  );
}

// Primera línea de la nota de un ticket nuevo (avisa al responsable).
export function notaTicketNuevo() {
  return '<p>📥 Ticket nuevo desde WhatsApp.</p>';
}

// Nombre del lead creado a partir del mensaje de alguien que no está en Contactos.
export function tituloLead(nombre) {
  return `WhatsApp: ${nombre}`;
}

// Nota del lead nuevo: quién escribió y, si el nombre guardado se parece a una clienta, cuál.
export function notaNuevoProspecto(fromNumber, sugeridos = []) {
  let html =
    `<p>📲 Nuevo contacto por WhatsApp (+${escapeHtml(fromNumber)}). No está en Contactos: ` +
    'respóndele desde el teléfono de la empresa.</p>';
  if (sugeridos.length) {
    const lista = sugeridos.map((p) => `${escapeHtml(p.name)} (#${p.id})`).join(', ');
    html += `<p>🔎 Por el nombre guardado podría ser: ${lista}. Si es ella, agrega este teléfono a su contacto.</p>`;
  }
  return html;
}

// Nombre del ticket de Soporte creado a partir de un mensaje entrante.
export function tituloTicket(nombre) {
  return `WhatsApp: ${nombre || 'Cliente'}`;
}

const TIPOS = {
  image: 'una imagen',
  video: 'un video',
  audio: 'un audio',
  ptt: 'una nota de voz',
  document: 'un documento',
  sticker: 'un sticker',
  location: 'una ubicación',
  vcard: 'un contacto',
  multi_vcard: 'contactos',
};

// Mensaje recibido por WhatsApp, tal como queda en el ticket. Los adjuntos no se
// copian a Odoo: se indica que hay uno para revisarlo en el teléfono.
export function cuerpoTicket(texto, fromNumber, tipo = 'chat') {
  const t = (texto || '').trim();
  const adjunto = tipo && tipo !== 'chat' ? (TIPOS[tipo] || `un mensaje de tipo ${tipo}`) : '';
  let cuerpo = t ? `<blockquote>${escapeHtml(t)}</blockquote>` : '';
  if (adjunto) {
    cuerpo += `<p><i>Incluye ${escapeHtml(adjunto)}: revísalo en el WhatsApp del teléfono de la empresa.</i></p>`;
  }
  if (!cuerpo) cuerpo = '<p><i>(sin texto)</i></p>';
  return `<p><b>Mensaje recibido por WhatsApp</b> (+${escapeHtml(fromNumber)})</p>${cuerpo}`;
}

// Nota interna cuando no hay correo al que responder desde el ticket.
export function notaSinCorreo(registrado) {
  return registrado
    ? '<p>⚠️ Este contacto no tiene correo en Odoo: una respuesta enviada desde el ticket no le llegará. ' +
      'Agrega su correo o respóndele desde el WhatsApp del teléfono de la empresa.</p>'
    : '<p>⚠️ El remitente no está en Contactos: no hay correo al que responder desde el ticket. ' +
      'Créalo con su correo o respóndele desde el WhatsApp del teléfono de la empresa.</p>';
}

// Nota interna cuando el cliente se identificó por el nombre guardado en el WhatsApp de la
// empresa (su teléfono no estaba en Odoo).
export function notaIdentificadoPorNombre(nombreWhatsapp, telefono, completado) {
  return (
    `<p>ℹ️ Cliente identificado por el nombre con que está guardado en el WhatsApp de la empresa ` +
    `(«${escapeHtml(nombreWhatsapp)}»): el número +${escapeHtml(telefono)} no estaba en Odoo` +
    (completado ? ' y se agregó a su contacto' : '') +
    '. Si no es la persona correcta, cambia el cliente del ticket.</p>'
  );
}

// Nota interna con los clientes que podrían ser el remitente (no se asignan solos).
export function notaPosiblesClientes(nombreWhatsapp, candidatos) {
  const lista = candidatos.map((p) => `${escapeHtml(p.name)} (#${p.id})`).join(', ');
  return (
    `<p>🔎 En el WhatsApp de la empresa está guardado como «${escapeHtml(nombreWhatsapp)}». ` +
    `Posible cliente: ${lista}. Si corresponde, asígnalo al ticket y agrega el teléfono a su contacto.</p>`
  );
}

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}
