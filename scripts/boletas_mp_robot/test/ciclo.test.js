import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';

import { ejecutarCiclo, enviarResultado, procesarTarea, reenviarPendientes } from '../src/ciclo.js';

const datos = {
  origen: 'OULAPLAN-202612-09001', fecha: '2026-12-18', periodo_inicio: '2026-12-18',
  receptor: { rut: '11111111-1', nombre: 'ANA PRUEBA', direccion: 'Calle 1', comuna: 'LAS CONDES', email: '' },
  lineas: [{ codigo: '202605PREMIUM', detalle: '1 mes 18122026 hasta 17012027', descripcion: '', cantidad: 1, precio: 149000, descuento: 0, descuento_pct: 0, subtotal: 149000 }],
  referencia: { tipo: '803', nombre: 'CONTRATO', folio: 'OULAPLAN202612', codigo: '09001' },
  total: 149000,
};
const tarea = { id: 7, origen: datos.origen, datos };
const emisor = { email: 'facturas@ejemplo.cl', telefono: '', giro: 'ALQUILER' };

function cfgPrueba() {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), 'robot-'));
  return { dirBase: base, bandejaDir: path.join(base, 'pendientes'), timeoutMs: 1000 };
}

function odooFalso({ tomar = true, plan = {}, fallaResultado = 0 } = {}) {
  const llamadas = [];
  let fallas = fallaResultado;
  return {
    llamadas,
    async robotCiclo() { llamadas.push(['ciclo']); return { modo: 'ensayo', reconocer: false, chequear_sesion: false, emisor, tareas: [], ...plan }; },
    async robotEstado(estado, mensaje) { llamadas.push(['estado', estado, mensaje]); return true; },
    async robotTomar(id, modo) { llamadas.push(['tomar', id, modo]); return tomar; },
    async robotResultado(id, resultado) {
      if (fallas > 0) {
        fallas -= 1;
        const e = new Error('sin conexión con Odoo');
        e.transitorio = true;
        throw e;
      }
      llamadas.push(['resultado', id, resultado]);
      return true;
    },
    async robotReconocimiento(archivos, mensaje) { llamadas.push(['reconocimiento', archivos.length, mensaje]); return [1]; },
  };
}

const paginaFalsa = { screenshot: async () => Buffer.from('jpg') };

function portalFalso(opciones = {}) {
  const pasos = [];
  return {
    pasos,
    async buscarEnReportes(_page, _cfg, filtro) {
      pasos.push(['reportes', filtro.folio ? 'folio' : 'duplicados']);
      if (filtro.folio) return opciones.confirmacion || [{ folio: String(filtro.folio), rut: '11111111-1', fecha: '20/12/2026', tipo: '39', total: 149000 }];
      return opciones.duplicados || [];
    },
    async llenar(_page, d, e) {
      pasos.push(['llenar', d.origen, e.email]);
      if (opciones.fallaLlenar) throw new Error('No encontré "Rut" en el portal.');
    },
    async previsualizar() { pasos.push(['vista']); return { verificada: true, faltan: [] }; },
    async cerrarVista() { pasos.push(['cerrar']); },
    async emitir(_page, _cfg, marca) {
      pasos.push(['emitir']);
      marca.presionado = true;
      if (opciones.fallaEmitir) throw new Error('se cayó la página');
      return { folio: opciones.folio ?? '17046', texto: '' };
    },
    async cerrarAvisos() {},
  };
}

const resultado = (odoo) => odoo.llamadas.filter((l) => l[0] === 'resultado').map((l) => l[2]);

test('ensayo: llena y previsualiza, nunca emite', async () => {
  const odoo = odooFalso();
  const portal = portalFalso();
  const r = await procesarTarea({ odoo, page: paginaFalsa, tarea, plan: { modo: 'ensayo', emisor }, cfg: cfgPrueba(), log() {}, portal });
  assert.equal(r, 'ensayada');
  assert.deepEqual(portal.pasos.map((p) => p[0]), ['reportes', 'llenar', 'vista', 'cerrar']);
  const [res] = resultado(odoo);
  assert.equal(res.estado, 'ensayada');
  assert.equal(res.capturas.length, 1);
  assert.match(res.mensaje, /No se emitió/);
});

test('emitir: folio confirmado en Reportes vuelve a Odoo con la fecha', async () => {
  const odoo = odooFalso();
  const portal = portalFalso();
  const r = await procesarTarea({ odoo, page: paginaFalsa, tarea, plan: { modo: 'emitir', emisor }, cfg: cfgPrueba(), log() {}, portal });
  assert.equal(r, 'emitida');
  assert.deepEqual(portal.pasos.map((p) => p[0]), ['reportes', 'llenar', 'vista', 'emitir', 'reportes']);
  const [res] = resultado(odoo);
  assert.equal(res.estado, 'emitida');
  assert.equal(res.folio, '17046');
  assert.match(res.fecha, /^\d{4}-\d{2}-\d{2}$/);
  assert.match(res.mensaje, /confirmado en Reportes/);
});

test('posible duplicado en el portal: no emite', async () => {
  const odoo = odooFalso();
  const portal = portalFalso({ duplicados: [{ folio: '17001', rut: '11111111-1', fecha: '19/12/2026', tipo: '39', total: 149000 }] });
  const r = await procesarTarea({ odoo, page: paginaFalsa, tarea, plan: { modo: 'emitir', emisor }, cfg: cfgPrueba(), log() {}, portal });
  assert.equal(r, 'revisar');
  assert.ok(!portal.pasos.some((p) => p[0] === 'emitir'));
  assert.match(resultado(odoo)[0].mensaje, /folio 17001/);
});

