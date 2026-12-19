// Pruebas de la lógica del puente con un Odoo falso (sin WhatsApp ni red).
// Correr: npm test

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { esChatPersonal, telefonoDeRemitente } from '../src/ids.js';
import { manejarEntrante, avisarLeads, sincronizarTelefonos, crearDirectorio } from '../src/bridge.js';
import { cuerpoTicket } from '../src/messages.js';
import { prepararDirectorio } from '../src/nombres.js';

const ESCRITURAS = new Set([
  'createTicket', 'postMensajeCliente', 'postNotaInterna', 'avisarEnLead', 'marcarAvisado', 'setTelefonoSiVacio',
  'crearLead', 'notaEnLead', 'seguir',
]);

function odooFalso({ partner = null, abierto = null, leads = [], partners = [], telefonoVacio = true, leadAbierto = null } = {}) {
  const llamadas = [];
  const reg = (...a) => llamadas.push(a);
  return {
    llamadas,
    escrituras: () => llamadas.filter(([n]) => ESCRITURAS.has(n)),
    async partnerByPhone(d) { reg('partnerByPhone', d); return partner; },
    async ticketAbiertoDeCliente(id) { reg('ticketAbiertoDeCliente', id); return abierto; },
    async createTicket(v) { reg('createTicket', v); return [501]; },
    async postMensajeCliente(t, p, b) { reg('postMensajeCliente', t, p, b); },
    async postNotaInterna(t, b, pids = []) { reg('postNotaInterna', t, b, pids); },
    async tagId(n, crear) { reg('tagId', n, crear); return crear ? 7 : null; },
    async leadsNuevosSinAvisar(s, t, l, d) { reg('leadsNuevosSinAvisar', s, t, l, d); return leads; },
    async avisarEnLead(id, p, b) { reg('avisarEnLead', id, p, b); },
    async marcarAvisado(ids, t) { reg('marcarAvisado', ids, t); },
    async setTelefonoSiVacio(id, phone) { reg('setTelefonoSiVacio', id, phone); return telefonoVacio; },
    async partnersIndividuos() { reg('partnersIndividuos'); return partners; },
    async leadAbiertoPorTelefono(d, cerradas) { reg('leadAbiertoPorTelefono', d, cerradas); return leadAbierto; },
    async crearLead(vals) { reg('crearLead', vals); return 501; },
    async notaEnLead(id, body, pids) { reg('notaEnLead', id, body, pids); },
    async seguir(model, id, pids) { reg('seguir', model, id, pids); },
  };
}

const cfg = (extra = {}) => ({
  onlyKnown: true, dryRun: false, stageName: 'Suscripción sin Pago',
  alertTag: 'Aviso lead enviado', alertSinceDays: 3, ...extra,
});
const log = () => {};
const MSG = { fromNumber: '56912345678', body: 'Hola, ¿cuándo llega mi pedido?', type: 'chat' };

test('teléfono desde @c.us y @lid; grupos y estados no son personales', async () => {
  assert.equal(await telefonoDeRemitente('56912345678@c.us'), '56912345678');
  assert.equal(await telefonoDeRemitente('1234567890@lid', async () => '56987654321@c.us'), '56987654321');
  assert.equal(await telefonoDeRemitente('1234567890@lid', async () => { throw new Error('x'); }), null);
  assert.equal(await telefonoDeRemitente('1234567890@lid', async () => null), null);
  assert.equal(await telefonoDeRemitente('1234567890@lid'), null);
  assert.equal(await telefonoDeRemitente('120363@g.us', async () => '1@c.us'), null);
  assert.equal(esChatPersonal('status@broadcast'), false);
  assert.equal(esChatPersonal('123@newsletter'), false);
});

test('remitente que no está en Contactos: se omite sin escribir nada', async () => {
  const odoo = odooFalso();
  const r = await manejarEntrante({ cfg: cfg(), odoo, teamId: 2, log }, MSG);
  assert.equal(r.accion, 'omitido');
  assert.deepEqual(odoo.escrituras(), []);
});

