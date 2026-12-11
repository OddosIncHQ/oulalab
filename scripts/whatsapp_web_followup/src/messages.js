// Plantillas de mensaje. Se personalizan por nombre y se rotan ligeramente
// para que no salgan todos idénticos (menos riesgo de ser marcados como spam).

function primerNombre(nombre) {
  const n = String(nombre || '').trim().split(/\s+/)[0];
  return n || '';
}

const VARIANTES = [
  (nombre) =>
    `Hola ${nombre} 👋 Soy del equipo de OulaLab. Vimos que empezaste tu suscripción pero el pago quedó pendiente, así que tu plan todavía no se activa. ¿Tuviste algún problema con el pago? Te ayudamos a completarlo 💜`,
  (nombre) =>
    `Hola ${nombre}, ¿cómo estás? Te escribimos de OulaLab 🌸 Notamos que tu suscripción quedó con el pago pendiente y aún no pudimos activártela. Si quieres, te ayudamos a terminar el proceso. ¿Te acomoda?`,
  (nombre) =>
    `¡Hola ${nombre}! Equipo OulaLab por aquí 👗 Tu suscripción quedó a un paso: solo falta completar el pago para activarla. ¿Te ayudamos a dejarla lista?`,
];

export function mensajeSeguimiento(contactName, seed = 0) {
  const nombre = primerNombre(contactName) || 'hola';
  const idx = Math.abs(seed) % VARIANTES.length;
  return VARIANTES[idx](nombre);
}

export function mensajeDigest(leads) {
  const lineas = leads.map((l, i) => `${i + 1}. ${l.contact_name || l.email_from || 'Sin nombre'} — ${l.phone}`);
  return (
    `🔔 *OulaLab — Seguimientos pendientes (Suscripción sin Pago)*\n` +
    `${leads.length} contacto(s) por recuperar:\n\n` +
    lineas.join('\n') +
    `\n\nRevisa sus actividades en el CRM de Odoo.`
  );
}
