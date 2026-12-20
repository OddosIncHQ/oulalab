// Reconocimiento del portal: deja en Odoo la estructura real de los formularios (etiquetas,
// campos, listas, botones) y una captura del formulario vacío, para ajustar el robot sin
// adivinar. No incluye datos de clientes: el formulario está vacío y de Reportes solo se
// guardan los filtros y los encabezados de la tabla (nunca sus filas).
import {
  abrirFormulario, ErrorPortal, irAReportes, marcarCasilla,
} from './portal.js';

function b64(texto) {
  return Buffer.from(texto, 'utf8').toString('base64');
}

export function archivoTexto(nombre, texto, mimetype = 'text/plain') {
  return { nombre, mimetype, datos: b64(texto) };
}

export async function captura(page, nombre, { pagina = false } = {}) {
  const buf = await page.screenshot({ type: 'jpeg', quality: 70, fullPage: pagina });
  return { nombre, mimetype: 'image/jpeg', datos: buf.toString('base64') };
}

// Elementos útiles para ubicar campos: etiqueta, tipo, atributos y posición. Sin valores de
// campos de texto; de las listas, sus opciones (son datos de la empresa: giros, direcciones).
async function volcar(page) {
  return page.evaluate(() => {
    const propio = (el) => [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ').replace(/\s+/g, ' ').trim();
    const ruta = (el) => {
      const partes = [];
      for (let e = el; e && e.nodeType === 1 && partes.length < 5; e = e.parentElement) {
        let p = e.tagName.toLowerCase();
        if (e.id) p += `#${e.id}`;
        else if (e.classList.length) p += `.${[...e.classList].slice(0, 2).join('.')}`;
        partes.unshift(p);
      }
      return partes.join(' > ');
    };
    const out = [];
    const sel = 'input, select, textarea, button, a, label, th, h1, h2, h3, h4, h5, h6, legend, '
      + '[role], [formcontrolname], [ng-reflect-name], span, div, p, small';
    for (const el of document.querySelectorAll(sel)) {
      if (el.closest('tbody')) continue; // filas de tablas: pueden tener datos de clientes
      const tag = el.tagName.toLowerCase();
      const r = el.getBoundingClientRect();
      const esControl = ['input', 'select', 'textarea', 'button'].includes(tag) || el.hasAttribute('role');
      const texto = propio(el);
      if (!esControl && (!texto || texto.length > 60) && tag !== 'label') continue;
      const d = {
        tag, texto, ruta: ruta(el),
        caja: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
        visible: r.width > 0 && r.height > 0,
      };
      for (const a of ['id', 'name', 'type', 'role', 'placeholder', 'for', 'formcontrolname', 'ng-reflect-name',
        'aria-label', 'aria-checked', 'readonly', 'disabled', 'class']) {
        if (el.hasAttribute(a)) d[a] = el.getAttribute(a).slice(0, 120);
      }
      if (tag === 'select') {
        d.opciones = [...el.options].slice(0, 40).map((o) => o.textContent.trim());
        d.elegida = el.selectedOptions[0] ? el.selectedOptions[0].textContent.trim() : '';
      }
      if (tag === 'input' && ['checkbox', 'radio'].includes(el.type)) d.marcada = el.checked;
      out.push(d);
    }
    return { ruta: location.pathname, titulo: document.title, elementos: out };
  });
}

export async function reconocer(page, cfg) {
  const archivos = [];
  const notas = [];
  const intentar = async (nombre, fn) => {
    try {
      await fn();
      notas.push(`OK ${nombre}`);
    } catch (e) {
      notas.push(`FALLÓ ${nombre}: ${e instanceof ErrorPortal ? e.message : (e.message || e).toString().split('\n')[0]}`);
    }
  };

  await intentar('abrir el formulario de boleta afecta (39)', () => abrirFormulario(page, cfg));
  archivos.push(await captura(page, 'formulario_inicial.jpg', { pagina: true }));
  await intentar('abrir "Datos Receptor"', () => marcarCasilla(page, 'Datos Receptor'));
  await intentar('marcar "Campos especiales"', () => marcarCasilla(page, 'Campos especiales'));
  await intentar('marcar "Agregar Referencia"', () => marcarCasilla(page, 'Agregar Referencia'));
  archivos.push(archivoTexto('formulario_boleta_39.json', JSON.stringify(await volcar(page), null, 1), 'application/json'));
  archivos.push(archivoTexto('formulario_boleta_39_aria.txt',
    await page.locator('body').ariaSnapshot().catch((e) => `sin árbol de accesibilidad: ${e.message}`)));
  archivos.push(await captura(page, 'formulario_abierto.jpg', { pagina: true }));

  await intentar('abrir Reportes', () => irAReportes(page, cfg));
  archivos.push(archivoTexto('reportes.json', JSON.stringify(await volcar(page), null, 1), 'application/json'));

  archivos.push(archivoTexto('notas.txt', notas.join('\n')));
  return { archivos, notas };
}