test('contacto con correo y sin ticket abierto: crea ticket sin nota', async () => {
  const odoo = odooFalso({ partner: { id: 40, name: 'Clienta Uno', email: 'c1@example.com' } });
  const r = await manejarEntrante({ cfg: cfg(), odoo, teamId: 2, log }, MSG);
  assert.equal(r.accion, 'creado');
  assert.equal(r.ticketId, 501);
  const [[, vals]] = odoo.escrituras();
  assert.equal(vals.partnerId, 40);
  assert.equal(vals.teamId, 2);
  assert.equal(vals.name, 'WhatsApp: Clienta Uno');
  assert.match(vals.description, /\+56912345678/);
  assert.match(vals.description, /cuándo llega mi pedido/);
  assert.equal(odoo.escrituras().length, 1);
});

test('contacto sin correo: crea ticket y deja nota interna', async () => {
  const odoo = odooFalso({ partner: { id: 41, name: 'Clienta Dos', email: false } });
  await manejarEntrante({ cfg: cfg(), odoo, teamId: 2, log }, MSG);
  assert.deepEqual(odoo.escrituras().map(([n]) => n), ['createTicket', 'postNotaInterna']);
  assert.equal(odoo.escrituras()[1][1], 501);
  assert.match(odoo.escrituras()[1][2], /no tiene correo/);
});

test('ticket abierto: el mensaje se agrega a nombre de la clienta', async () => {
  const odoo = odooFalso({ partner: { id: 40, name: 'Clienta Uno', email: 'c1@example.com' }, abierto: 77 });
  const r = await manejarEntrante({ cfg: cfg(), odoo, teamId: 2, log }, MSG);
  assert.equal(r.accion, 'agregado');
  const esc = odoo.escrituras();
  assert.equal(esc.length, 1);
  assert.deepEqual(esc[0].slice(0, 3), ['postMensajeCliente', 77, 40]);
});

test('DRY_RUN: no escribe nada en Odoo', async () => {
  for (const abierto of [null, 77]) {
    const odoo = odooFalso({ partner: { id: 40, name: 'Clienta Uno', email: 'c1@example.com' }, abierto });
    await manejarEntrante({ cfg: cfg({ dryRun: true }), odoo, teamId: 2, log }, MSG);
    assert.deepEqual(odoo.escrituras(), []);
  }
});

test('sin exigir contacto: ticket sin cliente y con nota de remitente no registrado', async () => {
  const odoo = odooFalso();
  await manejarEntrante({ cfg: cfg({ onlyKnown: false }), odoo, teamId: 2, log }, MSG);
  const [[, vals], [, , nota]] = odoo.escrituras();
  assert.equal(vals.partnerId, false);
  assert.equal(vals.name, 'WhatsApp: +56912345678');
  assert.match(nota, /no está en Contactos/);
});

test('aviso de leads: sin responsable no hace nada', async () => {
  const odoo = odooFalso({ leads: [{ id: 1 }] });
  const r = await avisarLeads({ cfg: cfg(), odoo, aviso: { responsable: null, seguidores: [] }, log });
  assert.equal(r.avisados, 0);
  assert.deepEqual(odoo.llamadas, []);
});

test('aviso de leads: una nota por lead y etiqueta de ya avisado', async () => {
  const odoo = odooFalso({ leads: [{ id: 1 }, { id: 2 }] });
  const r = await avisarLeads({ cfg: cfg(), odoo, aviso: { responsable: 9, seguidores: [12] }, log });
  assert.equal(r.avisados, 2);
  assert.deepEqual(odoo.escrituras().map((c) => c.slice(0, 4)), [
    ['seguir', 'crm.lead', 1, [12]], ['avisarEnLead', 1, [9, 12], odoo.escrituras()[1][3]],
    ['seguir', 'crm.lead', 2, [12]], ['avisarEnLead', 2, [9, 12], odoo.escrituras()[3][3]],
    ['marcarAvisado', [1, 2], 7],
  ]);
  const [, stage, , limite, dias] = odoo.llamadas.find(([n]) => n === 'leadsNuevosSinAvisar');
  assert.equal(stage, 'Suscripción sin Pago');
  assert.equal(limite, 100);
  assert.equal(dias, 3);
});

