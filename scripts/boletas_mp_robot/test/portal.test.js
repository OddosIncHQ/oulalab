// Prueba del robot contra un portal SIMULADO (test/portal_simulado/portal_vm.html) en un Chrome
// sin ventana. Comprueba la lógica (ubicar campos por etiqueta, llenar, vista previa, folio,
// Reportes y duplicados); el portal real se confirma con `npm run reconocer` y el modo ensayo.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { after, before, test } from 'node:test';

import { chromium } from 'playwright';

import { procesarTarea } from '../src/ciclo.js';
import { filaDuplicada, hoyChile, rangoDuplicados, sumarDias } from '../src/formato.js';
import * as portal from '../src/portal.js';
import { reconocer } from '../src/reconocer.js';
import { entrarAlPortal, RequiereLogin } from '../src/sesion.js';

const CHROME = process.env.CHROME_PATH
  || ['/usr/bin/google-chrome', '/usr/bin/google-chrome-stable', '/usr/bin/chromium'].find((p) => fs.existsSync(p));
const html = fs.readFileSync(new URL('./portal_simulado/portal_vm.html', import.meta.url), 'utf8');
const cfg = {
  portalUrl: 'http://portal.prueba', hubUrl: 'http://mp.prueba/hub', timeoutMs: 8000, rutEmpresa: '11.111.111-1',
};
const sinChrome = !CHROME && 'no hay Chrome en este equipo';

let browser;
before(async () => {
  if (CHROME) browser = await chromium.launch({ executablePath: CHROME, headless: true });
});
after(async () => {
  if (browser) await browser.close();
});

async function nuevaPagina({ docs = [], hub = 'ok', confirmar = false } = {}) {
  const ctx = await browser.newContext({ locale: 'es-CL', timezoneId: 'America/Santiago', viewport: { width: 1366, height: 900 } });
  ctx.setDefaultTimeout(8000);
  await ctx.route('http://portal.prueba/**', (r) => r.fulfill({ contentType: 'text/html; charset=utf-8', body: html }));
  const paginaHub = hub === 'ok'
    ? '<h2>Boletas y facturas</h2><p>Algo salió mal</p><a href="http://portal.prueba/" target="_blank">Emisión</a>'
    : '<h1>Ingresa tu RUN, e-mail o teléfono para iniciar sesión</h1>';
  await ctx.route('http://mp.prueba/**', (r) => r.fulfill({ contentType: 'text/html; charset=utf-8', body: paginaHub }));
  await ctx.addInitScript(([d, c]) => { window.DOCS = d; window.CONFIRMAR = c; }, [docs, confirmar]);
  const page = await ctx.newPage();
  await page.goto('http://portal.prueba/');
  return { ctx, page };
}

const hoy = hoyChile();
const plan = {
  origen: 'OULAPLAN-202612-09001', fecha: sumarDias(hoy, -2), periodo_inicio: sumarDias(hoy, -2),
  receptor: { rut: '11111111-1', nombre: 'ANA PRUEBA UNO', direccion: 'Calle Falsa 123', comuna: 'LAS CONDES', email: 'ana@ejemplo.cl' },
  lineas: [{ codigo: '202605PREMIUM', detalle: '1 mes 18122026 hasta 17012027', descripcion: '', cantidad: 1, precio: 149000, descuento: 0, descuento_pct: 0, subtotal: 149000 }],
  referencia: { tipo: '803', nombre: 'CONTRATO', folio: 'OULAPLAN202612', codigo: '09001' },
  total: 149000,
};
const btl = {
  origen: 'BTL-RO-20261209005', fecha: hoy, periodo_inicio: '',
  receptor: { rut: '13131313-K', nombre: 'DORA PRUEBA', direccion: 'Pasaje 5', comuna: 'VITACURA', email: '' },
  lineas: [{ codigo: 'PV26SHN-XXX-DRS-LARGO-M-00001', detalle: '1209005 Vestido Largo', descripcion: 'Arriendo vestido Largo', cantidad: 1, precio: 115000, descuento: 23000, descuento_pct: 20, subtotal: 92000 }],
  referencia: { tipo: '803', nombre: 'CONTRATO', folio: 'BTLRO2026', codigo: '1209005' },
  total: 92000,
};
const emisor = { email: 'facturas@ejemplo.cl', telefono: '912345678', giro: 'ALQUILER DE OTROS EFECTOS PERSONALES' };

