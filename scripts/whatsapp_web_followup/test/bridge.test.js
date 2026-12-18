// Pruebas de la lógica del puente con un Odoo falso (sin WhatsApp ni red).
// Correr: npm test

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { esChatPersonal, telefonoDeRemitente } from '../src/ids.js';
import { manejarEntrante, avisarLeads } from '../src/bridge.js';
import { cuerpoTicket } from '../src/messages.js';

const ESCRITURAS = new Set(['createTicket', 'postMensajeCliente', 'postNotaInterna', 'avisarEnLead', 'marcarAvisado']);

function odooFalso({ partner = null, abierto = null, leads = [] } = {}) {
  const llamadas = [];
  const reg = (...a) => llamadas.push(a);
  return {
    llamadas,
    escrituras: () => llamadas.filter(([n]) => ESCRITURAS.has(n)),
    async partnerByPhone(d) { reg('partnerByPhone', d); return partner; },
    async ticketAbiertoDeCliente(id) { reg('ticketAbiertoDeCliente', id); return abierto; },
    async createTicket(v) { reg('createTicket', v); return [501]; },
    async postMensajeCliente(t, p, b) { reg('postMensajeCliente', t, p, b); },
    async postNotaInterna(t, b) { reg('postNotaInterna', t, b); },
    async tagId(n, crear) { reg('tagId', n, crear); return crear ? 7 : null; },
    async leadsNuevosSinAvisar(s, t, l, d) { reg('leadsNuevosSinAvisar', s, t, l, d); return leads; },
    async avisarEnLead(id, p, b) { reg('avisarEnLead', id, p, b); },
    async marcarAvisado(ids, t) { reg('marcarAvisado', ids, t); },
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
  const r = await avisarLeads({ cfg: cfg(), odoo, alertPartnerId: null, log });
  assert.equal(r.avisados, 0);
  assert.deepEqual(odoo.llamadas, []);
});

test('aviso de leads: una nota por lead y etiqueta de ya avisado', async () => {
  const odoo = odooFalso({ leads: [{ id: 1 }, { id: 2 }] });
  const r = await avisarLeads({ cfg: cfg(), odoo, alertPartnerId: 9, log });
  assert.equal(r.avisados, 2);
  assert.deepEqual(odoo.escrituras().map((c) => c.slice(0, 3)), [
    ['avisarEnLead', 1, 9], ['avisarEnLead', 2, 9], ['marcarAvisado', [1, 2], 7],
  ]);
  const [, stage, , limite, dias] = odoo.llamadas.find(([n]) => n === 'leadsNuevosSinAvisar');
  assert.equal(stage, 'Suscripción sin Pago');
  assert.equal(limite, 100);
  assert.equal(dias, 3);
});

test('aviso de leads en DRY_RUN: no crea la etiqueta ni escribe', async () => {
  const odoo = odooFalso({ leads: [{ id: 1 }, { id: 2 }] });
  const r = await avisarLeads({ cfg: cfg({ dryRun: true }), odoo, alertPartnerId: 9, log });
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
