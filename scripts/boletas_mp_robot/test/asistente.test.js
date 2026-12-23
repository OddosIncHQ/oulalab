// Prueba del asistente del iPad (ipad/oulalab-boletas.user.js) en un Chrome sin ventana, contra el
// portal SIMULADO y un Odoo falso con la API JSON-2 (asistente_*). La API de Userscripts (GM.*) se
// simula: los valores guardados y las llamadas a Odoo pasan por Node. Datos ficticios.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { after, before, test } from 'node:test';

import { chromium } from 'playwright';

const CHROME = process.env.CHROME_PATH
  || ['/usr/bin/google-chrome', '/usr/bin/google-chrome-stable', '/usr/bin/chromium'].find((p) => fs.existsSync(p));
const sinChrome = !CHROME && 'no hay Chrome en este equipo';
const html = fs.readFileSync(new URL('./portal_simulado/portal.html', import.meta.url), 'utf8');
const fuente = fs.readFileSync(new URL('../ipad/oulalab-boletas.user.js', import.meta.url), 'utf8');
const ODOO = 'https://odoo.prueba';
const CLAVE = 'clave-de-prueba';
const EMISOR = { email: 'boletas@ejemplo.cl', telefono: '900000000', giro: 'ALQUILER DE OTROS EFECTOS PERSONALES' };

const plan = {
  id: 1, origen: 'OULAPLAN-202612-09001', cliente: 'Ana Prueba Uno', total: 149000,
  datos: {
    origen: 'OULAPLAN-202612-09001', tipo: 'plan', fecha: '2026-12-18', periodo_inicio: '2026-12-18',
    receptor: { rut: '11111111-1', nombre: 'ANA PRUEBA UNO', direccion: 'Calle Falsa 123', comuna: 'LAS CONDES', email: 'ana@ejemplo.cl' },
    lineas: [{ codigo: '202605PREMIUM', detalle: '1 mes 18122026 hasta 17012027', descripcion: '', cantidad: 1, precio: 149000, descuento: 0, descuento_pct: 0, subtotal: 149000 }],
    referencia: { tipo: '803', nombre: 'CONTRATO', folio: 'OULAPLAN202612', codigo: '09001' },
    total: 149000,
  },
};
const btl = {
  id: 2, origen: 'BTL-RO-20261209005', cliente: 'Dora Prueba Cuatro', total: 92000,
  datos: {
    origen: 'BTL-RO-20261209005', tipo: 'btl', fecha: '2026-12-18', periodo_inicio: '',
    receptor: { rut: '13131313-K', nombre: 'DORA PRUEBA CUATRO', direccion: 'Pasaje 5', comuna: 'VITACURA', email: '' },
    lineas: [{ codigo: 'PV26SHN-XXX-DRS-LARGO-M-00001', detalle: '1209005 Vestido Largo', descripcion: 'Arriendo vestido Largo', cantidad: 1, precio: 115000, descuento: 23000, descuento_pct: 20, subtotal: 92000 }],
    referencia: { tipo: '803', nombre: 'CONTRATO', folio: 'BTLRO2026', codigo: '1209005' },
    total: 92000,
  },
};

// Lo que Odoo leería en el PDF de la ventana del DTE (el portal simulado deja marcas).
function leerPdf(archivo) {
  const texto = archivo ? Buffer.from(archivo.datos, 'base64').toString('latin1') : '';
  const marca = (nombre) => Number((texto.match(new RegExp(`% ${nombre} (\\d+)`)) || [])[1] ?? NaN);
  return { pdf: texto.startsWith('%PDF-'), folio: marca('FOLIO'), total: marca('TOTAL') };
}

