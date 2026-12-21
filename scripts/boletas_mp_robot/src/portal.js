// Formulario "Boleta Electrónica Afecta" y Reportes del portal de boletas de Mercado Pago
// (gestion-boletas-mercadopago.qpos.cl), tal como se ven en las capturas de la emisión manual.
//
// El portal no tiene API: el robot hace lo mismo que una persona. Busca cada campo por su
// etiqueta visible ("Rut", "Folio Ref.", ...) y toma el control que está justo debajo (así está
// armado el formulario), sin depender de nombres internos que no conocemos. Si algo no calza
// (un campo que no aparece, un total distinto, un error del portal) se detiene con un mensaje
// claro y nunca presiona Emitir. `npm run reconocer` deja en Odoo la estructura real.
import {
  extraerFolio, fechaPortal, isoDesdeTexto, montoTexto, normalizar, numeroDesdeTexto,
  revisarVista, rutSinPuntos, textoPorcentaje,
} from './formato.js';

export class ErrorPortal extends Error {}

export const esperar = (ms) => new Promise((r) => setTimeout(r, ms));
// Listas que el portal carga después de mostrar el formulario ("Medio de Pago" llega vacía).
const ESPERA_LISTA_MS = 10 * 1000;
// "Pago Electrónico": el portal también tiene "Transferencia Electrónica".
const MEDIO_DE_PAGO = /^pago electr/i;

// ---------------------------------------------------------------------------
// Ubicar etiquetas y controles
// ---------------------------------------------------------------------------
export function xpLiteral(s) {
  if (!s.includes("'")) return `'${s}'`;
  if (!s.includes('"')) return `"${s}"`;
  return `concat('${s.split("'").join(`', "'", '`)}')`;
}

const NO_TEXTO = 'not(self::script or self::style or self::option or self::title or self::noscript)';

// Elementos cuyo texto propio es exactamente `texto` (etiquetas, títulos, botones...).
export function xpTexto(texto) {
  return `//*[${NO_TEXTO}][normalize-space(text())=${xpLiteral(texto)}]`;
}

// Etiqueta visible con ese texto; con `despuesDe`, la primera que aparece después de ese
// título (p. ej. el "Email" de "Datos del Emisor" y no el del receptor).
export async function etiqueta(page, texto, { despuesDe = '', ultima = false } = {}) {
  const xp = despuesDe
    ? `(${xpTexto(despuesDe)})[1]/following::*[${NO_TEXTO}][normalize-space(text())=${xpLiteral(texto)}]`
    : xpTexto(texto);
  const todas = page.locator(`xpath=${xp}`).filter({ visible: true });
  let n = 0;
  for (let i = 0; i < 15 && !n; i++) { // hasta 3 s: algunas secciones aparecen después
    n = await todas.count();
    if (!n) await esperar(200);
  }
  if (!n) throw new ErrorPortal(`No encontré "${texto}"${despuesDe ? ` en "${despuesDe}"` : ''} en el portal.`);
  return ultima ? todas.nth(n - 1) : todas.first();
}