test('aviso de leads en DRY_RUN: no crea la etiqueta ni escribe', async () => {
  const odoo = odooFalso({ leads: [{ id: 1 }, { id: 2 }] });
  const r = await avisarLeads({ cfg: cfg({ dryRun: true }), odoo, aviso: { responsable: 9, seguidores: [] }, log });
  assert.equal(r.pendientes, 2);
  assert.deepEqual(odoo.llamadas.find(([n]) => n === 'tagId'), ['tagId', 'Aviso lead enviado', false]);
  assert.deepEqual(odoo.escrituras(), []);
});

test('cuerpo del ticket: escapa HTML e indica adjuntos', () => {
  const html = cuerpoTicket('<script>x</script>', '56912345678');
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<script>/);
  const foto = cuerpoTicket('', '56912345678', 'image');
  assert.match(foto, /una imagen/);
  assert.doesNotMatch(foto, /sin texto/);
  assert.match(cuerpoTicket('', '56912345678'), /sin texto/);
});

// ---------- Identificación por el nombre guardado en WhatsApp ----------

const C = (id, name, extra = {}) => ({ id, name, email: `c${id}@example.com`, phone: false, phone_sanitized: false, ...extra });
const CLIENTES = [
  C(1, 'Camila Andrea Torres Pérez'),
  C(2, 'Josefa Muñoz'),
  C(3, 'María José Rojas', { phone: '+56 9 8765 4321', phone_sanitized: '+56987654321' }),
];
const directorio = async () => prepararDirectorio(CLIENTES);
const DE = (contactName) => ({ ...MSG, contactName });

test('número no registrado y nombre guardado exacto: usa ese cliente y completa su teléfono', async () => {
  const odoo = odooFalso();
  const r = await manejarEntrante({ cfg: cfg(), odoo, teamId: 2, directorio, log }, DE('JOSEFA MUÑOZ'));
  assert.equal(r.accion, 'creado');
  const esc = odoo.escrituras();
  assert.deepEqual(esc.map(([n]) => n), ['setTelefonoSiVacio', 'createTicket', 'postNotaInterna']);
  assert.deepEqual(esc[0].slice(1), [2, '+56912345678']);
  assert.equal(esc[1][1].partnerId, 2);
  assert.equal(esc[1][1].name, 'WhatsApp: Josefa Muñoz');
  assert.match(esc[2][2], /identificado por el nombre/);
  assert.match(esc[2][2], /se agregó a su contacto/);
});

test('nombre exacto de un cliente que ya tiene otro teléfono: no se cambia su teléfono', async () => {
  const odoo = odooFalso();
  await manejarEntrante({ cfg: cfg(), odoo, teamId: 2, directorio, log }, DE('Maria Jose Rojas'));
  const esc = odoo.escrituras();
  assert.deepEqual(esc.map(([n]) => n), ['createTicket', 'postNotaInterna']);
  assert.equal(esc[0][1].partnerId, 3);
  assert.doesNotMatch(esc[1][2], /se agregó/);
});

test('el número ya está en Odoo: no se mira el nombre', async () => {
  const odoo = odooFalso({ partner: { id: 40, name: 'Clienta Uno', email: 'c1@example.com' } });
  await manejarEntrante({ cfg: cfg(), odoo, teamId: 2, directorio, log }, DE('Josefa Muñoz'));
  assert.deepEqual(odoo.escrituras().map(([n]) => n), ['createTicket']);
  assert.equal(odoo.escrituras()[0][1].partnerId, 40);
});

test('nombre parcial: no se asigna solo; con TICKET_ONLY_KNOWN_CONTACTS se omite', async () => {
  const odoo = odooFalso();
  const r = await manejarEntrante({ cfg: cfg(), odoo, teamId: 2, directorio, log }, DE('Camila Torres'));
  assert.equal(r.accion, 'omitido');
  assert.deepEqual(r.sugeridos, [1]);
  assert.deepEqual(odoo.escrituras(), []);
});