// Odoo falso: guarda las llamadas y el estado de cada emisión.
function odooFalso(boletas) {
  const llamadas = [];
  const emisiones = new Map(boletas.map((b) => [b.id, { ...structuredClone(b), estado: 'aprobada', folio: '' }]));
  const vista = (b) => ({ id: b.id, origen: b.origen, cliente: b.cliente, total: b.total, estado: b.estado, mensaje: '', datos: b.datos });
  const ok = (cuerpo) => ({ status: 200, responseText: JSON.stringify(cuerpo) });
  const estado = { probarFalla: false };
  return {
    llamadas,
    emisiones,
    estado,
    responder({ url, headers, data }) {
      if (!url.startsWith(`${ODOO}/json/2/oulalab.boleta.robot/`)) return { status: 0, responseText: '' };
      const metodo = url.split('/').pop();
      const params = data ? JSON.parse(data) : {};
      llamadas.push({ metodo, params });
      if (headers.Authorization !== `bearer ${CLAVE}`) {
        return { status: 401, responseText: JSON.stringify({ name: 'werkzeug.exceptions.Unauthorized', message: 'Invalid apikey' }) };
      }
      const b = emisiones.get(params.emision_id);
      switch (metodo) {
        case 'asistente_pendientes':
          return ok({ usuario: 'Usuario Prueba', emisor: EMISOR, boletas: [...emisiones.values()].filter((x) => ['aprobada', 'en_proceso'].includes(x.estado)).map(vista) });
        case 'asistente_tomar':
          if (!b || !['aprobada', 'en_proceso'].includes(b.estado)) return ok({ ok: false, motivo: 'Ya no está aprobada.', boleta: null, emisor: null });
          b.estado = 'en_proceso';
          return ok({ ok: true, motivo: '', boleta: vista(b), emisor: EMISOR });
        case 'asistente_soltar':
          if (!b || b.estado !== 'en_proceso') return ok(false);
          b.estado = 'aprobada';
          return ok(true);
        case 'asistente_folio':
          if (!b || b.estado !== 'en_proceso') return { status: 422, responseText: JSON.stringify({ name: 'odoo.exceptions.UserError', message: 'no se le registra un folio' }) };
          b.estado = 'emitida';
          b.folio = String(Number(params.folio)).padStart(6, '0');
          b.pdf = Boolean(params.archivo);
          return ok({ ok: true, folio: b.folio, publicada: true, boleta: `BEL ${b.folio}`, mensaje: '', pdf: b.pdf });
        case 'asistente_dte': {
          const leida = leerPdf(params.archivo);
          const no = (motivo, extra = {}) => ok({ ok: false, motivo, vista_previa: false, folio: String(leida.folio || ''), sugerido: String(leida.folio || 17046), ...extra });
          if (!b || b.estado !== 'en_proceso') return no('no se está emitiendo');
          if (leida.folio === 0) return no('La ventana muestra la vista previa (N° 0).', { vista_previa: true });
          if (leida.total !== b.total) return no(`El total de la boleta del portal ($${leida.total}) no es el de ${b.origen}.`);
          b.estado = 'emitida';
          b.folio = String(leida.folio).padStart(6, '0');
          b.pdf = true;
          return ok({ ok: true, folio: b.folio, publicada: true, boleta: `BEL ${b.folio}`, mensaje: '', pdf: true });
        }
        case 'asistente_probar_pdf': {
          const leida = leerPdf(params.archivo);
          if (estado.probarFalla) return ok({ ok: false, motivo: 'Odoo no encontró el folio, el emisor o el total en el PDF.', folio: null, fecha: '', total: null, emisor: false, receptor: false, letras: 0, lector: '' });
          return ok({ ok: true, motivo: '', folio: leida.folio, fecha: '2026-12-21', total: leida.total, emisor: true, receptor: true, letras: 400, lector: 'libreria' });
        }
        case 'asistente_adjuntar_pdf': {
          const leida = leerPdf(params.archivo);
          return ok({ ok: true, boleta: `BEL ${String(leida.folio).padStart(6, '0')}`, nuevo: true, motivo: '' });
        }
        case 'robot_reconocimiento':
          return ok([7]);
        default:
          return { status: 404, responseText: JSON.stringify({ message: `no existe ${metodo}` }) };
      }
    },
  };
}

let browser;
before(async () => {
  if (CHROME) browser = await chromium.launch({ executablePath: CHROME, headless: true });
});
after(async () => {
  if (browser) await browser.close();
});

