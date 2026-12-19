// Orden de los mensajes entrantes y reintentos cuando Odoo no responde.
// Correr: npm test

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { crearCola, conReintentos } from '../src/cola.js';
import { manejarEntrante } from '../src/bridge.js';
import { Odoo } from '../src/odoo.js';

const dormir = (ms) => new Promise((r) => setTimeout(r, ms));
const transitorio = (m = 'Odoo respondió HTTP 503') => Object.assign(new Error(m), { transitorio: true });

// Odoo falso con estado y demoras de red: un lead creado aparece en la búsqueda siguiente.
function odooConEstado({ fallarSeguirUnaVez = false } = {}) {
  const leads = [];
  const escrito = [];
  let fallo = fallarSeguirUnaVez;
  return {
    escrito,
    leads,
    async partnerByPhone() { await dormir(5); return null; },
    async leadAbiertoPorTelefono() { await dormir(5); return leads.length ? leads[0] : null; },
    async crearLead() { await dormir(10); const id = 900 + leads.length; leads.push(id); escrito.push(['crearLead', id]); return id; },
    async seguir(model, id) {
      await dormir(2);
      if (fallo) { fallo = false; throw transitorio(); }
      escrito.push(['seguir', id]);
    },
    async notaEnLead(id) { await dormir(5); escrito.push(['notaEnLead', id]); },
  };
}

const ctx = (odoo) => ({
  cfg: { dryRun: false, unknownToLead: true, leadClosedStages: ['Cancelado', 'Perdido'] },
  odoo,
  teamId: 2,
  lead: { teamId: null, stageId: 11, userId: 2, tagIds: [] },
  aviso: { responsable: 10, seguidores: [12] },
  log: () => {},
});
const M1 = { fromNumber: '56900000001', body: 'Quiero información de los planes', type: 'chat', profileName: 'Prospecto' };
const M2 = { ...M1, body: '¿Cuánto cuesta el plan Premium?' };

test('cola: de a una y en el orden de llegada, aunque la primera tarde más; un error no la corta', async () => {
  const encolar = crearCola();
  const orden = [];
  let activas = 0;
  let maxActivas = 0;
  const tarea = (n, ms, falla = false) => async () => {
    activas += 1;
    maxActivas = Math.max(maxActivas, activas);
    await dormir(ms);
    orden.push(n);
    activas -= 1;
    if (falla) throw new Error('falla');
    return n;
  };
  const r = await Promise.allSettled([encolar(tarea(1, 20)), encolar(tarea(2, 0, true)), encolar(tarea(3, 1))]);
  assert.deepEqual(orden, [1, 2, 3]);
  assert.equal(maxActivas, 1);
  assert.deepEqual(r.map((x) => x.status), ['fulfilled', 'rejected', 'fulfilled']);
});

test('dos mensajes seguidos de un número desconocido, por la cola: un solo lead y el segundo como nota', async () => {
  const odoo = odooConEstado();
  const encolar = crearCola();
  await Promise.all([
    encolar(() => manejarEntrante(ctx(odoo), M1)),
    encolar(() => manejarEntrante(ctx(odoo), M2)),
  ]);
  assert.deepEqual(odoo.leads, [900]);
  assert.deepEqual(odoo.escrito, [['crearLead', 900], ['seguir', 900], ['notaEnLead', 900], ['notaEnLead', 900]]);
});

test('reintentos: un error transitorio se reintenta con las esperas indicadas', async () => {
  const esperas = [];
  const avisos = [];
  let llamadas = 0;
  const r = await conReintentos(async () => {
    llamadas += 1;
    if (llamadas < 3) throw transitorio();
    return 'ok';
  }, { que: 'Mensaje de +56900000001', esperasMs: [10, 20, 30], esperar: async (ms) => esperas.push(ms), log: (m) => avisos.push(m) });
  assert.equal(r, 'ok');
  assert.equal(llamadas, 3);
  assert.deepEqual(esperas, [10, 20]);
  assert.match(avisos[0], /Mensaje de \+56900000001: Odoo no responde \(Odoo respondió HTTP 503\); reintento 1\/3/);
});

test('reintentos: un error que no es transitorio sale de inmediato; al agotar las esperas sale el último', async () => {
  let llamadas = 0;
  await assert.rejects(conReintentos(async () => {
    llamadas += 1;
    throw new Error('Odoo RPC: Acceso denegado');
  }, { esperasMs: [10], esperar: async () => {}, log: () => {} }), /Acceso denegado/);
  assert.equal(llamadas, 1);

  llamadas = 0;
  await assert.rejects(conReintentos(async () => {
    llamadas += 1;
    throw transitorio();
  }, { esperasMs: [1, 1], esperar: async () => {}, log: () => {} }), /HTTP 503/);
  assert.equal(llamadas, 3);
});

test('reintento después de crear el lead: el mensaje se agrega a ese lead, sin duplicarlo', async () => {
  const odoo = odooConEstado({ fallarSeguirUnaVez: true });
  const r = await conReintentos(() => manejarEntrante(ctx(odoo), M1), { esperasMs: [1], esperar: async () => {}, log: () => {} });
  assert.equal(r.accion, 'lead_agregado');
  assert.deepEqual(odoo.leads, [900]);
  assert.deepEqual(odoo.escrito, [['crearLead', 900], ['notaEnLead', 900]]);
});

test('cliente de Odoo: caída, red y mantención son transitorios; los errores de Odoo no', async (t) => {
  const original = globalThis.fetch;
  t.after(() => { globalThis.fetch = original; });
  const odoo = new Odoo({ url: 'https://odoo.example.com', db: 'db', login: 'x', apiKey: 'k' });
  const responder = (status, cuerpo) => async () => new Response(cuerpo, { status });

  globalThis.fetch = responder(503, '<html>Mantención</html>');
  await assert.rejects(odoo.execute('res.partner', 'search', [[]]), (e) => e.transitorio === true && /HTTP 503/.test(e.message));

  globalThis.fetch = async () => { throw Object.assign(new TypeError('fetch failed'), { cause: { code: 'ECONNREFUSED' } }); };
  await assert.rejects(odoo.execute('res.partner', 'search', [[]]), (e) => e.transitorio === true && /ECONNREFUSED/.test(e.message));

  globalThis.fetch = async () => { throw Object.assign(new Error('timeout'), { name: 'TimeoutError' }); };
  await assert.rejects(odoo.execute('res.partner', 'search', [[]]), (e) => e.transitorio === true && /sin respuesta en 60 s/.test(e.message));

  globalThis.fetch = responder(200, '<html>Mantención</html>');
  await assert.rejects(odoo.execute('res.partner', 'search', [[]]), (e) => e.transitorio === true);

  globalThis.fetch = responder(404, 'no existe');
  await assert.rejects(odoo.execute('res.partner', 'search', [[]]), (e) => !e.transitorio && /HTTP 404/.test(e.message));

  globalThis.fetch = responder(200, JSON.stringify({ jsonrpc: '2.0', id: 1, error: { message: 'Odoo Server Error', data: { message: 'Acceso denegado' } } }));
  await assert.rejects(odoo.execute('res.partner', 'search', [[]]), (e) => !e.transitorio && /Acceso denegado/.test(e.message));

  globalThis.fetch = responder(200, JSON.stringify({ jsonrpc: '2.0', id: 1, result: [1, 2] }));
  assert.deepEqual(await odoo.execute('res.partner', 'search', [[]]), [1, 2]);
});