test('llena la boleta del plan como en la emisión manual', { skip: sinChrome }, async () => {
  const { ctx, page } = await nuevaPagina();
  try {
    await portal.llenar(page, plan, emisor, cfg);
    const v = (id) => page.locator(`#${id}`).inputValue();
    assert.equal(await v('em_email'), 'facturas@ejemplo.cl');
    assert.equal(await v('em_tel'), '912345678');
    assert.match(await page.locator('#em_giro').evaluate((s) => s.selectedOptions[0].textContent), /^ALQUILER/);
    assert.equal(await v('r_rut'), '11111111-1');
    assert.equal(await v('r_nom'), 'ANA PRUEBA UNO');
    assert.equal(await v('r_dir'), 'Calle Falsa 123');
    assert.equal(await v('r_com'), 'LAS CONDES');
    assert.equal(await v('r_email'), 'ana@ejemplo.cl');
    assert.equal(await v('ref_tipo'), '803');
    assert.equal(await v('ref_folio'), 'OULAPLAN202612');
    assert.equal(await v('ref_cod'), '09001');
    assert.equal(await v('t_total'), '149.000');
    const fila = await page.locator('#filas tr').first().innerText();
    assert.match(fila, /202605PREMIUM/);
    const revision = await portal.previsualizar(page, plan, cfg);
    assert.deepEqual(revision, { verificada: true, faltan: [] });
    const marca = { presionado: false };
    const r = await portal.emitir(page, cfg, marca);
    assert.equal(marca.presionado, true);
    assert.equal(r.folio, '17046', 'el N° 5 de la dirección no es el folio');
  } finally {
    await ctx.close();
  }
});

test('si el portal pregunta "¿Está seguro?" después de Emitir, confirma', { skip: sinChrome }, async () => {
  const { ctx, page } = await nuevaPagina({ confirmar: true });
  try {
    await portal.llenar(page, plan, emisor, cfg);
    await portal.previsualizar(page, plan, cfg);
    const r = await portal.emitir(page, cfg, { presionado: false });
    assert.equal(r.folio, '17046');
    assert.equal(await page.evaluate(() => window.EMITIDAS.length), 1);
  } finally {
    await ctx.close();
  }
});

test('Book The Look: descripción y % de descuento en "Campos especiales"', { skip: sinChrome }, async () => {
  const { ctx, page } = await nuevaPagina();
  try {
    await portal.llenar(page, btl, emisor, cfg);
    const fila = await page.locator('#filas tr').first().innerText();
    assert.match(fila, /Arriendo vestido Largo/);
    assert.match(fila, /\t20\t/);
    assert.equal(await page.locator('#t_total').inputValue(), '92.000');
    assert.equal(await page.locator('#t_desc').inputValue(), '23.000');
  } finally {
    await ctx.close();
  }
});

test('un total distinto o un error del portal detienen al robot', { skip: sinChrome }, async () => {
  let { ctx, page } = await nuevaPagina();
  try {
    await assert.rejects(portal.llenar(page, { ...plan, total: 150000 }, emisor, cfg), /no calza con Odoo/);
  } finally {
    await ctx.close();
  }
  ({ ctx, page } = await nuevaPagina());
  try {
    await portal.llenar(page, plan, emisor, cfg);
    await page.locator('#r_nom').fill('');
    await assert.rejects(portal.previsualizar(page, plan, cfg), /Nombre Receptor es obligatorio/);
  } finally {
    await ctx.close();
  }
});