// Página del portal simulado con el userscript cargado como lo hace Userscripts (al terminar de
// cargar) y la API GM.* simulada.
// estiloGM: 'promesa' (Userscripts, Violentmonkey) o 'avisos' (la respuesta llega solo por onload,
// como en algunas versiones de Tampermonkey en un PC).
async function abrir({ boletas = [plan, btl], configurado = true, clave = CLAVE, ruta = '/documento/39', confirmar = true, modoDte = 'pdf', estiloGM = 'promesa' } = {}) {
  const odoo = odooFalso(boletas);
  const valores = new Map(configurado ? [['odoo_url', ODOO], ['odoo_api_key', clave], ['odoo_db', '']] : []);
  const ctx = await browser.newContext({ locale: 'es-CL', timezoneId: 'America/Santiago', viewport: { width: 1180, height: 820 } });
  ctx.setDefaultTimeout(15000);
  await ctx.route('http://portal.prueba/**', (r) => r.fulfill({ contentType: 'text/html; charset=utf-8', body: html }));
  await ctx.exposeFunction('__gm', (op, a, b) => {
    if (op === 'get') return valores.has(a) ? valores.get(a) : b;
    if (op === 'set') { valores.set(a, b); return null; }
    if (op === 'del') { valores.delete(a); return null; }
    return odoo.responder(a);
  });
  await ctx.addInitScript({
    content: `window.CONFIRMAR = ${confirmar}; window.MODO_DTE = ${JSON.stringify(modoDte)};
      const pedido = (d) => window.__gm('xhr', { method: d.method, url: d.url, headers: d.headers, data: d.data });
      window.GM = {
        getValue: (k, d) => window.__gm('get', k, d), setValue: (k, v) => window.__gm('set', k, v),
        deleteValue: (k) => window.__gm('del', k),
        xmlHttpRequest: ${JSON.stringify(estiloGM)} === 'avisos'
          ? (d) => { pedido(d).then((r) => d.onload(r), (e) => d.onerror(e)); return { abort() {} }; }
          : pedido,
      };
      window.addEventListener('load', function () { setTimeout(function () {\n${fuente}\n}, 30); });`,
  });
  const page = await ctx.newPage();
  page.dialogos = [];
  page.on('dialog', (d) => {
    page.dialogos.push(d.message());
    (page.rechazar ? d.dismiss() : d.accept()).catch(() => {});
  });
  await page.goto(`http://portal.prueba${ruta}`);
  return { ctx, page, odoo, valores };
}

const panel = (page) => page.locator('#oulalab-asistente .caja');
const boton = (page, accion, extra = '') => page.locator(`#oulalab-asistente button[data-accion="${accion}"]${extra}`);

async function esperarTexto(page, texto, ms = 25000) {
  const fin = Date.now() + ms;
  let ultimo = '';
  while (Date.now() < fin) {
    ultimo = await panel(page).innerText().catch(() => '');
    if (ultimo.includes(texto)) return ultimo;
    await page.waitForTimeout(150);
  }
  throw new Error(`El panel no mostró "${texto}". Muestra:\n${ultimo}`);
}