// Marca con data-robot el control (campo o casilla) que corresponde a la etiqueta, por
// posición: un campo está justo debajo de su etiqueta y alineado a la izquierda; una casilla
// es la más cercana a su texto.
async function marcarControl(etiquetaLoc, tipo) {
  const id = `r${Math.random().toString(36).slice(2, 10)}`;
  const ok = await etiquetaLoc.evaluate((lab, { id, tipo }) => {
    const r0 = lab.getBoundingClientRect();
    const caja = (el) => {
      let e = el;
      for (let i = 0; e && i < 3; i++, e = e.parentElement) {
        const r = e.getBoundingClientRect();
        if (r.width > 0 && r.height > 0) return r;
      }
      return null;
    };
    const visible = (el) => {
      const s = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
    };
    const selCasilla = 'input[type=checkbox], [role=switch], [role=checkbox]';
    const selCampo = 'input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=button])'
      + ':not([type=submit]):not([type=file]), select, textarea, [role=combobox], [contenteditable=true]';
    const sel = tipo === 'casilla' ? selCasilla : selCampo;
    // 1) <label for="..."> o el control dentro de la etiqueta
    const porFor = lab.htmlFor ? document.getElementById(lab.htmlFor) : null;
    const directo = [porFor, lab.querySelector(sel)]
      .find((el) => el && el.matches(sel) && (tipo === 'casilla' || visible(el)));
    if (directo) {
      document.querySelectorAll(`[data-robot="${id}"]`).forEach((e) => e.removeAttribute('data-robot'));
      directo.setAttribute('data-robot', id);
      return true;
    }
    // 2) por posición
    let candidatos = [...document.querySelectorAll(sel)];
    if (tipo !== 'casilla') candidatos = candidatos.filter(visible);
    let mejor = null;
    let distancia = Infinity;
    for (const el of candidatos) {
      if (el === lab) continue;
      const r = tipo === 'casilla' ? caja(el) : el.getBoundingClientRect();
      if (!r) continue;
      let d;
      if (tipo === 'casilla') {
        d = Math.hypot(r.left + r.width / 2 - (r0.left + r0.width / 2), r.top + r.height / 2 - (r0.top + r0.height / 2));
        if (d > 260) continue;
      } else {
        if (r.top < r0.top + r0.height / 2) continue;
        if (Math.abs(r.left - r0.left) > 45) continue;
        d = r.top - r0.bottom;
        if (d > 160) continue;
      }
      if (d < distancia) {
        distancia = d;
        mejor = el;
      }
    }
    if (!mejor) return false;
    document.querySelectorAll(`[data-robot="${id}"]`).forEach((e) => e.removeAttribute('data-robot'));
    mejor.setAttribute('data-robot', id);
    return true;
  }, { id, tipo });
  return ok ? etiquetaLoc.page().locator(`[data-robot="${id}"]`) : null;
}

export async function campo(page, texto, opciones = {}) {
  const lab = await etiqueta(page, texto, opciones);
  await lab.scrollIntoViewIfNeeded().catch(() => {});
  const control = await marcarControl(lab, 'campo');
  if (!control) throw new ErrorPortal(`Encontré "${texto}" pero no su campo.`);
  return control;
}

async function estadoCasilla(loc) {
  return loc.evaluate((el) => (el.type === 'checkbox' ? el.checked : el.getAttribute('aria-checked') === 'true'));
}

export async function marcarCasilla(page, texto, { valor = true, despuesDe = '' } = {}) {
  const lab = await etiqueta(page, texto, { despuesDe });
  await lab.scrollIntoViewIfNeeded().catch(() => {});
  const caja = await marcarControl(lab, 'casilla');
  if (!caja) throw new ErrorPortal(`No encontré la casilla de "${texto}".`);
  if (await estadoCasilla(caja) === valor) return;
  try {
    await caja.click({ timeout: 4000 });
  } catch {
    await caja.evaluate((el) => el.click());
  }
  await esperar(300);
  if (await estadoCasilla(caja) !== valor) {
    await lab.click().catch(() => {});
    await esperar(300);
  }
  if (await estadoCasilla(caja) !== valor) {
    throw new ErrorPortal(`No pude ${valor ? 'marcar' : 'desmarcar'} "${texto}".`);
  }
}

// ---------------------------------------------------------------------------
// Escribir y elegir
// ---------------------------------------------------------------------------
export async function escribir(loc, valor, nombre, { numero = false } = {}) {
  const texto = String(valor ?? '');
  await loc.scrollIntoViewIfNeeded().catch(() => {});
  if (await loc.isDisabled().catch(() => false) || !(await loc.isEditable().catch(() => true))) {
    throw new ErrorPortal(`El campo "${nombre}" no se puede editar.`);
  }
  await loc.click();
  await loc.fill('');
  await loc.fill(texto);
  await loc.press('Tab').catch(() => {});
  await esperar(150);
  const puesto = await loc.inputValue().catch(() => null);
  if (puesto === null) return;
  const ok = numero
    ? numeroDesdeTexto(puesto) === numeroDesdeTexto(texto)
    : normalizar(puesto) === normalizar(texto);
  if (!ok) throw new ErrorPortal(`"${nombre}" quedó como "${puesto}" y debía ser "${texto}".`);
}