test('nombre parcial sin exigir contacto: ticket sin cliente y una nota con el posible cliente', async () => {
  const odoo = odooFalso();
  await manejarEntrante({ cfg: cfg({ onlyKnown: false }), odoo, teamId: 2, directorio, log }, DE('Camila Torres'));
  const esc = odoo.escrituras();
  assert.deepEqual(esc.map(([n]) => n), ['createTicket', 'postNotaInterna']);
  assert.equal(esc[0][1].partnerId, false);
  assert.match(esc[1][2], /Posible cliente: Camila Andrea Torres Pérez \(#1\)/);
  assert.match(esc[1][2], /no está en Contactos/);
});

test('identificación por nombre en DRY_RUN o desactivada: no escribe', async () => {
  const seco = odooFalso();
  await manejarEntrante({ cfg: cfg({ dryRun: true }), odoo: seco, teamId: 2, directorio, log }, DE('Josefa Muñoz'));
  assert.deepEqual(seco.escrituras(), []);
  const off = odooFalso();
  const r = await manejarEntrante({ cfg: cfg({ matchByName: false }), odoo: off, teamId: 2, directorio, log }, DE('Josefa Muñoz'));
  assert.equal(r.accion, 'omitido');
  assert.deepEqual(off.escrituras(), []);
});

const AGENDA = [
  { numero: '56911111111', nombre: 'Josefa Muñoz' }, // exacto
  { numero: '56922222222', nombre: 'Camila Torres' }, // probable
  { numero: '56987654321', nombre: 'Otra Persona' }, // ya registrado
];

test('agenda -> Odoo en DRY_RUN: no escribe y cuenta lo pendiente', async () => {
  const odoo = odooFalso();
  const r = await sincronizarTelefonos({ cfg: cfg({ dryRun: true }), odoo, contactos: AGENDA, partners: CLIENTES, log });
  assert.deepEqual(odoo.escrituras(), []);
  assert.equal(r.pendientes, 1);
  assert.deepEqual(r.resumen, { completar_exacto: 1, completar_probable: 1, ya_registrado: 1 });
});

test('agenda -> Odoo: aplica solo exactos; las probables con incluirProbables', async () => {
  const odoo = odooFalso();
  const r = await sincronizarTelefonos({ cfg: cfg(), odoo, contactos: AGENDA, partners: CLIENTES, log });
  assert.deepEqual(odoo.escrituras().map((c) => c.slice(1)), [[2, '+56911111111']]);
  assert.equal(r.aplicadas, 1);
  assert.equal(r.filas.find((f) => f.partnerId === 2).aplicado, true);

  const odoo2 = odooFalso();
  const r2 = await sincronizarTelefonos({ cfg: cfg(), odoo: odoo2, contactos: AGENDA, partners: CLIENTES, incluirProbables: true, log });
  assert.deepEqual(odoo2.escrituras().map((c) => c.slice(1)), [[2, '+56911111111'], [1, '+56922222222']]);
  assert.equal(r2.aplicadas, 2);
});

test('agenda -> Odoo: si el cliente ya tenía teléfono al escribir, no se cuenta', async () => {
  const odoo = odooFalso({ telefonoVacio: false });
  const r = await sincronizarTelefonos({ cfg: cfg(), odoo, contactos: AGENDA, partners: CLIENTES, log });
  assert.equal(r.aplicadas, 0);
  assert.equal(r.pendientes, 1);
  assert.equal(r.filas.find((f) => f.partnerId === 2).aplicado, undefined);
});

test('directorio: se lee una vez por hora y sobrevive a un error de lectura', async () => {
  const odoo = odooFalso({ partners: CLIENTES });
  const dir = crearDirectorio(odoo, { log });
  const a = await dir();
  await dir();
  assert.equal(odoo.llamadas.filter(([n]) => n === 'partnersIndividuos').length, 1);
  assert.equal(a.items.length, 3);
  const roto = crearDirectorio({ async partnersIndividuos() { throw new Error('caído'); } }, { log });
  assert.equal((await roto()).items.length, 0);
});

// ---------- Mensajes que no abren ticket ----------

const CLIENTA = { id: 40, name: 'Clienta Uno', email: 'c1@example.com', partner_share: true };
const TEXTO = (body, type = 'chat') => ({ fromNumber: '56912345678', body, type });

test('cortesía sin ticket abierto: no crea nada', async () => {
  const odoo = odooFalso({ partner: CLIENTA });
  const r = await manejarEntrante({ cfg: cfg(), odoo, teamId: 2, log }, TEXTO('Muchas gracias!! 😊'));
  assert.equal(r.accion, 'cortesia');
  assert.deepEqual(odoo.escrituras(), []);
});

test('cortesía con ticket abierto: se agrega al ticket; un sticker no', async () => {
  const odoo = odooFalso({ partner: CLIENTA, abierto: 7 });
  const r = await manejarEntrante({ cfg: cfg(), odoo, teamId: 2, log }, TEXTO('gracias!'));
  assert.equal(r.accion, 'agregado');
  assert.deepEqual(odoo.escrituras().map(([n, t]) => [n, t]), [['postMensajeCliente', 7]]);
  const odoo2 = odooFalso({ partner: CLIENTA, abierto: 7 });
  const r2 = await manejarEntrante({ cfg: cfg(), odoo: odoo2, teamId: 2, log }, TEXTO('', 'sticker'));
  assert.equal(r2.accion, 'cortesia');
  assert.deepEqual(odoo2.escrituras(), []);
});

test('cortesía de un número desconocido sin exigir contacto: tampoco abre ticket', async () => {
  const odoo = odooFalso();
  const r = await manejarEntrante({ cfg: cfg({ onlyKnown: false }), odoo, teamId: 2, log }, TEXTO('Hola, buenas tardes'));
  assert.equal(r.accion, 'cortesia');
  assert.deepEqual(odoo.escrituras(), []);
});

test('FILTER_COURTESY=false: la cortesía abre ticket como antes', async () => {
  const odoo = odooFalso({ partner: CLIENTA });
  const r = await manejarEntrante({ cfg: cfg({ filterCourtesy: false }), odoo, teamId: 2, log }, TEXTO('gracias'));
  assert.equal(r.accion, 'creado');
});

test('mensaje del equipo (usuario interno de Odoo): sin ticket', async () => {
  const odoo = odooFalso({ partner: { id: 3, name: 'Alguien del equipo', email: 'x@example.com', partner_share: false } });
  const r = await manejarEntrante({ cfg: cfg(), odoo, teamId: 2, log }, MSG);
  assert.equal(r.accion, 'interno');
  assert.deepEqual(odoo.escrituras(), []);
});

test('contacto con la etiqueta de exclusión: sin ticket', async () => {
  const odoo = odooFalso({ partner: { ...CLIENTA, category_id: [5, 9] } });
  const r = await manejarEntrante({ cfg: cfg({ noTicketTagId: 9, noTicketTag: 'Sin tickets WhatsApp' }), odoo, teamId: 2, log }, MSG);
  assert.equal(r.accion, 'etiqueta');
  assert.deepEqual(odoo.escrituras(), []);
  const otra = odooFalso({ partner: { ...CLIENTA, category_id: [5] } });
  const r2 = await manejarEntrante({ cfg: cfg({ noTicketTagId: 9 }), odoo: otra, teamId: 2, log }, MSG);
  assert.equal(r2.accion, 'creado');
});

// ---------- Números que no están en Contactos -> leads ----------

const LEAD = { teamId: null, stageId: 11, tagIds: [33], userId: 2 };
const AVISO = { responsable: 3, seguidores: [12] };
const cfgLead = (extra = {}) => cfg({ unknownToLead: true, leadClosedStages: ['Cancelado', 'Perdido'], ...extra });
const DESCONOCIDO = (body, extra = {}) => ({ fromNumber: '56955554444', body, type: 'chat', ...extra });

test('número desconocido con una consulta: crea un lead a cargo del responsable y con seguidores', async () => {
  const odoo = odooFalso();
  const r = await manejarEntrante(
    { cfg: cfgLead(), odoo, teamId: 2, lead: LEAD, aviso: AVISO, log },
    DESCONOCIDO('Hola, ¿cuánto cuesta el plan Premium?', { profileName: 'Vale' }),
  );
  assert.deepEqual(r, { accion: 'lead_creado', leadId: 501 });
  const esc = odoo.escrituras();
  assert.deepEqual(esc.map(([n]) => n), ['crearLead', 'seguir', 'notaEnLead']);
  const vals = esc[0][1];
  assert.equal(vals.name, 'WhatsApp: Vale');
  assert.equal(vals.contactName, 'Vale');
  assert.equal(vals.phone, '+56955554444');
  assert.deepEqual([vals.teamId, vals.stageId, vals.userId, vals.tagIds], [null, 11, 2, [33]]);
  assert.match(vals.description, /cuánto cuesta el plan Premium/);
  assert.deepEqual(esc[1].slice(1), ['crm.lead', 501, [12]]);
  assert.equal(esc[2][1], 501);
  assert.match(esc[2][2], /No está en Contactos/);
  assert.deepEqual(esc[2][3], [3, 12]);
  assert.deepEqual(odoo.llamadas.find(([n]) => n === 'leadAbiertoPorTelefono').slice(1), ['56955554444', ['Cancelado', 'Perdido']]);
});

test('el nombre guardado en la agenda va antes que el de perfil; sin nombres, el número', async () => {
  const odoo = odooFalso();
  await manejarEntrante({ cfg: cfgLead(), odoo, teamId: 2, lead: LEAD, aviso: AVISO, log },
    DESCONOCIDO('quiero info', { contactName: 'Vale Rojas (feria)', profileName: 'Vale' }));
  assert.equal(odoo.escrituras()[0][1].name, 'WhatsApp: Vale Rojas (feria)');
  const odoo2 = odooFalso();
  await manejarEntrante({ cfg: cfgLead(), odoo: odoo2, teamId: 2, lead: LEAD, aviso: AVISO, log }, DESCONOCIDO('quiero info'));
  assert.equal(odoo2.escrituras()[0][1].name, 'WhatsApp: +56955554444');
  assert.equal(odoo2.escrituras()[0][1].contactName, null);
});

test('número desconocido con lead abierto: el mensaje se agrega a ese lead', async () => {
  const odoo = odooFalso({ leadAbierto: 77 });
  const r = await manejarEntrante({ cfg: cfgLead(), odoo, teamId: 2, lead: LEAD, aviso: AVISO, log }, DESCONOCIDO('¿Despachan a Viña?'));
  assert.deepEqual(r, { accion: 'lead_agregado', leadId: 77 });
  const esc = odoo.escrituras();
  assert.deepEqual(esc.map(([n, id]) => [n, id]), [['notaEnLead', 77]]);
  assert.match(esc[0][2], /Despachan a Viña/);
  assert.deepEqual(esc[0][3], [3, 12]);
});

test('saludo de un número desconocido: crea el lead; con GREETING_TO_LEAD=false no', async () => {
  const odoo = odooFalso();
  const r = await manejarEntrante({ cfg: cfgLead(), odoo, teamId: 2, lead: LEAD, aviso: AVISO, log }, DESCONOCIDO('Hola, buenas tardes'));
  assert.equal(r.accion, 'lead_creado');
  const [[, vals]] = odoo.escrituras().filter(([n]) => n === 'crearLead');
  assert.match(vals.description, /Hola, buenas tardes/);

  const apagado = odooFalso();
  const r2 = await manejarEntrante(
    { cfg: cfgLead({ greetingToLead: false }), odoo: apagado, teamId: 2, lead: LEAD, aviso: AVISO, log }, DESCONOCIDO('Hola!'),
  );
  assert.equal(r2.accion, 'cortesia');
  assert.deepEqual(apagado.escrituras(), []);
});

test('saludo de una clienta registrada sin ticket abierto: no abre ticket', async () => {
  const odoo = odooFalso({ partner: CLIENTA });
  const r = await manejarEntrante({ cfg: cfg(), odoo, teamId: 2, log }, TEXTO('Hola, buenas tardes'));
  assert.equal(r.accion, 'cortesia');
  assert.deepEqual(odoo.escrituras(), []);
});

test('cortesía de un número desconocido: sin lead; con lead abierto se agrega; el sticker nunca', async () => {
  const sin = odooFalso();
  assert.equal((await manejarEntrante({ cfg: cfgLead(), odoo: sin, teamId: 2, lead: LEAD, aviso: AVISO, log }, DESCONOCIDO('Gracias!'))).accion, 'cortesia');
  assert.deepEqual(sin.escrituras(), []);
  const con = odooFalso({ leadAbierto: 77 });
  assert.equal((await manejarEntrante({ cfg: cfgLead(), odoo: con, teamId: 2, lead: LEAD, aviso: AVISO, log }, DESCONOCIDO('gracias'))).accion, 'lead_agregado');
  const sticker = odooFalso({ leadAbierto: 77 });
  const r = await manejarEntrante({ cfg: cfgLead(), odoo: sticker, teamId: 2, lead: LEAD, aviso: AVISO, log }, DESCONOCIDO('', { type: 'sticker' }));
  assert.equal(r.accion, 'cortesia');
  assert.deepEqual(sticker.escrituras(), []);
});

test('posible clienta por el nombre guardado: el lead se crea y la nota la sugiere', async () => {
  const odoo = odooFalso();
  await manejarEntrante({ cfg: cfgLead(), odoo, teamId: 2, lead: LEAD, aviso: AVISO, directorio, log },
    DESCONOCIDO('necesito cambiar la talla', { contactName: 'Camila Torres' }));
  const esc = odoo.escrituras();
  assert.deepEqual(esc.map(([n]) => n), ['crearLead', 'seguir', 'notaEnLead']);
  assert.match(esc[2][2], /podría ser: Camila Andrea Torres Pérez \(#1\)/);
});

test('leads en DRY_RUN o con UNKNOWN_TO_LEAD apagado: no escribe nada', async () => {
  const seco = odooFalso();
  const r = await manejarEntrante({ cfg: cfgLead({ dryRun: true }), odoo: seco, teamId: 2, lead: LEAD, aviso: AVISO, log }, DESCONOCIDO('quiero info'));
  assert.equal(r.accion, 'crear_lead');
  assert.deepEqual(seco.escrituras(), []);
  const off = odooFalso();
  const r2 = await manejarEntrante({ cfg: cfgLead({ unknownToLead: false }), odoo: off, teamId: 2, lead: LEAD, aviso: AVISO, log }, DESCONOCIDO('quiero info'));
  assert.equal(r2.accion, 'omitido');
  assert.deepEqual(off.escrituras(), []);
});

test('ticket nuevo con responsable y seguidores: los deja siguiendo y avisa al responsable', async () => {
  const odoo = odooFalso({ partner: { id: 40, name: 'Clienta Uno', email: 'c1@example.com', partner_share: true } });
  await manejarEntrante({ cfg: cfg(), odoo, teamId: 2, aviso: { responsable: 3, seguidores: [12] }, log }, MSG);
  const esc = odoo.escrituras();
  assert.deepEqual(esc.map(([n]) => n), ['createTicket', 'seguir', 'postNotaInterna']);
  assert.deepEqual(esc[1].slice(1, 2), ['helpdesk.ticket']);
  assert.deepEqual(esc[1][3], [12]);
  assert.match(esc[2][2], /Ticket nuevo desde WhatsApp/);
  assert.deepEqual(esc[2][3], [3]);
});