test('configura Odoo, llena una boleta de plan y registra el folio emitido', { skip: sinChrome }, async () => {
  const { ctx, page, odoo, valores } = await abrir({ configurado: false, ruta: '/' });
  try {
    await esperarTexto(page, 'Conecta el asistente con Odoo');
    await page.locator('#oulalab-asistente #c_url').fill('odoo.prueba/odoo');
    await page.locator('#oulalab-asistente #c_key').fill(CLAVE);
    await boton(page, 'guardar').click();
    await esperarTexto(page, 'Conectado a Odoo como Usuario Prueba');
    assert.equal(valores.get('odoo_url'), ODOO, 'la dirección queda normalizada');
    assert.match(await panel(page).innerText(), /OULAPLAN-202612-09001[\s\S]*\$149\.000[\s\S]*BTL-RO-20261209005/);

    // Desde Reportes: el asistente abre el formulario (/documento/39) y sigue solo.
    await boton(page, 'llenar', '[data-id="1"]').click();
    await esperarTexto(page, 'Formulario listo');
    assert.equal(new URL(page.url()).pathname, '/documento/39');
    const v = (id) => page.locator(`#${id}`).inputValue();
    assert.equal(await v('r_rut'), '11111111-1');
    assert.equal(await v('r_nom'), 'ANA PRUEBA UNO');
    assert.equal(await v('r_dir'), 'Calle Falsa 123');
    assert.equal(await v('r_com'), 'LAS CONDES');
    assert.equal(await v('r_email'), 'ana@ejemplo.cl');
    // Listas de Telerik: el <select> oculto queda vacío; lo elegido se ve en el recuadro. "Medio de
    // Pago" carga sus opciones al abrirla y trae también "Transferencia Electrónica".
    assert.equal(await page.locator('#medio .k-input').innerText(), 'Pago Electrónico');
    // El portal cargó otros datos con el RUT (nombre y dirección): quedan los de Odoo.
    assert.equal(await v('em_email'), 'boletas@ejemplo.cl');
    assert.equal(await v('em_tel'), '900000000');
    assert.match(await page.locator('#em_giro .k-input').innerText(), /ALQUILER DE OTROS EFECTOS/);
    assert.equal(await page.locator('#p_un .k-input').innerText(), 'UN');
    assert.equal(await v('ref_tipo'), 'Contrato (803)');
    assert.equal(await v('ref_folio'), 'OULAPLAN202612');
    assert.equal(await v('ref_cod'), '09001');
    assert.equal(await v('t_total'), '149.000');
    assert.match(await page.locator('#filas').innerText(), /202605PREMIUM[\s\S]*1 mes 18122026 hasta 17012027[\s\S]*149\.000/);
    assert.deepEqual(odoo.llamadas.filter((l) => l.metodo === 'asistente_tomar').map((l) => l.params), [{ emision_id: 1 }, { emision_id: 1 }]);

    // La vista previa ("N° 0") y la referencia del contrato no son el folio.
    await page.locator('#previsualizar').click();
    await page.waitForTimeout(2500);
    assert.match(await panel(page).innerText(), /Formulario listo/);

    // Con la vista previa en la ventana, Odoo prueba que puede leerla (sin registrar nada).
    await esperarTexto(page, 'Odoo pudo leer la vista previa');
    const pruebas = odoo.llamadas.filter((l) => l.metodo === 'asistente_probar_pdf');
    assert.equal(pruebas.length, 1);
    assert.match(Buffer.from(pruebas[0].params.archivo.datos, 'base64').toString('latin1'), /% FOLIO 0\n/);
    assert.equal(odoo.emisiones.get(1).estado, 'en_proceso');

    // La persona emite (con la pregunta "¿Está seguro?"). Como el portal real, este muestra la
    // boleta en la ventana "Visualización del DTE" (un PDF): el panel la manda a Odoo, que lee el
    // folio y la registra sola, con el PDF.
    await page.locator('#emitir').click();
    await page.locator('#si').click();
    await esperarTexto(page, 'BEL 017046 quedó publicada en Odoo, con la boleta en PDF adjunta');
    const dte = odoo.llamadas.filter((l) => l.metodo === 'asistente_dte');
    assert.equal(dte.length, 1, 'solo la boleta emitida (la vista previa estaba en la ventana antes de Emitir)');
    assert.equal(dte[0].params.emision_id, 1);
    assert.equal(dte[0].params.archivo.mimetype, 'application/pdf');
    assert.match(Buffer.from(dte[0].params.archivo.datos, 'base64').toString('latin1'), /^%PDF-[\s\S]*% FOLIO 17046/);
    assert.ok(!odoo.llamadas.some((l) => l.metodo === 'asistente_folio'), 'no hizo falta registrarla a mano');
    assert.equal(odoo.emisiones.get(1).estado, 'emitida');
    assert.ok(odoo.emisiones.get(1).pdf);
    await page.locator('#dte_cerrar').click();

    // Siguiente: formulario nuevo y solo queda la otra aprobada.
    await boton(page, 'siguiente').click();
    await esperarTexto(page, 'BTL-RO-20261209005');
    assert.doesNotMatch(await panel(page).innerText(), /OULAPLAN-202612-09001/);
  } finally {
    await ctx.close();
  }
});