// Elige la opción cuyo texto cumple `prueba` (texto a buscar o expresión regular). Sirve para
// <select> y para listas desplegables propias del portal.
export async function elegir(page, loc, prueba, nombre) {
  const re = prueba instanceof RegExp ? prueba : null;
  const cumple = (t) => (re ? re.test(t) : normalizar(t).includes(normalizar(prueba)));
  await loc.scrollIntoViewIfNeeded().catch(() => {});
  const tag = await loc.evaluate((el) => el.tagName.toLowerCase());
  if (tag === 'select') {
    // El portal llena algunas listas después de mostrar el formulario: se espera la opción.
    const fin = Date.now() + ESPERA_LISTA_MS;
    let opciones = [];
    let o = null;
    for (;;) {
      const actual = await loc.evaluate((el) => (el.selectedOptions[0] ? el.selectedOptions[0].textContent.trim() : ''));
      if (actual && cumple(actual)) return actual;
      opciones = await loc.locator('option').evaluateAll(
        (os) => os.map((x) => ({ valor: x.value, texto: (x.textContent || '').trim() })));
      o = opciones.find((x) => cumple(x.texto));
      if (o || Date.now() >= fin) break;
      await esperar(250);
    }
    if (!o) {
      const hay = opciones.map((x) => x.texto).filter(Boolean);
      throw new ErrorPortal(hay.length
        ? `"${nombre}": no hay una opción "${re ? re.source : prueba}" (hay: ${hay.slice(0, 10).join(' | ')}).`
        : `"${nombre}": la lista sigue vacía después de ${ESPERA_LISTA_MS / 1000} s.`);
    }
    await loc.selectOption(o.valor);
    return o.texto;
  }
  await loc.click();
  const filtro = re || new RegExp(normalizar(prueba).replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'i');
  const opcion = page.locator('[role=option], .ng-option, .select2-results__option, .dropdown-item, .p-dropdown-item')
    .filter({ hasText: filtro }).first();
  try {
    await opcion.click({ timeout: 8000 });
  } catch {
    throw new ErrorPortal(`"${nombre}": no encontré la opción "${re ? re.source : prueba}" en la lista.`);
  }
  return (await loc.innerText().catch(() => '')) || String(prueba);
}

async function textoDe(page) {
  let texto = await page.locator('body').innerText().catch(() => '');
  for (const f of page.frames()) {
    if (f === page.mainFrame()) continue;
    texto += `\n${await f.locator('body').innerText().catch(() => '')}`;
  }
  return texto;
}

async function visible(loc) {
  return loc.first().isVisible().catch(() => false);
}

// ---------------------------------------------------------------------------
// Navegación dentro del portal
// ---------------------------------------------------------------------------
async function clicEnMenu(page, texto) {
  const enlace = page.getByRole('link', { name: texto, exact: true });
  if (await enlace.count()) {
    await enlace.first().click();
    return;
  }
  await page.locator(`xpath=${xpTexto(texto)}`).filter({ visible: true }).first().click({ timeout: 8000 });
}

export async function abrirFormulario(page, cfg) {
  try {
    await clicEnMenu(page, 'Emitir boletas o facturas');
    const titulo = page.locator(`xpath=${xpTexto('Boleta Afecta (39)')}`).first();
    await titulo.waitFor({ timeout: cfg.timeoutMs });
    const tarjeta = page.locator(`xpath=${xpTexto('Boleta Afecta (39)')}/ancestor::*[.//*[normalize-space(.)='Emitir']][1]`).first();
    await tarjeta.locator(`xpath=.//*[self::button or self::a][normalize-space(.)='Emitir']`).first().click();
  } catch (e) {
    if (e instanceof ErrorPortal) throw e;
    await page.goto(`${cfg.portalUrl}/documento/39`, { waitUntil: 'domcontentloaded' });
  }
  await page.getByText('Boleta Electrónica Afecta').first().waitFor({ timeout: cfg.timeoutMs });
  await page.locator(`xpath=${xpTexto('Datos del Emisor')}`).first().waitFor({ timeout: cfg.timeoutMs });
  if (cfg.rutEmpresa) {
    const encabezado = normalizar(await page.locator('body').innerText()).replace(/[^0-9k]/g, '');
    if (!encabezado.includes(rutSinPuntos(cfg.rutEmpresa).replace('-', '').toLowerCase())) {
      throw new ErrorPortal('El portal no muestra el RUT de la empresa configurado (RUT_EMPRESA).');
    }
  }
}

export async function irAReportes(page, cfg) {
  await clicEnMenu(page, 'Reportes');
  await page.getByText(/Reporte de documentos tributarios/i).first().waitFor({ timeout: cfg.timeoutMs });
}

// ---------------------------------------------------------------------------
// Llenar la boleta
// ---------------------------------------------------------------------------
async function abrirReceptor(page) {
  if (await visible(page.locator(`xpath=${xpTexto('Ocultar Datos Receptor')}`))) return;
  await marcarCasilla(page, 'Datos Receptor');
  await page.locator(`xpath=${xpTexto('Rut')}`).first().waitFor();
}

