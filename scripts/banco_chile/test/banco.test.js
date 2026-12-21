// Prueba del panel del Banco de Chile (oulalab-banco.user.js) en un Chrome sin ventana, contra
// páginas SIMULADAS de movimientos y un Odoo falso con la API JSON-2 (panel_*). La API de
// userscripts (GM.*) se simula. Datos ficticios.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { after, before, test } from 'node:test';

import { chromium } from 'playwright';

const CHROME = process.env.CHROME_PATH
  || ['/usr/bin/google-chrome', '/usr/bin/google-chrome-stable', '/usr/bin/chromium'].find((p) => fs.existsSync(p));
const fuente = fs.readFileSync(new URL('../oulalab-banco.user.js', import.meta.url), 'utf8');
const ODOO = 'https://odoo.prueba';
const CLAVE = 'clave-de-prueba';

const FILAS = [
  ['18/12/2026', 'TRANSFERENCIA A TERCERO PRUEBA', 'Internet', '1230500', '$ 150.000', '', '$ 2.350.000'],
  ['17/12/2026', 'ABONO MERCADO PAGO PRUEBA', 'Internet', '1230499', '', '$ 500.000', '$ 2.500.000'],
  ['16/12/2026', 'PAGO PROVEEDOR PRUEBA', 'Internet', '1230498', '$ 1.000.000', '', '$ 2.000.000'],
  ['16/12/2026', 'COMISION MANTENCION', 'Sucursal', '0', '$ 5.000', '', '$ 3.000.000'],
  ['', 'Saldo inicial', '', '', '', '', '$ 3.005.000'],
];
const ENCABEZADOS = ['Fecha', 'Descripción', 'Canal o Sucursal', 'N° Documento', 'Cargos (CLP)', 'Abonos (CLP)', 'Saldo (CLP)'];

const cabecera = (cuenta, moneda = 'CLP') => `
  <header><h1>Movimientos de cuentas</h1>
  <div class="selector"><span>Cuenta Corriente</span> <span>${cuenta}</span> <span>${moneda}</span></div></header>
  <button id="transferir" onclick="window.__clicBanco = true">Transferir</button>`;