test('Book The Look con descuento y descripción; "No la voy a emitir" la devuelve a la cola', { skip: sinChrome }, async () => {
  const { ctx, page, odoo } = await abrir();
  try {
    await esperarTexto(page, 'BTL-RO-20261209005');
    await boton(page, 'llenar', '[data-id="2"]').click();
    await esperarTexto(page, 'Formulario listo');
    const fila = await page.locator('#filas').innerText();
    assert.match(fila, /PV26SHN-XXX-DRS-LARGO-M-00001/);
    assert.match(fila, /Arriendo vestido Largo/);
    assert.match(fila, /115\.000\s+20\s+0\s+92\.000/);
    assert.equal(await page.locator('#t_total').inputValue(), '92.000');
    assert.equal(await page.locator('#r_email').inputValue(), '', 'sin correo, el campo queda vacío');

    await boton(page, 'soltar').click();
    await esperarTexto(page, 'OULAPLAN-202612-09001');
    assert.match(page.dialogos.at(-1), /Devolver BTL-RO-20261209005/);
    assert.deepEqual(odoo.llamadas.filter((l) => l.metodo === 'asistente_soltar').map((l) => l.params.emision_id), [2]);
    assert.equal(odoo.emisiones.get(2).estado, 'aprobada');
    assert.equal(await page.locator('#t_total').inputValue(), '0', 'el formulario vuelve a quedar vacío');
  } finally {
    await ctx.close();
  }
});

test('si el total del portal no calza con Odoo, avisa y no deja la boleta como lista', { skip: sinChrome }, async () => {
  const mala = structuredClone(plan);
  mala.total = 150000;
  mala.datos.total = 150000;
  const { ctx, page, odoo } = await abrir({ boletas: [mala] });
  try {
    await boton(page, 'llenar', '[data-id="1"]').click();
    await esperarTexto(page, 'no calza con Odoo ($150.000)');
    assert.match(await panel(page).innerText(), /No emitas/);
    await boton(page, 'soltar').click();
    await boton(page, 'llenar', '[data-id="1"]').waitFor(); // de vuelta en la lista
    const soltar = odoo.llamadas.find((l) => l.metodo === 'asistente_soltar');
    assert.match(soltar.params.motivo, /no calza con Odoo/);
  } finally {
    await ctx.close();
  }
});

test('si la boleta de la ventana no calza, el folio queda escrito para registrarlo a mano con el PDF', { skip: sinChrome }, async () => {
  const { ctx, page, odoo } = await abrir({ confirmar: false });
  try {
    await boton(page, 'llenar', '[data-id="1"]').click();
    await esperarTexto(page, 'Formulario listo');
    await page.locator('#previsualizar').click();
    await page.evaluate(() => { window.TOTAL_DTE = 150000; });
    await page.locator('#emitir').click();
    await esperarTexto(page, 'El total de la boleta del portal ($150000) no es el de OULAPLAN-202612-09001.');
    assert.equal(await page.locator('#oulalab-asistente #folio_manual').inputValue(), '17046', 'queda el folio leído');
    assert.equal(odoo.emisiones.get(1).estado, 'en_proceso', 'Odoo no la registró sola');

    // Diagnóstico de la ventana: sale solo (una vez) y también a mano; sin datos de clientes.
    await boton(page, 'diagnostico_ventana').click();
    await esperarTexto(page, 'Diagnóstico de la ventana enviado a Odoo');
    const diagnosticos = odoo.llamadas.filter((l) => l.metodo === 'robot_reconocimiento');
    assert.equal(diagnosticos.length, 2, 'el automático y el enviado a mano');
    assert.match(diagnosticos[0].params.mensaje, /automático .*El total de la boleta del portal/);
    const diag = diagnosticos[1];
    assert.equal(diag.params.archivos[0].nombre, 'ventana_dte.json');
    const texto = Buffer.from(diag.params.archivos[0].datos, 'base64').toString('utf8');
    const ventana = JSON.parse(texto).ventanas.find((v) => v.id === 'ModalDTE');
    assert.ok(ventana && ventana.visible, texto);
    assert.ok(ventana.elementos.some((e) => e.tag === 'iframe' && /^data:application\/pdf;base64,JVBER.*… \(\d+\)$/.test(e.src)), texto);
    assert.doesNotMatch(texto, /ANA PRUEBA|11111111/);

    // La persona compara con la ventana y registra: el PDF va con el folio.
    await boton(page, 'manual').click();
    await esperarTexto(page, 'BEL 017046 quedó publicada en Odoo, con la boleta en PDF adjunta');
    const llamada = odoo.llamadas.find((l) => l.metodo === 'asistente_folio');
    assert.equal(llamada.params.folio, '17046');
    assert.match(Buffer.from(llamada.params.archivo.datos, 'base64').toString('latin1'), /% FOLIO 17046/);
  } finally {
    await ctx.close();
  }
});

