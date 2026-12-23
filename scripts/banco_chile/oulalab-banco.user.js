// ==UserScript==
// @name         OulaLab · Banco de Chile → Odoo
// @namespace    https://github.com/OddosIncHQ/oulalab
// @version      1.0.1
// @description  Lee la tabla de movimientos de Banconexión 2.0 y manda a Odoo los que faltan. Solo lee la página: no hace clic en nada del banco.
// @match        https://portalempresas.bancochile.cl/*
// @run-at       document-idle
// @noframes
// @grant        GM.xmlHttpRequest
// @grant        GM_xmlhttpRequest
// @grant        GM.getValue
// @grant        GM.setValue
// @grant        GM.deleteValue
// @connect      odoo.com
// @connect      oulalab.com
// ==/UserScript==

// Sin @updateURL a propósito: este script corre en la página del banco, así que cada versión
// nueva se instala a mano, después de revisarla. La clave del banco nunca pasa por aquí: la
// persona entra al portal con su clave y su verificación; el panel solo lee la tabla que ve.

(function () {
  'use strict';

  const VERSION = '1.0.1';
  const MODELO = 'oulalab.banco.panel';
  const CUENTA_RE = /\b\d{2}-\d{3}-\d{5}-\d{2}\b/g;
  const MESES = ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic'];

  // -------------------------------------------------------------------------
  // Texto, fechas y montos
  // -------------------------------------------------------------------------
  function normal(texto) {
    return String(texto || '').normalize('NFKD').replace(/[\u0300-\u036f]/g, '')
      .replace(/\s+/g, ' ').trim().toLowerCase();
  }

  function textoDe(el) {
    return String((el && (el.innerText || el.textContent)) || '').replace(/\s+/g, ' ').trim();
  }

  const dos = (n) => String(n).padStart(2, '0');

  // '18/12/2026', '18-12-26', '18.12', '18 dic 2026' -> '2026-12-18' ('' si no es fecha)
  function fechaISO(texto, hoy = new Date()) {
    const t = normal(texto);
    let d; let m; let y;
    let match = t.match(/\b(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?\b/);
    if (match) {
      [d, m, y] = [Number(match[1]), Number(match[2]), match[3]];
    } else {
      match = t.match(/\b(\d{1,2})(?: de)? ([a-z]{3})[a-z]*\.?(?: de)?(?: (\d{2,4}))?\b/);
      if (!match || MESES.indexOf(match[2]) < 0) return '';
      [d, m, y] = [Number(match[1]), MESES.indexOf(match[2]) + 1, match[3]];
    }
    if (y === undefined) {
      y = hoy.getFullYear();
      if (m > hoy.getMonth() + 1) y -= 1; // diciembre visto en enero
    } else {
      y = Number(y);
      if (y < 100) y += 2000;
    }
    if (m < 1 || m > 12 || d < 1 || d > 31) return '';
    const f = new Date(Date.UTC(y, m - 1, d));
    if (f.getUTCMonth() !== m - 1) return '';
    return `${y}-${dos(m)}-${dos(d)}`;
  }

  // '$ 1.234.567' -> 1234567 · '1.234,56' -> 1234.56 · '1,234.56' -> 1234.56 · '(1.000)' -> -1000
  function monto(texto) {
    let s = String(texto || '').replace(/[\u2212\u2012-\u2015\ufe63\uff0d]/g, '-')
      .replace(/\s+/g, '').replace(/us\$|\$|clp|usd/gi, '');
    if (!s || /^-+$/.test(s)) return 0;
    // Si la celda trae una palabra (p. ej. «Cargo» para lectores de pantalla), vale el número.
    if (/[a-z]/i.test(s)) {
      const solo = s.match(/\(?-?\d[\d.,]*\)?-?/);
      if (!solo) return NaN;
      s = solo[0];
    }
    let negativo = false;
    if (/^\(.*\)$/.test(s)) { negativo = true; s = s.slice(1, -1); }
    if (s.startsWith('-')) { negativo = true; s = s.slice(1); }
    if (s.endsWith('-')) { negativo = true; s = s.slice(0, -1); }
    if (/,\d{1,2}$/.test(s)) s = s.replace(/\./g, '').replace(',', '.');
    else if (/\.\d{1,2}$/.test(s)) s = s.replace(/,/g, '');
    else s = s.replace(/[.,]/g, '');
    if (!/^\d+(\.\d+)?$/.test(s)) return NaN;
    const n = Number(s);
    return negativo ? -n : n;
  }

  // -------------------------------------------------------------------------
  // La tabla de movimientos (tabla HTML, grilla con roles o tabla de Angular Material)
  // -------------------------------------------------------------------------
  const COLUMNAS = [
    ['fecha', /^fecha|^dia\b/],
    ['documento', /documento|n[°º]\s*doc|^n[°º]$|^nro|numero|^serie/],
    ['cargo', /cargo|debito|egreso|giros?\b/],
    ['abono', /abono|credito|deposito|ingreso/],
    ['saldo', /saldo/],
    ['monto', /^monto|^importe/],
    ['descripcion', /descrip|detalle|glosa|concepto|movimiento|transaccion/],
  ];

  const MONTOS = ['cargo', 'abono', 'saldo', 'monto'];

  // Cada columna toma el primer encabezado que calza solo con ella. Un encabezado que calza con
  // dos columnas de montos es ambiguo y no se usa: en Banconexión la columna de los íconos se
  // llama «Abono Cargo» y le ganaba a «Cargos (CLP)», así que los cargos se leían vacíos.
  function mapaColumnas(encabezados) {
    const calces = encabezados.map((texto) => {
      const t = normal(texto);
      return COLUMNAS.filter(([, re]) => re.test(t)).map(([nombre]) => nombre);
    });
    const mapa = {};
    const usados = new Set();
    const elegir = (nombre, sirve) => {
      const i = calces.findIndex((c, j) => !usados.has(j) && c.includes(nombre) && sirve(c));
      if (i >= 0) { mapa[nombre] = i; usados.add(i); }
    };
    const unMonto = (c) => c.filter((n) => MONTOS.includes(n)).length <= 1;
    for (const [nombre] of COLUMNAS) elegir(nombre, (c) => c.length === 1);
    for (const [nombre] of COLUMNAS) if (mapa[nombre] === undefined) elegir(nombre, unMonto);
    return mapa;
  }

  function documentos() {
    const docs = [document];
    document.querySelectorAll('iframe').forEach((f) => {
      try {
        if (f.contentDocument && f.contentDocument.body) docs.push(f.contentDocument);
      } catch (e) { /* otro origen */ }
    });
    return docs;
  }

  function filasDeTabla(tabla) {
    const esHtml = tabla.tagName === 'TABLE';
    let encabezados = [];
    let filas = [];
    if (esHtml) {
      const cab = tabla.querySelector('thead tr') || tabla.querySelector('tr');
      encabezados = cab ? [...cab.children].map(textoDe) : [];
      filas = [...tabla.querySelectorAll('tbody tr, tr')].filter((tr) => tr !== cab && !tr.querySelector('th'))
        .map((tr) => [...tr.children].map(textoDe));
    } else {
      encabezados = [...tabla.querySelectorAll('[role=columnheader]')].map(textoDe);
      filas = [...tabla.querySelectorAll('[role=row]')]
        .filter((r) => r.querySelector('[role=cell],[role=gridcell]'))
        .map((r) => [...r.querySelectorAll('[role=cell],[role=gridcell]')].map(textoDe));
    }
    return { encabezados, filas: [...new Set(filas.map((f) => JSON.stringify(f)))].map((f) => JSON.parse(f)) };
  }

  // Movimientos de una tabla, más cuántas filas tenían fecha (para avisar si se pierden filas).
  function leerUna(tabla) {
    const { encabezados, filas } = filasDeTabla(tabla);
    const mapa = mapaColumnas(encabezados);
    const sirve = mapa.fecha !== undefined
      && (mapa.monto !== undefined || mapa.cargo !== undefined || mapa.abono !== undefined);
    const movimientos = [];
    let conFecha = 0;
    if (sirve) {
      for (const celdas of filas) {
        const valor = (col) => (mapa[col] === undefined ? '' : (celdas[mapa[col]] || ''));
        const fecha = fechaISO(valor('fecha'));
        if (!fecha) continue;
        conFecha += 1;
        let cargo = Math.abs(monto(valor('cargo')) || 0);
        let abono = Math.abs(monto(valor('abono')) || 0);
        if (mapa.monto !== undefined && !cargo && !abono) {
          const m = monto(valor('monto')) || 0;
          if (m < 0) cargo = -m; else abono = m;
        }
        if (!cargo && !abono) continue; // saldo inicial, totales
        const saldo = mapa.saldo === undefined ? null : monto(valor('saldo'));
        movimientos.push({
          fecha,
          descripcion: valor('descripcion').slice(0, 200),
          documento: valor('documento').replace(/[^0-9A-Za-z]/g, '').slice(0, 40),
          cargo,
          abono,
          saldo: Number.isFinite(saldo) ? saldo : null,
        });
      }
    }
    return { sirve, mapa, encabezados, filas, movimientos, conFecha };
  }

  function leerTabla() {
    let mejor = null;
    for (const doc of documentos()) {
      for (const tabla of doc.querySelectorAll('table, [role=table], [role=grid]')) {
        if (tabla.closest('#oulalab-banco') || !tabla.getClientRects().length) continue; // oculta
        const r = leerUna(tabla);
        if (!r.sirve) continue;
        if (!mejor || r.movimientos.length > mejor.movimientos.length) {
          mejor = { tabla, doc: tabla.ownerDocument, movimientos: r.movimientos, conFecha: r.conFecha,
            columnas: Object.keys(r.mapa) };
        }
      }
    }
    return mejor;
  }

  // La cuenta que muestra la página: la última que aparece antes de la tabla (el selector de
  // cuenta suele estar arriba); si no hay ninguna antes, la primera de la página.
  function cuentaVisible(lectura) {
    const doc = (lectura && lectura.doc) || document;
    if (!doc.body) return '';
    const caminante = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT);
    let antes = '';
    let primera = '';
    let nodo = caminante.nextNode();
    while (nodo) {
      if (lectura && lectura.tabla.contains(nodo)) break;
      if (!nodo.parentElement || !nodo.parentElement.closest('#oulalab-banco')) {
        const hallados = String(nodo.nodeValue || '').match(CUENTA_RE);
        if (hallados) {
          antes = hallados[hallados.length - 1];
          primera = primera || hallados[0];
        }
      }
      nodo = caminante.nextNode();
    }
    if (antes) return antes;
    const todo = textoDe(doc.body).match(CUENTA_RE);
    return primera || (todo ? todo[0] : '');
  }

  function monedaVisible(lectura) {
    const doc = (lectura && lectura.doc) || document;
    const texto = normal(textoDe(doc.body)).slice(0, 20000);
    const cuenta = cuentaVisible(lectura);
    const cerca = cuenta ? texto.slice(Math.max(0, texto.indexOf(cuenta) - 80), texto.indexOf(cuenta) + 120) : '';
    return /\busd\b|us\$|dolar/.test(cerca) ? 'USD' : 'CLP';
  }

  // Cómo está armada la página, sin montos ni glosas, para ajustar el panel desde Odoo.
  function estructura() {
    const tablas = [];
    documentos().forEach((doc, n) => {
      doc.querySelectorAll('table, [role=table], [role=grid]').forEach((t) => {
        if (t.closest('#oulalab-banco')) return;
        const r = leerUna(t);
        const forma = (texto) => normal(texto).replace(/[0-9]/g, '9').replace(/[a-z]/g, 'a').slice(0, 30);
        tablas.push({
          marco: n, etiqueta: t.tagName.toLowerCase(), rol: t.getAttribute('role') || '',
          visible: t.getClientRects().length > 0,
          clases: String(t.className || '').split(/\s+/).slice(0, 4).join(' '),
          encabezados: r.encabezados.map((e) => e.slice(0, 40)).slice(0, 15),
          columnas: r.mapa, filas: r.filas.length, celdas: r.filas[0] ? r.filas[0].length : 0,
          conFecha: r.conFecha, leidas: r.movimientos.length,
          formas: r.filas.slice(0, 4).map((f) => f.map(forma)),
        });
      });
    });
    const cuentas = (textoDe(document.body).match(CUENTA_RE) || [])
      .map((c) => `${c.slice(0, 6)}…${c.slice(-2)}`);
    return {
      version: VERSION, ruta: location.pathname, hash: location.hash.slice(0, 80),
      iframes: [...document.querySelectorAll('iframe')].map((f) => {
        let mismo = false;
        try { mismo = Boolean(f.contentDocument); } catch (e) { mismo = false; }
        return { mismoOrigen: mismo };
      }),
      tablas, cuentas: [...new Set(cuentas)].slice(0, 10),
      grillasSinRol: document.querySelectorAll('mat-table, .mat-mdc-table, .ag-root, .datatable').length,
    };
  }

  // -------------------------------------------------------------------------
  // Odoo: API JSON-2 (/json/2/<modelo>/<método>) con la API Key como bearer
  // -------------------------------------------------------------------------
  async function leerConfig() {
    return {
      url: String(await GM.getValue('odoo_url', '') || ''),
      apiKey: String(await GM.getValue('odoo_api_key', '') || ''),
      db: String(await GM.getValue('odoo_db', '') || ''),
    };
  }

  const SIN_RED = 'Revisa internet y que la extensión de userscripts tenga permiso para el sitio de Odoo.';

  // Pedido a otro sitio por la extensión: unas devuelven una promesa y otras avisan por
  // onload/onerror; vale la primera respuesta.
  function pedir(detalles) {
    return new Promise((resolve, reject) => {
      let listo = false;
      const una = (fn) => (valor) => {
        if (!listo) { listo = true; fn(valor); }
      };
      const ok = una(resolve);
      const mal = una(reject);
      const conGM = typeof GM !== 'undefined' && GM && typeof GM.xmlHttpRequest === 'function';
      // eslint-disable-next-line camelcase
      if (!conGM && typeof GM_xmlhttpRequest !== 'function') {
        mal(new Error('la extensión de userscripts no permite pedir datos a otros sitios'));
        return;
      }
      const completo = {
        ...detalles,
        onload: ok,
        onerror: (e) => mal(e && (e.error || e.message) ? e : new Error('error de red')),
        ontimeout: () => mal(new Error('Odoo tardó demasiado en responder')),
        onabort: () => mal(new Error('pedido cancelado')),
      };
      let r;
      try {
        // eslint-disable-next-line camelcase, no-undef
        r = conGM ? GM.xmlHttpRequest(completo) : GM_xmlhttpRequest(completo);
      } catch (e) {
        mal(e);
        return;
      }
      if (r && typeof r.then === 'function') r.then(ok, mal);
    });
  }

  async function odoo(metodo, params = {}) {
    const cfg = await leerConfig();
    if (!cfg.url || !cfg.apiKey) throw new Error('Falta conectar el panel con Odoo (botón ⚙︎).');
    const headers = { 'Content-Type': 'application/json; charset=utf-8', Authorization: `bearer ${cfg.apiKey}` };
    if (cfg.db) headers['X-Odoo-Database'] = cfg.db;
    let res;
    try {
      res = await pedir({
        method: 'POST', url: `${cfg.url}/json/2/${MODELO}/${metodo}`, headers, data: JSON.stringify(params), timeout: 120000,
      });
    } catch (e) {
      throw new Error(`Sin conexión con Odoo (${(e && (e.error || e.message)) || 'red'}). ${SIN_RED}`);
    }
    const status = Number(res && res.status) || 0;
    let texto = res ? (res.responseText ?? res.response) : '';
    if (texto && typeof texto !== 'string') texto = JSON.stringify(texto);
    let cuerpo = null;
    try { cuerpo = texto ? JSON.parse(texto) : null; } catch (e) { cuerpo = null; }
    if (status >= 200 && status < 300) return cuerpo;
    const mensaje = cuerpo && (cuerpo.message || (cuerpo.error && (cuerpo.error.message || (cuerpo.error.data && cuerpo.error.data.message))));
    if (status === 0) throw new Error(`Sin conexión con Odoo. ${SIN_RED}`);
    if (status === 401) throw new Error('Odoo no aceptó la API Key (venció o quedó mal copiada). Crea otra en Odoo y guárdala con el botón ⚙︎.');
    if ([502, 503, 504].includes(status)) throw new Error(`Odoo no responde (HTTP ${status}, quizás se está actualizando). Intenta en un minuto.`);
    if (status === 404 && !mensaje) throw new Error('Odoo no tiene el panel del banco: actualiza el módulo oulalab_buk_sii_import.');
    throw new Error(mensaje ? `Odoo: ${mensaje}` : `Odoo respondió HTTP ${status}.`);
  }

  // -------------------------------------------------------------------------
  // Panel
  // -------------------------------------------------------------------------
  const peso = (n, moneda) => (moneda === 'USD'
    ? `US$ ${Number(n).toLocaleString('es-CL', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
    : `$ ${Math.round(Number(n)).toLocaleString('es-CL')}`);
  const fechaCorta = (iso) => (iso ? `${iso.slice(8, 10)}-${iso.slice(5, 7)}` : '');
  const escapar = (t) => String(t ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[c]);

  const ui = {
    raiz: null, caja: null, cfg: { url: '', apiKey: '', db: '' }, config: false,
    enviando: false, resultado: null, error: '', aviso: '', minimizado: false, ultimaFirma: '',
  };

  const CSS = `
    :host { all: initial; }
    .caja { position: fixed; left: 16px; bottom: 16px; z-index: 2147483646; width: 330px;
      font: 13px/1.4 -apple-system, "Segoe UI", Roboto, Arial, sans-serif; color: #1d1d1f;
      background: #fff; border: 1px solid #d0d0d7; border-radius: 12px;
      box-shadow: 0 6px 24px rgba(0,0,0,.18); padding: 12px; }
    .caja.min { width: auto; padding: 6px 10px; }
    .cab { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
    .cab b { flex: 1; font-size: 13px; }
    .icono { border: 0; background: none; cursor: pointer; font-size: 15px; padding: 2px 4px; color: #555; }
    .estado { margin: 6px 0; }
    .ok { color: #137333; } .ojo { color: #b06000; } .mal { color: #c5221f; }
    .boton { width: 100%; margin-top: 6px; padding: 8px; border: 0; border-radius: 8px;
      background: #e4007c; color: #fff; font-weight: 600; cursor: pointer; font-size: 13px; }
    .boton[disabled] { background: #c9c9cf; cursor: default; }
    .enlace { border: 0; background: none; color: #555; text-decoration: underline; cursor: pointer;
      padding: 0; margin-top: 8px; font-size: 12px; }
    label { display: block; margin-top: 6px; font-size: 12px; color: #444; }
    input { width: 100%; box-sizing: border-box; padding: 6px; border: 1px solid #c9c9cf; border-radius: 6px;
      font-size: 13px; margin-top: 2px; }
    .chico { font-size: 12px; color: #555; }
  `;

  function render() {
    const c = ui.cfg;
    const lectura = leerTabla();
    const cuenta = cuentaVisible(lectura);
    const moneda = monedaVisible(lectura);
    const n = lectura ? lectura.movimientos.length : 0;
    let cuerpo = '';
    if (ui.minimizado) {
      ui.caja.className = 'caja min';
      ui.caja.innerHTML = `<div class="cab"><b>OulaLab · Banco</b><button class="icono" data-accion="abrir" title="Abrir">▴</button></div>`;
      return;
    }
    ui.caja.className = 'caja';
    if (ui.config || !c.url || !c.apiKey) {
      cuerpo = `
        <div class="chico">Conecta el panel con Odoo. Usa una API Key de Odoo (Preferencias → Seguridad de la cuenta).</div>
        <label>Dirección de Odoo<input data-campo="url" placeholder="https://tuempresa.odoo.com" value="${escapar(c.url)}"></label>
        <label>API Key de Odoo<input data-campo="apiKey" type="password"
          placeholder="${c.apiKey ? 'Guardada (escribe otra para cambiarla)' : 'Pégala aquí'}"></label>
        <label>Base de datos (solo si Odoo lo pide)<input data-campo="db" value="${escapar(c.db)}"></label>
        ${ui.error ? `<div class="estado mal">${escapar(ui.error)}</div>` : ''}
        <button class="boton" data-accion="guardar">Guardar</button>
        ${c.url && c.apiKey ? '<button class="enlace" data-accion="cerrar_config">Volver</button> · <button class="enlace" data-accion="olvidar">Borrar la API Key de este navegador</button>' : ''}`;
    } else {
      let estado = '';
      if (!lectura) {
        estado = '<div class="estado">Abre <b>Movimientos de cuentas</b> y elige la cuenta: el panel lee la tabla que ves.</div>';
      } else if (!n) {
        estado = '<div class="estado">La tabla no muestra movimientos con fecha y monto.</div>';
      } else {
        const fechas = lectura.movimientos.map((m) => m.fecha).sort();
        const perdidas = (lectura.conFecha || n) - n;
        estado = `<div class="estado">Cuenta <b>${escapar(cuenta || '¿?')}</b> (${moneda}) · ${n} movimiento(s) del ${fechaCorta(fechas[0])} al ${fechaCorta(fechas[fechas.length - 1])}.
          ${perdidas > 0 ? `<div class="ojo">Ojo: ${perdidas} fila(s) con fecha no tienen monto que el panel entienda. Manda el diagnóstico antes de enviar.</div>` : ''}
          <div class="chico">Si la tabla tiene varias páginas, envía cada una: Odoo no repite los que ya tiene.</div></div>`;
      }
      let resultado = '';
      if (ui.error) resultado = `<div class="estado mal">${escapar(ui.error)}</div>`;
      else if (ui.aviso) resultado = `<div class="estado ok">${escapar(ui.aviso)}</div>`;
      else if (ui.resultado) resultado = vistaResultado(ui.resultado, moneda);
      cuerpo = `${estado}${resultado}
        <button class="boton" data-accion="enviar" ${!n || !cuenta || ui.enviando ? 'disabled' : ''}>
          ${ui.enviando ? 'Enviando…' : 'Enviar a Odoo'}</button>
        <button class="enlace" data-accion="diagnostico">No lee bien la tabla: mandar diagnóstico</button>`;
    }
    ui.caja.innerHTML = `<div class="cab"><b>OulaLab · Banco → Odoo</b>
      <button class="icono" data-accion="config" title="Conexión con Odoo">⚙︎</button>
      <button class="icono" data-accion="minimizar" title="Minimizar">▾</button></div>${cuerpo}`;
  }

  function vistaResultado(r, moneda) {
    if (!r.ok && !r.nuevos && r.mensaje) return `<div class="estado mal">${escapar(r.mensaje)}</div>`;
    const partes = [`<div class="estado ${r.errores && r.errores.length ? 'ojo' : 'ok'}">
      ${escapar(r.diario || 'Odoo')}: <b>${r.nuevos}</b> nuevo(s), ${r.repetidos} ya estaban.</div>`];
    if (r.errores && r.errores.length) {
      partes.push(`<div class="estado ojo chico">No se cargaron ${r.errores.length}: ${escapar(r.errores.slice(0, 3).join(' · '))}</div>`);
    }
    if (r.calza === true) {
      partes.push(`<div class="estado ok">Saldo al ${fechaCorta(r.fecha_saldo)}: igual al del banco (${peso(r.saldo_banco, moneda)}).</div>`);
    } else if (r.calza === false) {
      const dif = Number(r.saldo_odoo) - Number(r.saldo_banco);
      partes.push(`<div class="estado ojo">Saldo al ${fechaCorta(r.fecha_saldo)}: banco ${peso(r.saldo_banco, moneda)}, Odoo ${peso(r.saldo_odoo, moneda)}
        (diferencia ${peso(dif, moneda)}). Faltan movimientos anteriores o sobra alguno.</div>`);
    }
    return partes.join('');
  }

  async function enviar() {
    const lectura = leerTabla();
    const cuenta = cuentaVisible(lectura);
    if (!lectura || !lectura.movimientos.length || !cuenta || ui.enviando) return;
    ui.enviando = true; ui.error = ''; ui.aviso = ''; ui.resultado = null;
    render();
    try {
      ui.resultado = await odoo('panel_importar', {
        cuenta, movimientos: lectura.movimientos, moneda: monedaVisible(lectura),
      });
      if (ui.resultado && !ui.resultado.ok && ui.resultado.mensaje && !ui.resultado.nuevos) {
        ui.error = ui.resultado.mensaje;
        ui.resultado = null;
      }
    } catch (e) {
      ui.error = e.message;
    } finally {
      ui.enviando = false;
      render();
    }
  }

  async function diagnostico() {
    ui.error = ''; ui.aviso = ''; ui.resultado = null;
    try {
      await odoo('panel_diagnostico', { datos: estructura(), mensaje: `Panel ${VERSION}` });
      ui.aviso = 'Diagnóstico enviado a Odoo (sin montos ni glosas). Avísale a quien ajusta el panel.';
    } catch (e) {
      ui.error = e.message;
    }
    render();
  }

  async function accion(nombre) {
    if (nombre === 'enviar') return enviar();
    if (nombre === 'diagnostico') return diagnostico();
    if (nombre === 'config') { ui.config = true; return render(); }
    if (nombre === 'cerrar_config') { ui.config = false; return render(); }
    if (nombre === 'minimizar' || nombre === 'abrir') {
      ui.minimizado = nombre === 'minimizar';
      await GM.setValue('panel_min', ui.minimizado);
      return render();
    }
    if (nombre === 'olvidar') {
      await GM.deleteValue('odoo_api_key');
      ui.cfg.apiKey = '';
      return render();
    }
    if (nombre === 'guardar') {
      const campo = (n) => (ui.caja.querySelector(`[data-campo="${n}"]`) || {}).value || '';
      const url = campo('url').trim().replace(/\/+$/, '');
      if (!/^https:\/\/[^/]+$/.test(url)) {
        ui.error = 'La dirección de Odoo debe ser https://algo (sin nada después).';
        ui.config = true;
        return render();
      }
      await GM.setValue('odoo_url', url);
      if (campo('apiKey').trim()) await GM.setValue('odoo_api_key', campo('apiKey').trim());
      await GM.setValue('odoo_db', campo('db').trim());
      ui.cfg = await leerConfig();
      ui.config = false;
      ui.error = '';
      return render();
    }
    return null;
  }

  async function iniciar() {
    if (document.getElementById('oulalab-banco')) return;
    const host = document.createElement('div');
    host.id = 'oulalab-banco';
    document.documentElement.appendChild(host);
    ui.raiz = host.attachShadow({ mode: 'open' });
    const estilo = document.createElement('style');
    estilo.textContent = CSS;
    ui.caja = document.createElement('div');
    ui.raiz.append(estilo, ui.caja);
    ui.cfg = await leerConfig();
    ui.minimizado = Boolean(await GM.getValue('panel_min', false));
    ui.caja.addEventListener('click', (ev) => {
      const boton = ev.target.closest('[data-accion]');
      if (boton) accion(boton.getAttribute('data-accion'));
    });
    render();
    // La página es una aplicación que cambia sin recargar: se vuelve a leer cada 2 s, sin
    // redibujar mientras se escribe en la configuración ni si nada cambió.
    setInterval(() => {
      if (ui.config || ui.enviando || ui.minimizado) return;
      const lectura = leerTabla();
      const firma = JSON.stringify([cuentaVisible(lectura), lectura && lectura.movimientos.length,
        lectura && lectura.movimientos[0]]);
      if (firma !== ui.ultimaFirma) {
        if (ui.ultimaFirma) { ui.resultado = null; ui.error = ''; ui.aviso = ''; }
        ui.ultimaFirma = firma;
        render();
      }
    }, 2000);
  }

  // Solo en las pruebas (la página de prueba define __PRUEBA_BANCO): funciones a mano.
  if (typeof window !== 'undefined' && window.__PRUEBA_BANCO) {
    window.__oulalabBanco = { fechaISO, monto, mapaColumnas, leerTabla, cuentaVisible, monedaVisible, estructura };
  }
  iniciar();
}());