function tablaHtml(filas = FILAS) {
  return `<table class="mat-mdc-table"><thead><tr>${ENCABEZADOS.map((e) => `<th>${e}</th>`).join('')}</tr></thead>
    <tbody>${filas.map((f) => `<tr>${f.map((c) => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
}

function grilla(filas = FILAS) {
  return `<mat-table role="table"><mat-header-row role="row">${ENCABEZADOS.map((e) => `<mat-header-cell role="columnheader">${e}</mat-header-cell>`).join('')}</mat-header-row>
    ${filas.map((f) => `<mat-row role="row">${f.map((c) => `<mat-cell role="cell">${c}</mat-cell>`).join('')}</mat-row>`).join('')}</mat-table>`;
}

const PAGINAS = {
  tabla: `${cabecera('00-123-45678-09')}${tablaHtml()}`,
  grilla: `${cabecera('00-123-45678-09')}${grilla()}`,
  usd: `${cabecera('05-123-45678-09', 'USD')}${tablaHtml([
    ['18/12/2026', 'COMPRA DIVISAS PRUEBA', 'Internet', '55', '', 'US$ 1.234,56', 'US$ 2.000,00'],
  ])}`,
  iframe: `${cabecera('00-123-45678-09')}<iframe id="marco" srcdoc="${tablaHtml().replace(/"/g, '&quot;')}"></iframe>`,
  vacia: `${cabecera('00-123-45678-09')}<p>Selecciona una cuenta</p>`,
};

function odooFalso() {
  const llamadas = [];
  const estado = { respuesta: null };
  const ok = (cuerpo) => ({ status: 200, responseText: JSON.stringify(cuerpo) });
  return {
    llamadas,
    estado,
    responder({ url, headers, data }) {
      if (!url.startsWith(`${ODOO}/json/2/oulalab.banco.panel/`)) return { status: 0, responseText: '' };
      const metodo = url.split('/').pop();
      const params = data ? JSON.parse(data) : {};
      llamadas.push({ metodo, params });
      if (headers.Authorization !== `bearer ${CLAVE}`) {
        return { status: 401, responseText: JSON.stringify({ message: 'Invalid apikey' }) };
      }
      if (metodo === 'panel_importar') {
        return ok(estado.respuesta || {
          ok: true, diario: 'Banco de Chile', nuevos: params.movimientos.length - 1, repetidos: 1, errores: [],
          desde: '2026-12-16', hasta: '2026-12-18', fecha_saldo: '2026-12-18', saldo_banco: 2350000,
          saldo_odoo: 2350000, calza: true, mensaje: '',
        });
      }
      if (metodo === 'panel_diagnostico') return ok(true);
      return { status: 404, responseText: '' };
    },
  };
}

let browser;
before(async () => { browser = await chromium.launch({ executablePath: CHROME, headless: true }); });
after(async () => { if (browser) await browser.close(); });

async function abrir(pagina, { configurado = true, clave = CLAVE } = {}) {
  const odoo = odooFalso();
  const valores = new Map(configurado ? [['odoo_url', ODOO], ['odoo_api_key', clave], ['odoo_db', '']] : []);
  const ctx = await browser.newContext({ locale: 'es-CL', timezoneId: 'America/Santiago' });
  ctx.setDefaultTimeout(15000);
  await ctx.route('https://portalempresas.bancochile.cl/**', (r) => r.fulfill({
    contentType: 'text/html; charset=utf-8', body: `<!doctype html><html><body>${PAGINAS[pagina]}</body></html>`,
  }));
  await ctx.exposeFunction('__gm', (op, a, b) => {
    if (op === 'get') return valores.has(a) ? valores.get(a) : b;
    if (op === 'set') { valores.set(a, b); return null; }
    if (op === 'del') { valores.delete(a); return null; }
    return odoo.responder(a);
  });
  await ctx.addInitScript({
    content: `window.__PRUEBA_BANCO = true;
      window.GM = {
        getValue: (k, d) => window.__gm('get', k, d), setValue: (k, v) => window.__gm('set', k, v),
        deleteValue: (k) => window.__gm('del', k),
        xmlHttpRequest: (d) => window.__gm('xhr', { method: d.method, url: d.url, headers: d.headers, data: d.data }),
      };
      if (window.top === window) window.addEventListener('load', function () { setTimeout(function () {\n${fuente}\n}, 30); });`,
  });
  const page = await ctx.newPage();
  await page.goto('https://portalempresas.bancochile.cl/mibancochile-web/front/empresa/index.html#/movimientos-cuentas/movimientos');
  const panel = page.locator('#oulalab-banco');
  await panel.waitFor({ state: 'attached' });
  return { ctx, page, odoo, valores, panel };
}

const textoPanel = (page) => page.evaluate(() => document.getElementById('oulalab-banco').shadowRoot.textContent.replace(/\s+/g, ' '));
const clicPanel = (page, accion) => page.evaluate((a) => document.getElementById('oulalab-banco').shadowRoot.querySelector(`[data-accion="${a}"]`).click(), accion);
async function esperarTexto(page, re) {
  for (let i = 0; i < 40; i += 1) {
    const t = await textoPanel(page);
    if (re.test(t)) return t;
    await page.waitForTimeout(150);
  }
  return assert.fail(`el panel no mostró ${re}: «${await textoPanel(page)}»`);
}

test('fechas y montos chilenos', { skip: !CHROME && 'no hay Chrome' }, async () => {
  const { ctx, page } = await abrir('vacia');
  const r = await page.evaluate(() => {
    const b = window.__oulalabBanco;
    const enero = new Date(2027, 0, 5);
    return [b.fechaISO('18/12/2026'), b.fechaISO('18-12-26'), b.fechaISO('18 dic 2026'), b.fechaISO('18/12', enero),
      b.fechaISO('31/02/2026'), b.fechaISO('Saldo'), b.monto('$ 1.234.567'), b.monto('1.234,56'), b.monto('1,234.56'),
      b.monto('(1.000)'), b.monto('-'), b.monto(''), b.monto('US$ 12.50'), b.monto('abc')];
  });
  assert.deepEqual(r.slice(0, 6), ['2026-12-18', '2026-12-18', '2026-12-18', '2026-12-18', '', '']);
  assert.deepEqual(r.slice(6, 13), [1234567, 1234.56, 1234.56, -1000, 0, 0, 12.5]);
  assert.ok(Number.isNaN(r[13]));
  await ctx.close();
});

test('lee la tabla HTML y manda a Odoo solo lo leído, sin tocar el banco', { skip: !CHROME && 'no hay Chrome' }, async () => {
  const { ctx, page, odoo } = await abrir('tabla');
  await esperarTexto(page, /Cuenta 00-123-45678-09 \(CLP\) · 4 movimiento\(s\) del 16-12 al 18-12/);
  await clicPanel(page, 'enviar');
  const t = await esperarTexto(page, /3 nuevo\(s\), 1 ya estaban/);
  assert.match(t, /igual al del banco \(\$ 2\.350\.000\)/);
  const { params } = odoo.llamadas.find((l) => l.metodo === 'panel_importar');
  assert.equal(params.cuenta, '00-123-45678-09');
  assert.equal(params.moneda, 'CLP');
  assert.deepEqual(params.movimientos[0], {
    fecha: '2026-12-18', descripcion: 'TRANSFERENCIA A TERCERO PRUEBA', documento: '1230500', cargo: 150000, abono: 0, saldo: 2350000,
  });
  assert.deepEqual(params.movimientos.map((m) => [m.fecha, m.cargo, m.abono]), [
    ['2026-12-18', 150000, 0], ['2026-12-17', 0, 500000], ['2026-12-16', 1000000, 0], ['2026-12-16', 5000, 0]]);
  assert.equal(await page.evaluate(() => Boolean(window.__clicBanco)), false);
  await ctx.close();
});

test('lee una grilla con roles (Angular) y una tabla dentro de un iframe', { skip: !CHROME && 'no hay Chrome' }, async () => {
  for (const pagina of ['grilla', 'iframe']) {
    const { ctx, page } = await abrir(pagina);
    await esperarTexto(page, /4 movimiento\(s\) del 16-12 al 18-12/);
    await ctx.close();
  }
});

test('cuenta en dólares con decimales', { skip: !CHROME && 'no hay Chrome' }, async () => {
  const { ctx, page, odoo } = await abrir('usd');
  await esperarTexto(page, /Cuenta 05-123-45678-09 \(USD\) · 1 movimiento/);
  odoo.estado.respuesta = {
    ok: true, diario: 'Banco de Chile USD', nuevos: 1, repetidos: 0, errores: [], fecha_saldo: '2026-12-18',
    saldo_banco: 2000, saldo_odoo: 1500, calza: false, mensaje: '',
  };
  await clicPanel(page, 'enviar');
  const t = await esperarTexto(page, /diferencia/);
  assert.match(t, /banco US\$ 2\.000,00, Odoo US\$ 1\.500,00/);
  const { params } = odoo.llamadas.find((l) => l.metodo === 'panel_importar');
  assert.equal(params.moneda, 'USD');
  assert.equal(params.movimientos[0].abono, 1234.56);
  await ctx.close();
});

test('sin conexión pide la configuración y valida la dirección', { skip: !CHROME && 'no hay Chrome' }, async () => {
  const { ctx, page, valores } = await abrir('tabla', { configurado: false });
  await esperarTexto(page, /Conecta el panel con Odoo/);
  const sr = (sel) => `document.getElementById('oulalab-banco').shadowRoot.querySelector('${sel}')`;
  await page.evaluate(`${sr('[data-campo=url]')}.value = 'http://inseguro.prueba'`);
  await clicPanel(page, 'guardar');
  await esperarTexto(page, /debe ser https/);
  await page.evaluate(`${sr('[data-campo=url]')}.value = '${ODOO}/'`);
  await page.evaluate(`${sr('[data-campo=apiKey]')}.value = '${CLAVE}'`);
  await clicPanel(page, 'guardar');
  await esperarTexto(page, /4 movimiento/);
  assert.equal(valores.get('odoo_url'), ODOO);
  assert.equal(valores.get('odoo_api_key'), CLAVE);
  await ctx.close();
});

test('API Key rechazada: lo explica', { skip: !CHROME && 'no hay Chrome' }, async () => {
  const { ctx, page } = await abrir('tabla', { clave: 'otra' });
  await esperarTexto(page, /4 movimiento/);
  await clicPanel(page, 'enviar');
  await esperarTexto(page, /no aceptó la API Key/);
  await ctx.close();
});

test('el diagnóstico va sin montos ni glosas', { skip: !CHROME && 'no hay Chrome' }, async () => {
  const { ctx, page, odoo } = await abrir('tabla');
  await esperarTexto(page, /4 movimiento/);
  await clicPanel(page, 'diagnostico');
  await esperarTexto(page, /Diagnóstico enviado a Odoo/);
  const { params } = odoo.llamadas.find((l) => l.metodo === 'panel_diagnostico');
  const json = JSON.stringify(params);
  for (const prohibido of ['TRANSFERENCIA', '150.000', '2.350.000', '1230500', '00-123-45678-09']) {
    assert.ok(!json.includes(prohibido), `el diagnóstico trae «${prohibido}»`);
  }
  assert.deepEqual(params.datos.tablas[0].columnas.sort(), ['abono', 'cargo', 'descripcion', 'documento', 'fecha', 'saldo']);
  await ctx.close();
});