test('error antes de Emitir queda como error; después, como revisar', async () => {
  let odoo = odooFalso();
  let r = await procesarTarea({ odoo, page: paginaFalsa, tarea, plan: { modo: 'emitir', emisor }, cfg: cfgPrueba(), log() {}, portal: portalFalso({ fallaLlenar: true }) });
  assert.equal(r, 'error');
  assert.match(resultado(odoo)[0].mensaje, /No se emitió: No encontré "Rut"/);

  odoo = odooFalso();
  r = await procesarTarea({ odoo, page: paginaFalsa, tarea, plan: { modo: 'emitir', emisor }, cfg: cfgPrueba(), log() {}, portal: portalFalso({ fallaEmitir: true }) });
  assert.equal(r, 'revisar');
  assert.match(resultado(odoo)[0].mensaje, /después de presionar Emitir/);
});

test('sin folio legible o folio que no calza en Reportes: revisar', async () => {
  let odoo = odooFalso();
  let r = await procesarTarea({ odoo, page: paginaFalsa, tarea, plan: { modo: 'emitir', emisor }, cfg: cfgPrueba(), log() {}, portal: portalFalso({ folio: '' }) });
  assert.equal(r, 'revisar');
  odoo = odooFalso();
  r = await procesarTarea({
    odoo, page: paginaFalsa, tarea, plan: { modo: 'emitir', emisor }, cfg: cfgPrueba(), log() {},
    portal: portalFalso({ confirmacion: [{ folio: '17046', rut: '22222222-2', fecha: '20/12/2026', tipo: '39', total: 149000 }] }),
  });
  assert.equal(r, 'revisar');
  assert.match(resultado(odoo)[0].mensaje, /otro RUT/);
});

test('si Odoo ya no la entrega para emitir, no toca el portal', async () => {
  const odoo = odooFalso({ tomar: false });
  const portal = portalFalso();
  assert.equal(await procesarTarea({ odoo, page: paginaFalsa, tarea, plan: { modo: 'emitir', emisor }, cfg: cfgPrueba(), log() {}, portal }), 'omitida');
  assert.equal(portal.pasos.length, 0);
});

test('resultado que Odoo no recibe queda en disco y se reenvía', async () => {
  const cfg = cfgPrueba();
  const odoo = odooFalso({ fallaResultado: 4 }); // 3 intentos al enviar + 1 al reenviar
  const ok = await enviarResultado(odoo, cfg, 7, { estado: 'emitida', folio: '17046' }, { log() {}, esperas: [1, 1] });
  assert.equal(ok, false);
  assert.ok(fs.existsSync(path.join(cfg.bandejaDir, '7.json')));
  await assert.rejects(reenviarPendientes(odoo, cfg, () => {}), /sin conexión/);
  assert.equal(await reenviarPendientes(odoo, cfg, () => {}), 1);
  assert.equal(resultado(odoo)[0].folio, '17046');
  assert.ok(!fs.existsSync(path.join(cfg.bandejaDir, '7.json')));
});

test('ciclo: sin trabajo no abre el navegador; sesión vencida avisa a Odoo', async () => {
  let abierto = false;
  const abrir = async () => { abierto = true; return { close: async () => {} }; };
  let odoo = odooFalso();
  assert.equal((await ejecutarCiclo({ odoo, cfg: cfgPrueba(), log() {}, abrir })).estado, 'sin_trabajo');
  assert.equal(abierto, false);

  odoo = odooFalso({ plan: { modo: 'emitir', tareas: [tarea] } });
  const entrar = async () => {
    const e = new Error('Mercado Pago pide iniciar sesión.');
    e.requiereLogin = true;
    throw e;
  };
  const r = await ejecutarCiclo({ odoo, cfg: cfgPrueba(), log() {}, abrir, entrar, portal: portalFalso() });
  assert.equal(r.estado, 'login');
  assert.deepEqual(odoo.llamadas.find((l) => l[0] === 'estado').slice(0, 2), ['estado', 'login']);
  assert.ok(!odoo.llamadas.some((l) => l[0] === 'tomar'), 'sin sesión no toma ninguna boleta');
});

test('ciclo completo: sesión ok, reconocimiento y boletas', async () => {
  const odoo = odooFalso({ plan: { modo: 'ensayo', reconocer: true, tareas: [tarea, { ...tarea, id: 8 }] } });
  let cerrado = false;
  const r = await ejecutarCiclo({
    odoo, cfg: cfgPrueba(), log() {},
    abrir: async () => ({ close: async () => { cerrado = true; } }),
    entrar: async () => paginaFalsa,
    reconocer: async () => ({ archivos: [{}, {}], notas: ['OK formulario'] }),
    portal: portalFalso(),
  });
  assert.deepEqual(r, { estado: 'ok', resultados: ['ensayada', 'ensayada'] });
  assert.ok(cerrado, 'cierra el navegador');
  assert.deepEqual(odoo.llamadas.find((l) => l[0] === 'estado').slice(0, 2), ['estado', 'ok']);
  assert.deepEqual(odoo.llamadas.find((l) => l[0] === 'reconocimiento').slice(0, 2), ['reconocimiento', 2]);
});

test('ciclo: navegador ocupado (inicio de sesión en curso) no es error', async () => {
  const odoo = odooFalso({ plan: { tareas: [tarea] } });
  const abrir = async () => {
    const e = new Error('El navegador del robot está en uso por otro proceso (pid 1).');
    e.ocupado = true;
    throw e;
  };
  assert.equal((await ejecutarCiclo({ odoo, cfg: cfgPrueba(), log() {}, abrir })).estado, 'ocupado');
});