test('si Odoo no puede leer la vista previa, avisa antes de emitir y manda el diagnóstico', { skip: sinChrome }, async () => {
  const { ctx, page, odoo } = await abrir({ confirmar: false });
  odoo.estado.probarFalla = true;
  try {
    await boton(page, 'llenar', '[data-id="1"]').click();
    await esperarTexto(page, 'Formulario listo');
    await page.locator('#previsualizar').click();
    await esperarTexto(page, 'No pude leer la vista previa de la ventana: Odoo no encontró el folio');
    await page.waitForTimeout(1500);
    const diagnosticos = odoo.llamadas.filter((l) => l.metodo === 'robot_reconocimiento');
    assert.equal(diagnosticos.length, 1, 'una sola vez');
    assert.match(diagnosticos[0].params.mensaje, /automático .*la vista previa no se pudo leer/);
    const texto = Buffer.from(diagnosticos[0].params.archivos[0].datos, 'base64').toString('utf8');
    const datos = JSON.parse(texto);
    assert.equal(datos.prueba.tipo, 'data');
    assert.ok(datos.prueba.kb >= 0 && datos.prueba.odoo.ok === false, texto);
    assert.ok(datos.ventanas.some((v) => v.id === 'ModalDTE'), texto);
    assert.doesNotMatch(texto, /ANA PRUEBA|11111111/);
    assert.equal(odoo.emisiones.get(1).estado, 'en_proceso', 'no registra nada');
  } finally {
    await ctx.close();
  }
});

test('si el portal muestra el folio como texto, se confirma y se registra', { skip: sinChrome }, async () => {
  const { ctx, page, odoo } = await abrir({ confirmar: false, modoDte: 'texto' });
  try {
    await boton(page, 'llenar', '[data-id="1"]').click();
    await esperarTexto(page, 'Formulario listo');
    await page.locator('#previsualizar').click();
    await page.locator('#emitir').click();
    await esperarTexto(page, 'El portal muestra el folio');
    assert.ok(!odoo.llamadas.some((l) => l.metodo === 'asistente_folio'), 'no registra sin confirmar');
    await boton(page, 'registrar').click();
    await esperarTexto(page, 'BEL 017046 quedó publicada en Odoo.');
    assert.deepEqual(odoo.llamadas.filter((l) => l.metodo === 'asistente_folio').map((l) => l.params), [{ emision_id: 1, folio: '17046' }]);
  } finally {
    await ctx.close();
  }
});

test('una boleta ya publicada que se abre en la ventana del portal recibe su PDF en Odoo', { skip: sinChrome }, async () => {
  const { ctx, page, odoo } = await abrir({ ruta: '/' });
  try {
    await esperarTexto(page, 'OULAPLAN-202612-09001');
    await page.evaluate(() => window.verDTE(17040, 149000, '11111111-1'));
    await esperarTexto(page, 'Odoo adjuntó la boleta en PDF a BEL 017040');
    await page.waitForTimeout(3000);
    let llamadas = odoo.llamadas.filter((l) => l.metodo === 'asistente_adjuntar_pdf');
    assert.equal(llamadas.length, 1, 'una vez por boleta');
    assert.match(Buffer.from(llamadas[0].params.archivo.datos, 'base64').toString('latin1'), /% FOLIO 17040/);
    // Si el portal la muestra como blob: (URL.createObjectURL), el panel la descarga igual.
    await page.evaluate(() => window.verDTE(17041, 149000, '11111111-1', 'CLIENTA PRUEBA', true));
    await esperarTexto(page, 'Odoo adjuntó la boleta en PDF a BEL 017041');
    llamadas = odoo.llamadas.filter((l) => l.metodo === 'asistente_adjuntar_pdf');
    assert.match(Buffer.from(llamadas[1].params.archivo.datos, 'base64').toString('latin1'), /^%PDF-[\s\S]*% FOLIO 17041/);
  } finally {
    await ctx.close();
  }
});