async function filasProductos(page) {
  return page.evaluate(() => {
    const tabla = [...document.querySelectorAll('table')].find((t) => {
      const cab = (t.tHead ? t.tHead.innerText : t.innerText).toLowerCase();
      return cab.includes('sub-total') || cab.includes('subtotal') || cab.includes('impuesto espec');
    });
    if (!tabla) return null;
    return [...tabla.querySelectorAll('tbody tr')]
      .map((tr) => [...tr.querySelectorAll('td')].map((td) => td.innerText.trim()))
      .filter((celdas) => celdas.length > 1 && celdas.some(Boolean));
  });
}

// Textos de etiqueta que aparecen entre la casilla "Campos especiales" y el botón "Agregar $".
async function etiquetasCamposEspeciales(page) {
  return page.evaluate(() => {
    const propio = (el) => [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ').trim();
    const ancla = [...document.querySelectorAll('body *')].find((el) => propio(el) === 'Campos especiales');
    const boton = [...document.querySelectorAll('button, a')].find((el) => /^\s*Agregar\s*\$/.test(el.innerText || ''));
    if (!ancla) return [];
    const desde = ancla.getBoundingClientRect().bottom;
    const hasta = boton ? boton.getBoundingClientRect().top : desde + 250;
    const out = [];
    for (const el of document.querySelectorAll('label, span, div, p, small')) {
      const t = propio(el);
      if (!t || t.length > 40 || el === ancla) continue;
      const r = el.getBoundingClientRect();
      if (r.width && r.top >= desde - 2 && r.top <= hasta) out.push(t);
    }
    return [...new Set(out)];
  });
}

async function camposEspeciales(page, linea) {
  await marcarCasilla(page, 'Campos especiales');
  await esperar(400);
  const etiquetas = await etiquetasCamposEspeciales(page);
  const lista = etiquetas.join(' | ') || 'ninguna';
  if (linea.descripcion) {
    const t = etiquetas.find((e) => /descrip|adicional|glosa/.test(normalizar(e)));
    if (!t) throw new ErrorPortal(`No encontré la descripción en "Campos especiales" (hay: ${lista}).`);
    await escribir(await campo(page, t, { despuesDe: 'Campos especiales' }), linea.descripcion, t);
  }
  if (linea.descuento) {
    const t = etiquetas.find((e) => /desc|dcto/.test(normalizar(e)) && !/descrip/.test(normalizar(e)));
    if (!t) throw new ErrorPortal(`No encontré el % de descuento en "Campos especiales" (hay: ${lista}).`);
    await escribir(await campo(page, t, { despuesDe: 'Campos especiales' }), textoPorcentaje(linea.descuento_pct), t, { numero: true });
  }
}

async function agregarLinea(page, linea) {
  const antes = await filasProductos(page);
  await escribir(await campo(page, 'Código', { despuesDe: 'Productos' }), linea.codigo, 'Código');
  await escribir(await campo(page, 'Producto', { despuesDe: 'Productos' }), linea.detalle, 'Producto');
  if (linea.descripcion || linea.descuento) await camposEspeciales(page, linea);
  await escribir(await campo(page, 'Cantidad', { despuesDe: 'Productos' }), linea.cantidad, 'Cantidad', { numero: true });
  await elegir(page, await campo(page, 'Unidad', { despuesDe: 'Productos' }), /^\s*UN\b/i, 'Unidad');
  await escribir(await campo(page, 'Precio Venta', { despuesDe: 'Productos' }), linea.precio, 'Precio Venta', { numero: true });
  await page.getByRole('button', { name: /^\s*Agregar\s*\$/ }).first().click();
  if (antes === null) {
    await esperar(800);
    return;
  }
  for (let i = 0; i < 25; i++) {
    const ahora = await filasProductos(page);
    if (ahora && ahora.length > antes.length) {
      const fila = normalizar(ahora[ahora.length - 1].join(' ')).replace(/\./g, '');
      if (!fila.includes(String(linea.subtotal))) {
        throw new ErrorPortal(`La línea ${linea.codigo} quedó con un subtotal distinto de $${montoTexto(linea.subtotal)}.`);
      }
      return;
    }
    await esperar(200);
  }
  throw new ErrorPortal(`El portal no agregó la línea ${linea.codigo}.`);
}

async function agregarReferencia(page, ref) {
  if (!ref.tipo) throw new ErrorPortal(`No sé qué tipo de documento es la referencia "${ref.nombre}".`);
  await marcarCasilla(page, 'Agregar Referencia');
  await elegir(page, await campo(page, 'Tipo Documento'), new RegExp(`^\\s*${ref.tipo}\\b`), 'Tipo Documento');
  await escribir(await campo(page, 'Folio Ref.'), ref.folio, 'Folio Ref.');
  await escribir(await campo(page, 'Cod. Ref.'), ref.codigo, 'Cod. Ref.');
}

// Valor numérico a la derecha de una etiqueta ("Total  119.200").
export async function valorAlLado(page, texto) {
  const lab = await etiqueta(page, texto, { ultima: true });
  await lab.scrollIntoViewIfNeeded().catch(() => {});
  const crudo = await lab.evaluate((el) => {
    const r0 = el.getBoundingClientRect();
    const cy = r0.top + r0.height / 2;
    let mejor = null;
    let dist = Infinity;
    for (const c of document.querySelectorAll('input, span, div, td, p, strong, b, label')) {
      if (c === el || c.contains(el) || el.contains(c)) continue;
      const r = c.getBoundingClientRect();
      if (!r.width || !r.height || r.left < r0.right - 5) continue;
      if (Math.abs(r.top + r.height / 2 - cy) > 16) continue;
      const t = c.tagName === 'INPUT' ? c.value : (c.children.length ? '' : c.textContent);
      if (!/\d/.test(t || '')) continue;
      const d = r.left - r0.right;
      if (d < dist) {
        dist = d;
        mejor = t;
      }
    }
    return mejor;
  });
  return numeroDesdeTexto(crudo);
}

// El formulario debe partir vacío: si quedó algo de un ensayo anterior, se recarga.
async function formularioVacio(page) {
  const filas = await filasProductos(page);
  const total = await valorAlLado(page, 'Total').catch(() => null);
  return (!filas || filas.length === 0) && !total;
}

export async function llenar(page, datos, emisor, cfg) {
  await abrirFormulario(page, cfg);
  if (!(await formularioVacio(page))) {
    await page.reload({ waitUntil: 'domcontentloaded' });
    await abrirFormulario(page, cfg);
    if (!(await formularioVacio(page))) throw new ErrorPortal('El formulario del portal no quedó vacío para una boleta nueva.');
  }
  await elegir(page, await campo(page, 'Medio de Pago'), MEDIO_DE_PAGO, 'Medio de Pago');
  if (emisor.email) await escribir(await campo(page, 'Email', { despuesDe: 'Datos del Emisor' }), emisor.email, 'Email del emisor');
  if (emisor.telefono) await escribir(await campo(page, 'Teléfono', { despuesDe: 'Datos del Emisor' }), emisor.telefono, 'Teléfono del emisor');
  if (emisor.giro) await elegir(page, await campo(page, 'Giro', { despuesDe: 'Datos del Emisor' }), emisor.giro, 'Giro');

  const r = datos.receptor;
  if (r) {
    await abrirReceptor(page);
    const en = { despuesDe: 'Ocultar Datos Receptor' };
    await escribir(await campo(page, 'Rut', en), r.rut, 'Rut');
    await esperar(1500); // el portal puede autocompletar con el RUT: se sobrescribe con Odoo
    await escribir(await campo(page, 'Nombre Receptor', en), r.nombre, 'Nombre Receptor');
    await escribir(await campo(page, 'Dirección', en), r.direccion, 'Dirección del receptor');
    await escribir(await campo(page, 'Comuna', en), r.comuna, 'Comuna del receptor');
    if (r.email) await escribir(await campo(page, 'Email', en), r.email, 'Email del receptor');
  }

  for (const linea of datos.lineas) await agregarLinea(page, linea);
  if (datos.referencia) await agregarReferencia(page, datos.referencia);

  const total = await valorAlLado(page, 'Total');
  if (total === null) throw new ErrorPortal('No pude leer el Total del portal.');
  if (Math.round(total) !== Math.round(datos.total)) {
    throw new ErrorPortal(`El total del portal ($${montoTexto(total)}) no calza con Odoo ($${montoTexto(datos.total)}).`);
  }
}

// ---------------------------------------------------------------------------
// Vista previa y emisión
// ---------------------------------------------------------------------------
function dialogoVista(page) {
  return page.locator('[role=dialog], .modal-content, .modal-dialog, .modal')
    .filter({ hasText: 'Visualización del DTE' }).filter({ visible: true }).first();
}

async function erroresFormulario(page) {
  return page.evaluate(() => {
    const out = new Set();
    for (const el of document.querySelectorAll('li, small, span, div, p')) {
      if (el.children.length) continue;
      const t = (el.textContent || '').trim();
      if (!t || t.length > 160 || !/obligatori|inv[aá]lid|incorrect/i.test(t)) continue;
      const r = el.getBoundingClientRect();
      if (r.width && r.height && getComputedStyle(el).visibility !== 'hidden') out.add(t);
    }
    return [...out];
  });
}

export async function previsualizar(page, datos, cfg) {
  await page.getByRole('button', { name: /previsualizar/i }).first().click();
  const fin = Date.now() + cfg.timeoutMs;
  let abierta = false;
  while (Date.now() < fin) {
    if (await visible(page.getByText('Visualización del DTE', { exact: true }))) {
      abierta = true;
      break;
    }
    const errores = await erroresFormulario(page);
    if (errores.length) throw new ErrorPortal(`El portal no aceptó el formulario: ${errores.join(' ')}`);
    await esperar(400);
  }
  if (!abierta) throw new ErrorPortal('No apareció la vista previa del documento.');
  await esperar(1500);
  const dialogo = dialogoVista(page);
  let texto = (await dialogo.count()) ? await dialogo.innerText().catch(() => '') : '';
  for (const f of page.frames()) {
    if (f !== page.mainFrame()) texto += `\n${await f.locator('body').innerText().catch(() => '')}`;
  }
  const revision = revisarVista(texto, datos);
  if (revision.verificada && revision.faltan.length) {
    throw new ErrorPortal(`La vista previa no muestra: ${revision.faltan.join(', ')}.`);
  }
  return revision;
}

export async function cerrarVista(page) {
  const dialogo = dialogoVista(page);
  const corregir = dialogo.getByRole('button', { name: 'Corregir', exact: true });
  if (await corregir.count()) await corregir.first().click();
  else await page.keyboard.press('Escape');
  await esperar(500);
}

// Si el portal pregunta "¿Está seguro de emitir…?" después de Emitir, confirma (una vez): la
// boleta ya fue aprobada en Odoo y el robot está en modo emitir.
async function confirmarSiPregunta(page) {
  const pregunta = page.locator('[role=dialog], [role=alertdialog], .modal, .swal2-popup')
    .filter({ hasText: /seguro|desea/i }).filter({ visible: true }).first();
  if (!(await pregunta.count())) return false;
  const boton = pregunta.getByRole('button', { name: /^\s*(s[ií]|aceptar|confirmar|emitir)\s*$/i }).first();
  if (!(await boton.count())) return false;
  await boton.click().catch(() => {});
  return true;
}

// Presiona Emitir en la vista previa y espera el folio. `marca.presionado` queda en true justo
// antes del clic: desde ahí, cualquier problema es "revisar en el portal", nunca reintentar.
export async function emitir(page, cfg, marca) {
  const dialogo = dialogoVista(page);
  const boton = (await dialogo.count())
    ? dialogo.getByRole('button', { name: 'Emitir', exact: true })
    : page.getByRole('button', { name: 'Emitir', exact: true }).last();
  await boton.first().waitFor({ state: 'visible' });
  const avisos = [];
  const oyente = (d) => {
    avisos.push(d.message());
    d.accept().catch(() => {});
  };
  page.on('dialog', oyente);
  try {
    marca.presionado = true;
    await boton.first().click();
    const fin = Date.now() + Math.max(cfg.timeoutMs * 2, 90000);
    let confirmada = false;
    while (Date.now() < fin) {
      await esperar(1000);
      const texto = `${await textoDe(page)}\n${avisos.join('\n')}`;
      const folio = extraerFolio(texto);
      if (folio) return { folio, texto: texto.slice(0, 2000) };
      if (/no se pudo emitir|error al emitir|rechazad/i.test(texto)) {
        throw new ErrorPortal(`El portal informó un problema al emitir: ${texto.match(/[^\n]*(no se pudo emitir|error al emitir|rechazad)[^\n]*/i)[0]}`);
      }
      if (!confirmada) confirmada = await confirmarSiPregunta(page);
    }
    return { folio: '', texto: '' };
  } finally {
    page.off('dialog', oyente);
  }
}

export async function cerrarAvisos(page) {
  for (const nombre of ['Aceptar', 'Cerrar', 'OK', 'Ok']) {
    const b = page.getByRole('button', { name: nombre, exact: true }).filter({ visible: true });
    if (await b.count()) {
      await b.first().click().catch(() => {});
      await esperar(300);
    }
  }
}

// ---------------------------------------------------------------------------
// Reportes (duplicados y confirmación del folio)
// ---------------------------------------------------------------------------
async function escribirFecha(page, texto, iso) {
  const loc = await campo(page, texto);
  const tipo = await loc.getAttribute('type').catch(() => '');
  const valor = tipo === 'date' ? iso : fechaPortal(iso);
  await loc.click();
  await loc.fill('');
  await loc.fill(valor);
  await loc.press('Escape').catch(() => {});
  await loc.press('Tab').catch(() => {});
  const puesto = await loc.inputValue().catch(() => '');
  if (isoDesdeTexto(puesto) !== iso) throw new ErrorPortal(`No pude poner "${texto}" ${fechaPortal(iso)} en Reportes (quedó "${puesto}").`);
}

async function leerTablaReporte(page) {
  return page.evaluate(() => {
    const norm = (s) => (s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
    const encabezados = (t) => {
      const fila = (t.tHead && t.tHead.rows[0]) || [...t.rows].find((tr) => tr.querySelector('th'));
      return fila ? [...fila.cells].map((c) => norm(c.innerText)) : [];
    };
    const tabla = [...document.querySelectorAll('table')].find((t) => {
      const cab = encabezados(t).join(' ');
      return cab.includes('folio') && cab.includes('rut');
    });
    if (!tabla) return null;
    const cab = encabezados(tabla);
    const idx = (re) => cab.findIndex((c) => re.test(c));
    const iTotal = (() => {
      const exacto = cab.findIndex((c) => /^(monto )?total$/.test(c));
      return exacto >= 0 ? exacto : idx(/total/);
    })();
    const col = { folio: idx(/^folio/), rut: idx(/rut/), fecha: idx(/fecha/), tipo: idx(/tipo/), estado: idx(/estado/) };
    const filas = [];
    for (const tr of tabla.rows) {
      if (tr.querySelector('th')) continue;
      const c = [...tr.querySelectorAll('td')].map((td) => td.innerText.trim());
      if (c.length < 3) continue;
      const v = (i) => (i >= 0 && i < c.length ? c[i] : '');
      filas.push({
        folio: v(col.folio), rut: v(col.rut), fecha: v(col.fecha), tipo: v(col.tipo),
        estado: v(col.estado), totalTexto: iTotal >= 0 ? v(iTotal) : null,
      });
    }
    return filas;
  });
}

export async function buscarEnReportes(page, cfg, { rut = '', folio = '', desde, hasta, monto = null }) {
  await irAReportes(page, cfg);
  if (rut) await escribir(await campo(page, 'Receptor (RUT o Nombre):'), rutSinPuntos(rut), 'Receptor (RUT o Nombre)');
  if (folio) await escribir(await campo(page, 'Folio:'), String(folio), 'Folio', { numero: true });
  if (monto !== null) {
    await escribir(await campo(page, 'Monto Desde:'), String(monto), 'Monto Desde', { numero: true });
    await escribir(await campo(page, 'Monto Hasta:'), String(monto), 'Monto Hasta', { numero: true });
  }
  if (desde) await escribirFecha(page, 'Fecha Desde:', desde);
  if (hasta) await escribirFecha(page, 'Fecha Hasta:', hasta);
  try {
    await elegir(page, await campo(page, 'Tipo DTE:'), /\b39\b|boleta (electr[oó]nica )?afecta/i, 'Tipo DTE');
  } catch (e) {
    if (!(e instanceof ErrorPortal)) throw e; // sin esa opción: se filtran las filas por tipo
  }
  await page.getByRole('button', { name: /mostrar reporte/i }).first().click();
  await page.waitForLoadState('networkidle', { timeout: 15000 }).catch(() => {});
  await esperar(1500);
  const filas = await leerTablaReporte(page);
  if (filas === null) throw new ErrorPortal('No encontré la tabla de Reportes.');
  return filas.map((f) => ({ ...f, total: f.totalTexto === null ? null : numeroDesdeTexto(f.totalTexto) }));
}