test('Reportes: busca por RUT y fechas y encuentra el duplicado', { skip: sinChrome }, async () => {
  const docs = [
    { folio: 17001, rut: '11111111-1', nombre: 'X', fecha: hoy.split('-').reverse().join('/'), tipo: '39', total: 149000 },
    { folio: 17002, rut: '22222222-2', nombre: 'X', fecha: hoy.split('-').reverse().join('/'), tipo: '39', total: 149000 },
  ];
  const { ctx, page } = await nuevaPagina({ docs });
  try {
    const rango = rangoDuplicados(plan, hoy);
    const filas = await portal.buscarEnReportes(page, cfg, { rut: plan.receptor.rut, desde: rango.desde, hasta: rango.hasta });
    assert.deepEqual(filas.map((f) => f.folio), ['17001']);
    assert.equal(filas[0].total, 149000);
    assert.equal(filaDuplicada(filas, plan, rango).folio, '17001');
  } finally {
    await ctx.close();
  }
});

test('entra al portal desde Boletas y facturas; si pide iniciar sesión, se detiene', { skip: sinChrome }, async () => {
  let { ctx } = await nuevaPagina();
  try {
    const page = await entrarAlPortal(ctx, cfg);
    assert.ok(page.url().startsWith('http://portal.prueba'));
  } finally {
    await ctx.close();
  }
  ({ ctx } = await nuevaPagina({ hub: 'login' }));
  try {
    for (const p of ctx.pages()) await p.close();
    await assert.rejects(entrarAlPortal(ctx, cfg), RequiereLogin);
  } finally {
    await ctx.close();
  }
});

test('reconocimiento: estructura y capturas sin datos de clientes', { skip: sinChrome }, async () => {
  const docs = [{ folio: 17001, rut: '11111111-1', nombre: 'NOMBRE SECRETO', fecha: hoy.split('-').reverse().join('/'), tipo: '39', total: 149000 }];
  const { ctx, page } = await nuevaPagina({ docs });
  try {
    await page.locator('#mostrar').click(); // la tabla de Reportes queda con una fila
    const { archivos, notas } = await reconocer(page, cfg);
    assert.ok(notas.every((n) => n.startsWith('OK')), notas.join('\n'));
    const nombres = archivos.map((a) => a.nombre);
    assert.ok(nombres.includes('formulario_boleta_39.json') && nombres.includes('reportes.json'));
    const reportes = Buffer.from(archivos.find((a) => a.nombre === 'reportes.json').datos, 'base64').toString();
    assert.ok(!reportes.includes('NOMBRE SECRETO'), 'no guarda filas de Reportes');
    const formulario = JSON.parse(Buffer.from(archivos.find((a) => a.nombre === 'formulario_boleta_39.json').datos, 'base64').toString());
    assert.ok(formulario.elementos.some((e) => e.texto === 'Folio Ref.'));
  } finally {
    await ctx.close();
  }
});

test('ciclo real contra el portal simulado: ensayo, emisión y luego duplicado', { skip: sinChrome }, async () => {
  const { ctx, page } = await nuevaPagina();
  const cfgCiclo = { ...cfg, bandejaDir: fs.mkdtempSync(path.join(os.tmpdir(), 'robot-')) };
  const resultados = [];
  const odoo = {
    robotTomar: async () => true,
    robotResultado: async (id, r) => { resultados.push(r); return true; },
  };
  const tarea = { id: 1, origen: plan.origen, datos: plan };
  try {
    assert.equal(await procesarTarea({ odoo, page, tarea, plan: { modo: 'ensayo', emisor }, cfg: cfgCiclo, log() {} }), 'ensayada');
    assert.equal(await page.evaluate(() => window.EMITIDAS.length), 0, 'el ensayo no emite');
    assert.equal(await procesarTarea({ odoo, page, tarea, plan: { modo: 'emitir', emisor }, cfg: cfgCiclo, log() {} }), 'emitida');
    assert.equal(resultados[1].folio, '17046');
    assert.match(resultados[1].mensaje, /confirmado en Reportes/);
    assert.equal(await procesarTarea({ odoo, page, tarea, plan: { modo: 'emitir', emisor }, cfg: cfgCiclo, log() {} }), 'revisar');
    assert.match(resultados[2].mensaje, /folio 17046/);
    assert.equal(await page.evaluate(() => window.EMITIDAS.length), 1, 'no emite dos veces');
  } finally {
    await ctx.close();
  }
});