test('folio a mano y API Key rechazada', { skip: sinChrome }, async () => {
  let { ctx, page, odoo } = await abrir();
  try {
    await boton(page, 'llenar', '[data-id="1"]').click();
    await esperarTexto(page, 'Formulario listo');
    await page.locator('#oulalab-asistente summary').click();
    await page.locator('#oulalab-asistente #folio_manual').fill('17099');
    await boton(page, 'manual').click();
    await esperarTexto(page, 'BEL 017099 quedó publicada en Odoo');
    assert.match(page.dialogos.at(-1), /Registrar el folio 17099 para OULAPLAN-202612-09001/);
    assert.deepEqual(odoo.llamadas.filter((l) => l.metodo === 'asistente_folio').map((l) => l.params.folio), ['17099']);
  } finally {
    await ctx.close();
  }
  ({ ctx, page } = await abrir({ clave: 'clave-vencida' }));
  try {
    await esperarTexto(page, 'Odoo no aceptó la API Key');
  } finally {
    await ctx.close();
  }
});

test('diagnóstico: manda a Odoo la estructura del formulario vacío, sin datos de clientes', { skip: sinChrome }, async () => {
  const { ctx, page, odoo } = await abrir();
  try {
    await esperarTexto(page, 'OULAPLAN-202612-09001');
    await boton(page, 'diagnostico').click();
    await esperarTexto(page, 'Diagnóstico enviado a Odoo');
    const llamada = odoo.llamadas.find((l) => l.metodo === 'robot_reconocimiento');
    assert.ok(llamada);
    const archivo = llamada.params.archivos[0];
    assert.equal(archivo.mimetype, 'application/json');
    const texto = Buffer.from(archivo.datos, 'base64').toString('utf8');
    const datos = JSON.parse(texto);
    assert.deepEqual(datos.notas, ['OK abrir "Datos Receptor"', 'OK marcar "Campos especiales"', 'OK marcar "Agregar Referencia"']);
    assert.ok(datos.elementos.some((e) => e.tag === 'label' && e.texto === 'Rut'));
    assert.ok(datos.elementos.some((e) => e.texto === 'Folio Ref.'));
    const lista = (nombre) => datos.listas.find((l) => l.etiqueta === nombre) || {};
    assert.ok((lista('Medio de Pago').opciones || []).includes('Pago Electrónico'), JSON.stringify(datos.listas));
    assert.ok((lista('Tipo Documento').opciones || []).includes('Contrato (803)'), JSON.stringify(datos.listas));
    assert.doesNotMatch(texto, /ANA PRUEBA|Calle Falsa|ana@ejemplo/);
    assert.match(llamada.params.mensaje, /Diagnóstico del asistente de boletas/);
  } finally {
    await ctx.close();
  }
});

test('funciona con extensiones que responden por onload (Tampermonkey en un PC)', { skip: sinChrome }, async () => {
  const { ctx, page, odoo } = await abrir({ estiloGM: 'avisos', confirmar: false });
  try {
    await esperarTexto(page, 'BTL-RO-20261209005');
    await boton(page, 'llenar', '[data-id="1"]').click();
    await esperarTexto(page, 'Formulario listo');
    await page.locator('#previsualizar').click();
    await page.locator('#emitir').click();
    await esperarTexto(page, 'BEL 017046 quedó publicada en Odoo, con la boleta en PDF adjunta');
    const metodos = odoo.llamadas.map((l) => l.metodo);
    assert.ok(metodos.includes('asistente_pendientes') && metodos.includes('asistente_tomar'), metodos.join());
    assert.equal(metodos.filter((m) => m === 'asistente_dte').length, 1, metodos.join());
  } finally {
    await ctx.close();
  }
});

test('funciona con extensiones que responden por onload (Tampermonkey en un PC)', { skip: sinChrome }, async () => {
  const { ctx, page, odoo } = await abrir({ estiloGM: 'avisos' });
  try {
    await esperarTexto(page, 'BTL-RO-20261209005');
    await boton(page, 'llenar', '[data-id="1"]').click();
    await esperarTexto(page, 'Formulario listo');
    await page.locator('#previsualizar').click();
    await page.locator('#emitir').click();
    await page.locator('#si').click();
    await esperarTexto(page, '17046');
    await boton(page, 'registrar').click();
    await esperarTexto(page, 'BEL 017046 quedó publicada en Odoo');
    assert.deepEqual(odoo.llamadas.map((l) => l.metodo),
      ['asistente_pendientes', 'asistente_tomar', 'asistente_folio']);
  } finally {
    await ctx.close();
  }
});
