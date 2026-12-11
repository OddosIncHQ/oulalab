// Plantillas de mensaje.
// WhatsApp se usa solo para avisar al responsable; a los clientes NO se les escribe.

export function mensajeAvisoLeads(leads) {
  const lineas = leads.map((l, i) => {
    const quien = l.contact_name || l.email_from || 'Sin nombre';
    return `${i + 1}. ${quien}${l.phone ? ` — ${l.phone}` : ''}`;
  });
  const titulo = leads.length === 1
    ? '🔔 *OulaLab* — Nuevo posible lead (Suscripción sin Pago)'
    : `🔔 *OulaLab* — ${leads.length} posibles leads nuevos (Suscripción sin Pago)`;
  return (
    `${titulo}\n\n` +
    lineas.join('\n') +
    `\n\nHaz el seguimiento por correo desde el CRM de Odoo.`
  );
}

// Nombre del ticket de Helpdesk creado a partir de un mensaje entrante.
export function tituloTicket(partnerName) {
  return `WhatsApp: ${partnerName || 'Cliente'}`;
}

// Cuerpo (chatter) del ticket con el mensaje recibido.
export function cuerpoTicket(texto, fromNumber) {
  const t = (texto || '').trim() || '(sin texto)';
  return (
    `<b>Mensaje recibido por WhatsApp</b> (${fromNumber})<br/>` +
    `<blockquote>${escapeHtml(t)}</blockquote>`
  );
}

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

// Convierte el HTML de una respuesta de Odoo a texto plano para WhatsApp.
export function htmlToText(html) {
  return String(html || '')
    .replace(/<\s*br\s*\/?>/gi, '\n')
    .replace(/<\/\s*(p|div|li|h[1-6])\s*>/gi, '\n')
    .replace(/<[^>]+>/g, '')
    .replace(/&nbsp;/gi, ' ')
    .replace(/&amp;/gi, '&')
    .replace(/&lt;/gi, '<')
    .replace(/&gt;/gi, '>')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}
