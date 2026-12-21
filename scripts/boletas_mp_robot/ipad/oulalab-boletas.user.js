// ==UserScript==
// @name         OulaLab · Asistente de boletas MP
// @namespace    https://github.com/OddosIncHQ/oulalab
// @version      1.1.2
// @description  Llena el formulario del portal de boletas de Mercado Pago con las boletas aprobadas en Odoo. Tú presionas Emitir; el folio y la boleta en PDF vuelven a Odoo.
// @match        https://gestion-boletas-mercadopago.qpos.cl/*
// @run-at       document-idle
// @inject-into  content
// @noframes
// @grant        GM.xmlHttpRequest
// @grant        GM_xmlhttpRequest
// @grant        GM.getValue
// @grant        GM.setValue
// @grant        GM.deleteValue
// @connect      odoo.com
// @connect      *
// @updateURL    https://raw.githubusercontent.com/OddosIncHQ/oulalab/main/scripts/boletas_mp_robot/ipad/oulalab-boletas.meta.js
// @downloadURL  https://raw.githubusercontent.com/OddosIncHQ/oulalab/main/scripts/boletas_mp_robot/ipad/oulalab-boletas.user.js
// ==/UserScript==

// Asistente de boletas (modo "Asistido" del robot de boletas en Odoo). Corre dentro del portal de
// boletas, con la sesión de Mercado Pago de la persona: en el iPad, en Safari con la app
// Userscripts; en un PC, en Chrome o Edge con Tampermonkey (o Violentmonkey).
//
// 1. Pide a Odoo las boletas aprobadas (API JSON-2, con una API Key guardada en el navegador).
// 2. "Llenar": Odoo la marca "Emitiendo" y el panel completa el formulario igual que el robot
//    (cada campo por su etiqueta visible) y compara el total con Odoo.
// 3. La persona revisa y presiona Previsualizar y Emitir en el portal. El asistente nunca emite.
// 4. Al emitir, el portal muestra la boleta en la ventana "Visualización del DTE" (un PDF). El
//    panel manda ese PDF a Odoo, que lee el folio, la fecha, los RUT y el total y, si calzan,
//    escribe el folio en el borrador, lo publica y le adjunta el PDF. Si algo no calza, el panel
//    muestra el motivo y el folio para registrarlo a mano (el PDF se adjunta igual).
//
// Las reglas para ubicar campos y leer el folio son las de src/portal.js y src/formato.js.
(function () {
  'use strict';

  if (window.top !== window.self) return;
  if (document.documentElement.dataset.oulalabAsistente) return;
  document.documentElement.dataset.oulalabAsistente = '1';

  const VERSION = '1.1.2';
  const MODELO = 'oulalab.boleta.robot';
  const CLAVE_ESTADO = 'oulalab_asistente';
  const CLAVE_DIAGNOSTICO = 'oulalab_asistente_diagnostico';
  const ESPERA_FOLIO_MS = 3 * 60 * 1000;
  // Listas que el portal carga después de mostrar el formulario ("Medio de Pago" llega vacía).
  const ESPERA_LISTA_MS = 10 * 1000;
  // "Pago Electrónico": el portal también tiene "Transferencia Electrónica".
  const MEDIO_DE_PAGO = /^pago electr/i;
  const ACENTO = '#d81b60';

  // -------------------------------------------------------------------------
  // Formato (mismas reglas que src/formato.js)
  // -------------------------------------------------------------------------
  const esperar = (ms) => new Promise((r) => setTimeout(r, ms));

  function normalizar(texto) {
    return String(texto ?? '')
      .normalize('NFD').replace(/[\u0300-\u036f]/g, '')
      .toLowerCase().replace(/\s+/g, ' ').trim();
  }

  function numeroDesdeTexto(texto) {
    const limpio = String(texto ?? '').replace(/[^\d,.-]/g, '');
    if (!/\d/.test(limpio)) return null;
    let s = limpio;
    if (s.includes(',')) s = s.replace(/\./g, '').replace(',', '.');
    else if (/^-?\d{1,3}(\.\d{3})+$/.test(s)) s = s.replace(/\./g, '');
    const n = Number(s);
    return Number.isFinite(n) ? n : null;
  }

  function montoTexto(n) {
    return Math.round(Number(n) || 0).toLocaleString('es-CL').replace(/,/g, '.');
  }

  function textoPorcentaje(pct) {
    if (!pct) return '';
    return String(Number(Number(pct).toFixed(2))).replace('.', ',');
  }

  function rutSinPuntos(rut) {
    const s = String(rut || '').toUpperCase().replace(/[^0-9K]/g, '');
    if (s.length < 2) return '';
    return `${s.slice(0, -1)}-${s.slice(-1)}`;
  }

  // Folios que muestra el texto: "folio N° 17046", "Folio: 17046" o "BOLETA ELECTRÓNICA N° 17046"
  // (la vista previa dice "N° 0": no cuenta; un "N°" suelto tampoco, puede ser de una dirección).
  function foliosEn(texto) {
    const s = String(texto || '');
    const out = [];
    const patrones = [
      /folio\s*(?:n[°ºo.]*\s*)?:?\s*(\d{3,9})\b/gi,
      /boleta\s+electr[óo]nica\s*(?:afecta\s*)?N\s*[°º.]?\s*(\d{1,9})\b/gi,
    ];
    for (const re of patrones) {
      for (const m of s.matchAll(re)) {
        const n = Number(m[1]);
        if (n > 0 && !out.includes(String(n))) out.push(String(n));
      }
    }
    return out;
  }

  // Números de la boleta que podrían confundirse con un folio (referencia del contrato).
  function numerosPropios(datos) {
    const out = new Set();
    const ref = (datos && datos.referencia) || {};
    for (const v of [ref.folio, ref.codigo]) {
      const d = String(v || '').replace(/\D/g, '');
      if (d && Number(d) > 0) out.add(String(Number(d)));
    }
    return [...out];
  }

  const h = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));

  function base64Utf8(texto) {
    const bytes = new TextEncoder().encode(texto);
    let bin = '';
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    return btoa(bin);
  }

  class ErrorPortal extends Error {}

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

  // Pedido a otro sitio por la extensión. Unas extensiones devuelven una promesa y otras avisan por
  // onload/onerror (Tampermonkey en algunas versiones): se atienden las dos formas y vale la
  // primera respuesta.
  function pedir(detalles) {
    return new Promise((resolve, reject) => {
      let listo = false;
      const una = (fn) => (valor) => {
        if (!listo) {
          listo = true;
          fn(valor);
        }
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
    if (!cfg.url || !cfg.apiKey) throw new Error('Falta conectar el asistente con Odoo (botón ⚙︎).');
    const headers = { 'Content-Type': 'application/json; charset=utf-8', Authorization: `bearer ${cfg.apiKey}` };
    if (cfg.db) headers['X-Odoo-Database'] = cfg.db;
    let res;
    try {
      res = await pedir({
        method: 'POST', url: `${cfg.url}/json/2/${MODELO}/${metodo}`, headers, data: JSON.stringify(params), timeout: 60000,
      });
    } catch (e) {
      throw new Error(`Sin conexión con Odoo (${(e && (e.error || e.message)) || 'red'}). ${SIN_RED}`);
    }
    const status = Number(res && res.status) || 0;
    let texto = res ? (res.responseText ?? res.response) : '';
    if (texto && typeof texto !== 'string') texto = JSON.stringify(texto);
    let cuerpo = null;
    try { cuerpo = texto ? JSON.parse(texto) : null; } catch { cuerpo = null; }
    if (status >= 200 && status < 300) return cuerpo;
    const mensaje = cuerpo && (cuerpo.message || (cuerpo.error && (cuerpo.error.message || (cuerpo.error.data && cuerpo.error.data.message))));
    if (status === 0) throw new Error(`Sin conexión con Odoo. ${SIN_RED}`);
    if (status === 401) throw new Error('Odoo no aceptó la API Key (venció o quedó mal copiada). Crea otra en Odoo y guárdala con el botón ⚙︎.');
    if ([502, 503, 504].includes(status)) throw new Error(`Odoo no responde (HTTP ${status}, quizás se está actualizando). Intenta en un minuto.`);
    if (status === 404 && !mensaje) throw new Error('Odoo no tiene el asistente: revisa la dirección de Odoo o actualiza el módulo de boletas.');
    throw new Error(mensaje ? `Odoo: ${mensaje}` : `Odoo respondió HTTP ${status}.`);
  }

  // -------------------------------------------------------------------------
  // Estado de la boleta en curso (por pestaña: sobrevive a recargas del portal)
  // -------------------------------------------------------------------------
  const estado = {
    leer(clave = CLAVE_ESTADO) {
      try { return JSON.parse(sessionStorage.getItem(clave) || 'null'); } catch { return null; }
    },
    guardar(valor, clave = CLAVE_ESTADO) {
      try {
        if (valor) sessionStorage.setItem(clave, JSON.stringify(valor));
        else sessionStorage.removeItem(clave);
      } catch { /* sin almacenamiento: solo dura esta página */ }
    },
  };

  // -------------------------------------------------------------------------
  // Portal: ubicar etiquetas y controles (como src/portal.js, en el DOM)
  // -------------------------------------------------------------------------
  const NO_TEXTO = 'not(self::script or self::style or self::option or self::title or self::noscript)';

  function xpLiteral(s) {
    if (!s.includes("'")) return `'${s}'`;
    if (!s.includes('"')) return `"${s}"`;
    return `concat('${s.split("'").join(`', "'", '`)}')`;
  }

  function xpTexto(texto) {
    return `//*[${NO_TEXTO}][text()[normalize-space(.)=${xpLiteral(texto)}]]`;
  }

  function xpTodos(xp) {
    const r = document.evaluate(xp, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
    const out = [];
    for (let i = 0; i < r.snapshotLength; i++) out.push(r.snapshotItem(i));
    return out;
  }

  function esVisible(el) {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  }

  // Texto propio de un elemento: sus nodos de texto directos (no los de sus hijos).
  function textoPropio(el) {
    let s = '';
    for (const n of el.childNodes) if (n.nodeType === 3) s += ` ${n.textContent}`;
    return s.replace(/\s+/g, ' ').trim();
  }

  const SIN_TEXTO = new Set(['SCRIPT', 'STYLE', 'OPTION', 'TITLE', 'NOSCRIPT', 'TEMPLATE']);

  // Elementos visibles cuyo texto propio es uno de `textos` (sin distinguir mayúsculas ni tildes),
  // en el orden del documento; con `despues`, solo los que vienen después de ese elemento.
  function conTexto(textos, despues = null) {
    const buscados = new Set([].concat(textos).map(normalizar));
    const out = [];
    for (const el of document.body.querySelectorAll('*')) {
      if (SIN_TEXTO.has(el.tagName)) continue;
      if (despues && (despues.contains(el)
        || !(despues.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING))) continue;
      const propio = textoPropio(el);
      if (propio && buscados.has(normalizar(propio)) && esVisible(el)) out.push(el);
    }
    return out;
  }

  // `texto` puede ser una lista de nombres posibles; `despuesDe`, el título de la sección.
  async function etiqueta(texto, { despuesDe = '', ultima = false } = {}) {
    for (let i = 0; i < 15; i++) { // hasta 3 s: algunas secciones aparecen después
      const ancla = despuesDe ? conTexto(despuesDe)[0] : null;
      if (!despuesDe || ancla) {
        const todas = conTexto(texto, ancla);
        if (todas.length) return ultima ? todas[todas.length - 1] : todas[0];
      }
      await esperar(200);
    }
    const nombre = [].concat(texto)[0];
    throw new ErrorPortal(`No encontré "${nombre}"${despuesDe ? ` en "${[].concat(despuesDe).pop()}"` : ''} en el portal.`);
  }

  const SEL_CASILLA = 'input[type=checkbox], [role=switch], [role=checkbox]';
  // Listas de Telerik (el portal real): un recuadro con el texto elegido, un <select> oculto que
  // nunca tiene opciones y una lista emergente que aparece al tocar el recuadro.
  const SEL_LISTA_K = '.k-dropdown, .k-dropdownlist, .k-combobox, .k-picker';
  const SEL_CAMPO = 'input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=button])'
    + ':not([type=submit]):not([type=file]), select, textarea, [role=combobox], [contenteditable=true], '
    + SEL_LISTA_K;
  const SEL_OPCION = '[role=option], .k-item, .k-list-item, .ng-option, .select2-results__option, .dropdown-item, '
    + '.p-dropdown-item, mat-option, .mat-option, .mat-mdc-option';

  const aControl = (el) => (el && el.closest(SEL_LISTA_K)) || el;

  function esLista(el) {
    return el.tagName === 'SELECT' || el.matches(SEL_LISTA_K) || ['combobox', 'listbox'].includes(el.getAttribute('role'));
  }

  // El control de una etiqueta: el de <label for>, el que está dentro, o por posición (un campo
  // está justo debajo de su etiqueta y alineado a la izquierda; una casilla es la más cercana).
  function controlDe(lab, tipo) {
    const sel = tipo === 'casilla' ? SEL_CASILLA : SEL_CAMPO;
    const r0 = lab.getBoundingClientRect();
    const caja = (el) => {
      let e = el;
      for (let i = 0; e && i < 3; i++, e = e.parentElement) {
        const r = e.getBoundingClientRect();
        if (r.width > 0 && r.height > 0) return r;
      }
      return null;
    };
    const porFor = lab.htmlFor ? document.getElementById(lab.htmlFor) : null;
    const directo = [porFor, lab.querySelector(sel)]
      .find((el) => el && el.matches(sel) && (tipo === 'casilla' || esVisible(el)));
    if (directo) return tipo === 'casilla' ? directo : aControl(directo);
    let candidatos = [...document.querySelectorAll(sel)];
    if (tipo !== 'casilla') candidatos = candidatos.filter(esVisible);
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
    return tipo === 'casilla' ? mejor : aControl(mejor);
  }

  async function campo(texto, opciones = {}) {
    const lab = await etiqueta(texto, opciones);
    lab.scrollIntoView({ block: 'center' });
    const control = controlDe(lab, 'campo');
    if (!control) throw new ErrorPortal(`Encontré "${texto}" pero no su campo.`);
    return control;
  }

  function clic(el) {
    el.scrollIntoView({ block: 'center' });
    const r = el.getBoundingClientRect();
    const pos = { bubbles: true, cancelable: true, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2 };
    try {
      el.dispatchEvent(new PointerEvent('pointerdown', pos));
      el.dispatchEvent(new MouseEvent('mousedown', pos));
      el.dispatchEvent(new PointerEvent('pointerup', pos));
      el.dispatchEvent(new MouseEvent('mouseup', pos));
    } catch { /* sin eventos de puntero: basta el clic */ }
    el.click();
  }

  function marcada(el) {
    return el.type === 'checkbox' ? el.checked : el.getAttribute('aria-checked') === 'true';
  }

  async function marcarCasilla(texto, { valor = true, despuesDe = '' } = {}) {
    const lab = await etiqueta(texto, { despuesDe });
    lab.scrollIntoView({ block: 'center' });
    const caja = controlDe(lab, 'casilla');
    if (!caja) throw new ErrorPortal(`No encontré la casilla de "${texto}".`);
    if (marcada(caja) === valor) return;
    clic(caja);
    await esperar(300);
    if (marcada(caja) !== valor) {
      clic(lab);
      await esperar(300);
    }
    if (marcada(caja) !== valor) throw new ErrorPortal(`No pude ${valor ? 'marcar' : 'desmarcar'} "${texto}".`);
  }

  function ponerValor(el, valor) {
    const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype
      : el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    const set = Object.getOwnPropertyDescriptor(proto, 'value').set;
    set.call(el, valor);
  }

  function avisar(el, tipo, extra = {}) {
    const ev = tipo === 'input'
      ? new InputEvent('input', { bubbles: true, inputType: 'insertText', data: extra.data ?? null })
      : new Event(tipo, { bubbles: true });
    el.dispatchEvent(ev);
  }

  // Escribe y comprueba lo que quedó (como una persona: foco, valor, salir del campo). Si una
  // máscara del portal lo rechaza, prueba letra por letra.
  async function escribir(el, valor, nombre, { numero = false, rut = false } = {}) {
    const texto = String(valor ?? '');
    if (esLista(el)) {
      await elegir(el, texto, nombre);
      return;
    }
    if (!(el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement)) {
      throw new ErrorPortal(`El campo "${nombre}" no es un campo de texto (es ${el.tagName.toLowerCase()}).`);
    }
    el.scrollIntoView({ block: 'center' });
    if (el.disabled || el.readOnly) throw new ErrorPortal(`El campo "${nombre}" no se puede editar.`);
    const calza = (puesto) => (numero ? numeroDesdeTexto(puesto) === numeroDesdeTexto(texto)
      : rut ? rutSinPuntos(puesto) === rutSinPuntos(texto) : normalizar(puesto) === normalizar(texto));
    el.focus();
    ponerValor(el, '');
    avisar(el, 'input');
    ponerValor(el, texto);
    avisar(el, 'input', { data: texto });
    avisar(el, 'change');
    el.blur();
    await esperar(150);
    if (!calza(el.value)) {
      el.focus();
      ponerValor(el, '');
      avisar(el, 'input');
      for (const letra of texto) {
        el.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, key: letra }));
        ponerValor(el, el.value + letra);
        avisar(el, 'input', { data: letra });
        el.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true, key: letra }));
      }
      avisar(el, 'change');
      el.blur();
      await esperar(200);
    }
    if (!calza(el.value)) throw new ErrorPortal(`"${nombre}" quedó como "${el.value}" y debía ser "${texto}".`);
  }

  const textoOpcion = (o) => (o.innerText || o.textContent || '').replace(/\s+/g, ' ').trim();

  // Lo que muestra una lista de Telerik (o lo escrito en su campo, si es un combobox).
  function textoLista(el) {
    const input = el.matches('input') ? el : el.querySelector('input.k-input, input[role=combobox], input:not([type=hidden])');
    if (input) return (input.value || '').trim();
    const t = el.querySelector('.k-input-value-text, .k-input');
    return textoOpcion(t || el);
  }

  // Las opciones de la lista emergente abierta (fuera del recuadro de la lista).
  const opcionesVisibles = (caja) => [...document.querySelectorAll(SEL_OPCION)]
    .filter((o) => !caja.contains(o) && esVisible(o));
  const emergenteAbierta = (caja) => opcionesVisibles(caja).length > 0
    || [...document.querySelectorAll('.k-animation-container, .k-popup, .k-list-container, ul[role=listbox]')]
      .some((x) => !caja.contains(x) && esVisible(x));

  async function cerrarLista(caja) {
    for (const el of [document.activeElement, caja]) {
      if (el) el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', keyCode: 27, bubbles: true }));
    }
    await esperar(200);
    if (emergenteAbierta(caja)) {
      clic(caja);
      await esperar(200);
    }
  }

  // Elige la opción cuyo texto cumple `prueba` (texto o expresión regular, o una lista de ellas que
  // se prueban en orden), en un <select> o en una lista de Telerik. El portal llena algunas listas
  // después de abrirlas, así que se espera hasta ESPERA_LISTA_MS a que aparezca la opción.
  // `buscar` vuelve a ubicar un <select> si el portal lo reemplaza mientras carga.
  async function elegir(el, prueba, nombre, buscar = null) {
    const pruebas = [].concat(prueba).map((p) => (p instanceof RegExp
      ? (t) => p.test(t) : (t) => normalizar(t).includes(normalizar(p))));
    const describir = [].concat(prueba).map((p) => (p instanceof RegExp ? p.source : p)).join('" o "');
    const cumple = (t) => pruebas.some((f) => f(t));
    const primera = (lista, texto) => {
      for (const f of pruebas) {
        const o = lista.find((x) => f(texto(x)));
        if (o) return o;
      }
      return null;
    };
    el.scrollIntoView({ block: 'center' });
    if (el.tagName === 'SELECT') {
      const fin = Date.now() + ESPERA_LISTA_MS;
      let opciones = [];
      let o = null;
      for (;;) {
        if (!el.isConnected && buscar) el = await buscar();
        const actual = el.selectedOptions[0] ? el.selectedOptions[0].textContent.trim() : '';
        if (actual && cumple(actual)) return actual;
        opciones = [...el.options];
        o = primera(opciones, (x) => (x.textContent || '').trim());
        if (o || Date.now() >= fin) break;
        await esperar(250);
      }
      if (!o) {
        const hay = opciones.map((x) => x.textContent.trim()).filter(Boolean);
        throw new ErrorPortal(hay.length
          ? `"${nombre}": no hay una opción "${describir}" (hay: ${hay.slice(0, 10).join(' | ')}).`
          : `"${nombre}": la lista sigue vacía después de ${ESPERA_LISTA_MS / 1000} s. `
            + 'Espera a que el portal termine de cargar y toca «Volver a llenar».');
      }
      if (el.disabled) throw new ErrorPortal(`La lista "${nombre}" no se puede cambiar.`);
      ponerValor(el, o.value);
      avisar(el, 'input');
      avisar(el, 'change');
      await esperar(150);
      return o.textContent.trim();
    }

    // Lista de Telerik (u otra lista propia del portal).
    const lista = aControl(el);
    const caja = lista.matches('input') ? (lista.closest('.k-dropdown-wrap, .k-widget') || lista.parentElement) : lista;
    const actual = textoLista(lista);
    if (actual && cumple(actual)) return actual;
    const campoTexto = lista.matches('input') ? lista : lista.querySelector('input:not([type=hidden])');
    if (lista.matches('.k-state-disabled, [aria-disabled=true]') || (campoTexto && campoTexto.disabled)) {
      throw new ErrorPortal(`La lista "${nombre}" no se puede cambiar.`);
    }
    // Un combobox con muchas opciones (comunas) muestra solo las que calzan con lo escrito.
    const filtro = [].concat(prueba).find((p) => typeof p === 'string');
    if (campoTexto && filtro) {
      campoTexto.focus();
      ponerValor(campoTexto, filtro);
      avisar(campoTexto, 'input', { data: filtro });
      for (let i = 0; i < 10 && !emergenteAbierta(caja); i++) await esperar(200);
    }
    const flecha = caja.querySelector('.k-select, .k-input-button, .k-icon-button, button');
    for (const objetivo of [flecha, caja, flecha].filter(Boolean)) {
      if (emergenteAbierta(caja)) break;
      clic(objetivo);
      for (let i = 0; i < 10 && !emergenteAbierta(caja); i++) await esperar(200);
    }
    if (!emergenteAbierta(caja)) throw new ErrorPortal(`"${nombre}": no se abrió la lista del portal.`);
    let op = null;
    for (const hasta = Date.now() + ESPERA_LISTA_MS; !op && Date.now() < hasta;) {
      op = primera(opcionesVisibles(caja), textoOpcion);
      if (!op) await esperar(250);
    }
    if (!op) {
      const hay = opcionesVisibles(caja).map(textoOpcion).filter(Boolean).slice(0, 12);
      await cerrarLista(caja);
      throw new ErrorPortal(hay.length
        ? `"${nombre}": no hay una opción "${describir}" (hay: ${hay.join(' | ')}).`
        : `"${nombre}": la lista del portal se abrió sin opciones.`);
    }
    const elegida = textoOpcion(op);
    clic(op);
    for (let i = 0; i < 15; i++) {
      await esperar(200);
      const ahora = textoLista(lista);
      if (ahora && (normalizar(ahora) === normalizar(elegida) || cumple(ahora))) return elegida;
    }
    throw new ErrorPortal(`"${nombre}": elegí "${elegida}", pero el portal muestra "${textoLista(lista)}".`);
  }

  function botonTexto(re) {
    return [...document.querySelectorAll('button, a, [role=button], input[type=submit], input[type=button]')]
      .filter(esVisible).find((b) => re.test((b.innerText || b.value || '').trim()));
  }

  function textoPagina() {
    return document.body ? document.body.innerText : '';
  }

  function filasProductos() {
    const esCabecera = (txt) => /sub-?total|impuesto espec/.test(normalizar(txt));
    for (const grilla of document.querySelectorAll('.k-grid')) {
      const cab = grilla.querySelector('.k-grid-header, thead');
      if (!cab || !esCabecera(cab.innerText)) continue;
      return [...grilla.querySelectorAll('.k-grid-content tr, table.k-grid-table tr')]
        .filter((tr) => !tr.closest('thead'))
        .map((tr) => [...tr.querySelectorAll('td')].map((td) => td.innerText.trim()))
        .filter((celdas) => celdas.length > 1 && celdas.some(Boolean));
    }
    const tabla = [...document.querySelectorAll('table')].find((t) => {
      const cab = (t.tHead ? t.tHead.innerText : t.innerText).toLowerCase();
      return cab.includes('sub-total') || cab.includes('subtotal') || cab.includes('impuesto espec');
    });
    if (!tabla) return null;
    return [...tabla.querySelectorAll('tbody tr')]
      .map((tr) => [...tr.querySelectorAll('td')].map((td) => td.innerText.trim()))
      .filter((celdas) => celdas.length > 1 && celdas.some(Boolean));
  }

  // Valor numérico a la derecha de una etiqueta ("Total  119.200").
  async function valorAlLado(texto) {
    const lab = await etiqueta(texto, { ultima: true });
    lab.scrollIntoView({ block: 'center' });
    const r0 = lab.getBoundingClientRect();
    const cy = r0.top + r0.height / 2;
    let mejor = null;
    let dist = Infinity;
    for (const c of document.querySelectorAll('input, span, div, td, p, strong, b, label')) {
      if (c === lab || c.contains(lab) || lab.contains(c)) continue;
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
    return numeroDesdeTexto(mejor);
  }

  function enFormulario() {
    return /boleta electr[oó]nica afecta/i.test(textoPagina())
      && xpTodos(xpTexto('Datos del Emisor')).some(esVisible);
  }

  async function esperarFormulario(ms) {
    const fin = Date.now() + ms;
    while (Date.now() < fin) {
      if (enFormulario()) return true;
      await esperar(300);
    }
    return enFormulario();
  }

  async function formularioVacio() {
    const filas = filasProductos();
    let total = null;
    try { total = await valorAlLado('Total'); } catch { total = null; }
    return (!filas || filas.length === 0) && !total;
  }

  // -------------------------------------------------------------------------
  // Llenar la boleta (como llenar() de src/portal.js)
  // -------------------------------------------------------------------------
  // Etiquetas posibles de los datos del receptor (las del portal real se confirman con el diagnóstico).
  const RECEPTOR = {
    seccion: ['Ocultar Datos Receptor', 'Datos Receptor'],
    rut: ['Rut', 'Rut Receptor', 'R.U.T.', 'Rut Cliente'],
    nombre: ['Nombre Receptor', 'Razón Social', 'Nombre', 'Razón Social Receptor', 'Nombre o Razón Social'],
    direccion: ['Dirección', 'Dirección Receptor'],
    comuna: ['Comuna', 'Comuna Receptor'],
    email: ['Email', 'Correo', 'Correo Electrónico', 'E-mail', 'Email Receptor'],
  };

  // Estado del interruptor "Datos Receptor" (Telerik: .k-switch-on / .k-switch-off), o null.
  function receptorEncendido(lab) {
    const sw = lab.querySelector('.k-switch') || lab.closest('.k-switch');
    if (sw && sw.classList.contains('k-switch-on')) return true;
    if (sw && sw.classList.contains('k-switch-off')) return false;
    const aria = lab.querySelector('[role~=switch][aria-checked], [role~=checkbox][aria-checked]');
    if (aria) return aria.getAttribute('aria-checked') === 'true';
    const caja = lab.querySelector('input[type=checkbox]') || controlDe(lab, 'casilla');
    return caja ? marcada(caja) : null;
  }

  function receptorVisible() {
    if (conTexto('Ocultar Datos Receptor').length) return true;
    const ancla = conTexto('Datos Receptor')[0];
    return Boolean(ancla && conTexto(RECEPTOR.rut, ancla).length);
  }

  // Los datos del receptor aparecen al encender el interruptor "Datos Receptor". Se toca una vez
  // y se revisa el estado antes de tocar otra cosa (dos toques lo volverían a apagar).
  async function abrirReceptor() {
    if (receptorVisible()) return;
    const lab = await etiqueta(RECEPTOR.seccion);
    const objetivos = [lab.querySelector('.k-switch-container, .k-switch, [role~=switch]'),
      lab.querySelector('input[type=checkbox]'), controlDe(lab, 'casilla'), lab];
    for (const objetivo of [...new Set(objetivos.filter(Boolean))]) {
      if (receptorEncendido(lab) === true || receptorVisible()) break;
      clic(objetivo);
      for (let i = 0; i < 8; i++) {
        await esperar(250);
        if (receptorEncendido(lab) === true || receptorVisible()) break;
      }
    }
    for (let i = 0; i < 15 && !receptorVisible(); i++) await esperar(200);
    if (!receptorVisible() && receptorEncendido(lab) !== true) throw new ErrorPortal('No pude encender "Datos Receptor".');
  }

  // Al escribir el RUT el portal carga los datos de ese RUT: se espera a que termine (hasta 5 s)
  // para no escribir encima mientras carga.
  async function esperarDatosDelRut(en) {
    let campoNombre;
    try { campoNombre = await campo(RECEPTOR.nombre, en); } catch { return; }
    const valor = () => (campoNombre.matches('input, textarea') ? campoNombre.value : textoLista(campoNombre)) || '';
    let anterior = valor();
    let iguales = 0;
    for (let i = 0; i < 25; i++) {
      await esperar(200);
      const ahora = valor();
      iguales = ahora && ahora === anterior ? iguales + 1 : 0;
      if (iguales >= 3) return;
      anterior = ahora;
    }
  }

  // Textos de etiqueta entre la casilla "Campos especiales" y el botón "Agregar $".
  function etiquetasCamposEspeciales() {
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
  }

  async function camposEspeciales(linea) {
    await marcarCasilla('Campos especiales');
    await esperar(400);
    const etiquetas = etiquetasCamposEspeciales();
    const lista = etiquetas.join(' | ') || 'ninguna';
    if (linea.descripcion) {
      const t = etiquetas.find((e) => /descrip|adicional|glosa/.test(normalizar(e)));
      if (!t) throw new ErrorPortal(`No encontré la descripción en "Campos especiales" (hay: ${lista}).`);
      await escribir(await campo(t, { despuesDe: 'Campos especiales' }), linea.descripcion, t);
    }
    if (linea.descuento) {
      const t = etiquetas.find((e) => /desc|dcto/.test(normalizar(e)) && !/descrip/.test(normalizar(e)));
      if (!t) throw new ErrorPortal(`No encontré el % de descuento en "Campos especiales" (hay: ${lista}).`);
      await escribir(await campo(t, { despuesDe: 'Campos especiales' }), textoPorcentaje(linea.descuento_pct), t, { numero: true });
    }
  }

  async function agregarLinea(linea) {
    const antes = filasProductos();
    const en = { despuesDe: 'Productos' };
    await escribir(await campo('Código', en), linea.codigo, 'Código');
    await escribir(await campo('Producto', en), linea.detalle, 'Producto');
    if (linea.descripcion || linea.descuento) await camposEspeciales(linea);
    await escribir(await campo('Cantidad', en), linea.cantidad, 'Cantidad', { numero: true });
    await elegir(await campo('Unidad', en), /^\s*UN\b/i, 'Unidad');
    await escribir(await campo('Precio Venta', en), linea.precio, 'Precio Venta', { numero: true });
    const boton = botonTexto(/^\s*Agregar\s*\$/);
    if (!boton) throw new ErrorPortal('No encontré el botón "Agregar $".');
    clic(boton);
    if (antes === null) {
      await esperar(800);
      return;
    }
    for (let i = 0; i < 25; i++) {
      const ahora = filasProductos();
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

  async function agregarReferencia(ref) {
    if (!ref.tipo) throw new ErrorPortal(`No sé qué tipo de documento es la referencia "${ref.nombre}".`);
    await marcarCasilla('Agregar Referencia');
    const porCodigo = new RegExp(`(^|\\D)${ref.tipo}(\\D|$)`);
    await elegir(await campo('Tipo Documento'), ref.nombre ? [porCodigo, ref.nombre] : porCodigo, 'Tipo Documento');
    await escribir(await campo('Folio Ref.'), ref.folio, 'Folio Ref.');
    await escribir(await campo('Cod. Ref.'), ref.codigo, 'Cod. Ref.');
  }

  async function paso(nombre, fn) {
    try {
      await fn();
      registrar(`✓ ${nombre}`);
    } catch (e) {
      registrar(`✗ ${nombre}`);
      throw e;
    }
  }

  async function llenar(datos, emisor) {
    const medio = () => campo('Medio de Pago');
    await paso('Medio de Pago', async () => elegir(await medio(), MEDIO_DE_PAGO, 'Medio de Pago', medio));
    if (emisor.email) {
      await paso('Email del emisor', async () => escribir(await campo('Email', { despuesDe: 'Datos del Emisor' }), emisor.email, 'Email del emisor'));
    }
    if (emisor.telefono) {
      await paso('Teléfono del emisor', async () => escribir(await campo('Teléfono', { despuesDe: 'Datos del Emisor' }), emisor.telefono, 'Teléfono del emisor'));
    }
    if (emisor.giro) {
      const giro = () => campo('Giro', { despuesDe: 'Datos del Emisor' });
      await paso('Giro', async () => elegir(await giro(), emisor.giro, 'Giro', giro));
    }
    const r = datos.receptor;
    if (r) {
      await paso('Datos Receptor', () => abrirReceptor());
      const en = { despuesDe: RECEPTOR.seccion };
      await paso('Rut', async () => escribir(await campo(RECEPTOR.rut, en), r.rut, 'Rut', { rut: true }));
      await esperarDatosDelRut(en);
      // Lo que trae Odoo manda; lo que Odoo no tiene queda como lo cargó el portal con el RUT.
      const receptor = [
        ['Nombre Receptor', RECEPTOR.nombre, r.nombre],
        ['Dirección', RECEPTOR.direccion, r.direccion],
        ['Comuna', RECEPTOR.comuna, r.comuna],
        ['Email del receptor', RECEPTOR.email, r.email],
      ].filter(([, , valor]) => valor);
      for (const [nombre, textos, valor] of receptor) {
        await paso(nombre, async () => escribir(await campo(textos, en), valor, nombre));
      }
    }
    for (const linea of datos.lineas || []) await paso(`Línea ${linea.codigo}`, () => agregarLinea(linea));
    if (datos.referencia) await paso('Referencia', () => agregarReferencia(datos.referencia));
    const total = await valorAlLado('Total');
    if (total === null) throw new ErrorPortal('No pude leer el Total del portal.');
    if (Math.round(total) !== Math.round(datos.total)) {
      throw new ErrorPortal(`El total del portal ($${montoTexto(total)}) no calza con Odoo ($${montoTexto(datos.total)}). No emitas: revisa el formulario.`);
    }
    registrar(`✓ Total $${montoTexto(total)}, igual que en Odoo`);
  }

  function resaltarPrevisualizar() {
    const b = botonTexto(/previsualizar/i);
    if (!b) return;
    b.style.outline = `3px solid ${ACENTO}`;
    b.style.outlineOffset = '2px';
    b.scrollIntoView({ block: 'center' });
  }

  // -------------------------------------------------------------------------
  // La boleta emitida: el portal la muestra en la ventana "Visualización del DTE" (#ModalDTE)
  // como un PDF (iframe, embed u object), sin el folio en el texto de la página. El panel toma
  // ese PDF y Odoo lee el folio, la fecha, los RUT y el total (asistente_dte).
  // -------------------------------------------------------------------------
  function ventanasDTE() {
    return [...document.querySelectorAll('#ModalDTE, .modal, [role=dialog]')].filter((v) => {
      if (v.id === 'ModalDTE') return true;
      const titulo = v.querySelector('.modal-title, h1, h2, h3, h4, h5');
      return Boolean(titulo) && /visualizaci[oó]n del dte/i.test(titulo.textContent || '');
    });
  }

  // Dirección del documento de un iframe, embed u object (si el portal usara el visor PDF.js,
  // el PDF va en viewer.html?file=…).
  function urlDocumento(el) {
    let url = (el.getAttribute(el.tagName === 'OBJECT' ? 'data' : 'src') || '').trim();
    if (el.tagName === 'IFRAME') {
      // Si el portal cambia la página del iframe sin tocar su atributo src, vale la dirección real.
      try {
        const real = el.contentWindow && el.contentWindow.location.href;
        if (real && !/^about:/i.test(real) && real !== url) url = real;
      } catch { /* otro origen: vale el atributo */ }
    }
    const visor = /viewer/i.test(url) && url.match(/[?&]file=([^&#]+)/);
    if (visor) {
      try {
        url = decodeURIComponent(visor[1]);
      } catch { /* se deja tal cual */ }
    }
    return url === 'about:blank' ? '' : url;
  }

  const firmaDe = (s) => `${s.length}:${s.slice(0, 48)}:${s.slice(-48)}`;

  // Lo que muestra la ventana: {url} del PDF o, si la muestra como página, {texto}. La firma
  // distingue una boleta de otra (la vista previa "N° 0" de la emitida, por ejemplo).
  function documentoDTE() {
    for (const v of ventanasDTE()) {
      for (const el of v.querySelectorAll('iframe, embed, object')) {
        let doc = null;
        try {
          doc = el.tagName === 'IFRAME' ? el.contentDocument : null;
        } catch { doc = null; }
        const texto = doc && doc.body ? doc.body.innerText || '' : '';
        if (foliosEn(texto).length) return { texto, firma: firmaDe(texto) };
        const url = urlDocumento(el);
        if (url) return { url, firma: firmaDe(url) };
      }
      const texto = esVisible(v) ? v.innerText || '' : '';
      if (/boleta\s+(exenta\s+)?electr[óo]nica/i.test(texto) && foliosEn(texto).length) {
        return { texto, firma: firmaDe(texto) };
      }
    }
    return null;
  }

  function base64DeBlob(blob) {
    return new Promise((ok, mal) => {
      const lector = new FileReader();
      lector.onload = () => ok(String(lector.result).replace(/^data:[^,]*,/, ''));
      lector.onerror = () => mal(lector.error || new Error('no se pudo leer'));
      lector.readAsDataURL(blob);
    });
  }

  // El PDF de la ventana, como lo recibe Odoo: {nombre, mimetype, datos (base64)}.
  async function archivoDe(doc) {
    let datos;
    if (/^data:/i.test(doc.url)) {
      const coma = doc.url.indexOf(',');
      const cabeza = doc.url.slice(5, coma);
      let cuerpo = doc.url.slice(coma + 1);
      try {
        cuerpo = decodeURIComponent(cuerpo);
      } catch { /* ya venía sin escapes */ }
      datos = /;base64/i.test(cabeza) ? cuerpo.replace(/\s+/g, '') : base64Utf8(cuerpo);
    } else {
      let res;
      try {
        res = await fetch(doc.url, { credentials: 'include' });
      } catch (e) {
        throw new Error(`no pude descargarla (${(e && e.message) || 'red'})`);
      }
      if (!res.ok) throw new Error(`el portal respondió HTTP ${res.status}`);
      datos = await base64DeBlob(await res.blob());
    }
    if (!datos.startsWith('JVBER')) throw new Error('la ventana no muestra un PDF');
    return { nombre: 'boleta_portal.pdf', mimetype: 'application/pdf', datos };
  }

  const tipoUrl = (url) => (/^(data|blob):/i.test(url) ? url.split(':')[0].toLowerCase()
    : /^https?:/i.test(url) ? 'http' : url ? 'relativa' : 'ninguna');

  // Diagnóstico de la ventana para Odoo (Robot de boletas MP): cómo está armada, qué tomó el
  // panel y qué leyó Odoo, sin datos de clientes. Automático una vez por boleta si la lectura falla.
  async function enviarDiagnosticoVentana(motivo, automatico = true) {
    const a = estado.leer();
    if (automatico && a) {
      if (a.diagVentana) return;
      a.diagVentana = true;
      estado.guardar(a);
    }
    const datos = {
      asistente: VERSION, navegador: navigator.userAgent, ruta: location.pathname, motivo,
      paso: (a && a.paso) || '', duda: (a && a.dudaDTE) || '', prueba: (a && a.prueba) || null,
      lectura: (a && a.lecturaDTE) || null, ventanas: volcarVentanas(),
    };
    await odoo('robot_reconocimiento', {
      archivos: [{ nombre: 'ventana_dte.json', mimetype: 'application/json', datos: base64Utf8(JSON.stringify(datos, null, 1)) }],
      mensaje: `Diagnóstico ${automatico ? 'automático ' : ''}de la ventana de la boleta (asistente de boletas ${VERSION}): ${motivo}`,
    });
  }

  // Cómo está armada la ventana (etiquetas, tipo y largo del contenido; sin datos de clientes).
  function volcarVentanas() {
    return ventanasDTE().map((v) => {
      const caja = v.getBoundingClientRect();
      const elementos = [];
      for (const el of v.querySelectorAll('*')) {
        if (elementos.length >= 60) break;
        const d = { tag: el.tagName.toLowerCase() };
        if (el.id) d.id = el.id.slice(0, 60);
        if (typeof el.className === 'string' && el.className) d.clase = el.className.slice(0, 80);
        for (const atr of ['src', 'data', 'href', 'type', 'srcdoc', 'role']) {
          const valor = el.getAttribute(atr);
          if (valor) d[atr] = valor.length > 48 ? `${valor.slice(0, 48)}… (${valor.length})` : valor;
        }
        if (/^(iframe|embed|object|img|canvas|svg)$/i.test(el.tagName)) {
          const r = el.getBoundingClientRect();
          d.caja = [Math.round(r.width), Math.round(r.height)];
        }
        if (el.tagName === 'IFRAME') {
          try {
            const doc = el.contentDocument;
            d.documento = doc ? `${doc.contentType || ''} · ${((doc.body && doc.body.innerText) || '').length} letras` : 'sin acceso';
          } catch {
            d.documento = 'otro origen';
          }
        }
        elementos.push(d);
      }
      return {
        id: v.id, clase: String(v.className).slice(0, 80), visible: caja.width > 0 && caja.height > 0,
        letras: (v.innerText || '').length, elementos,
      };
    });
  }

  // -------------------------------------------------------------------------
  // Diagnóstico: estructura del formulario vacío (sin datos de clientes) para Odoo
  // -------------------------------------------------------------------------
  function volcar() {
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
      if (el.closest('tbody') || el.closest('#oulalab-asistente')) continue;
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
  }

  // Etiqueta visible justo encima de un control (las de las referencias van en otra fila).
  function etiquetaArriba(el) {
    const r0 = el.getBoundingClientRect();
    let mejor = null;
    let distancia = 200;
    for (const lab of document.querySelectorAll('label')) {
      if (!esVisible(lab)) continue;
      const r = lab.getBoundingClientRect();
      if (r.bottom > r0.top + 2 || Math.abs(r.left - r0.left) > 45) continue;
      if (r0.top - r.bottom < distancia) {
        distancia = r0.top - r.bottom;
        mejor = lab;
      }
    }
    return mejor;
  }

  // Opciones de cada lista del formulario (se abre y se cierra sin elegir nada).
  async function listasDelFormulario() {
    const out = [];
    for (const lista of [...document.querySelectorAll(SEL_LISTA_K)].filter(esVisible)) {
      const grupo = lista.closest('.form-group, [class*="col"]');
      const lab = (grupo && grupo.querySelector('label')) || etiquetaArriba(lista);
      const d = { etiqueta: lab ? textoOpcion(lab) : '', actual: textoLista(lista), clase: String(lista.className).slice(0, 80) };
      const campoTexto = lista.querySelector('input:not([type=hidden])');
      if (lista.matches('.k-state-disabled') || (campoTexto && campoTexto.disabled)) {
        d.deshabilitada = true;
        out.push(d);
        continue;
      }
      clic(lista.querySelector('.k-select, .k-input-button, .k-icon-button, button') || lista);
      let ops = [];
      for (let i = 0; i < 15 && !ops.length; i++) {
        await esperar(200);
        ops = opcionesVisibles(lista);
      }
      d.opciones = ops.map(textoOpcion).filter(Boolean).slice(0, 60);
      d.muestra = ops.slice(0, 2).map((o) => ({ tag: o.tagName.toLowerCase(), clase: String(o.className).slice(0, 60), role: o.getAttribute('role') }));
      await cerrarLista(lista);
      out.push(d);
    }
    return out;
  }

  async function diagnostico(ultimoError = '') {
    ui.aviso = 'Preparando el diagnóstico…';
    pintar();
    if (!(await esperarFormulario(10000))) {
      throw new Error('Abre el formulario de Boleta Afecta (39) del portal y vuelve a tocar «Diagnóstico».');
    }
    if (!(await formularioVacio())) {
      throw new Error('El formulario tiene datos: recarga la página y vuelve a tocar «Diagnóstico».');
    }
    const notas = [];
    for (const [nombre, fn] of [
      ['abrir "Datos Receptor"', () => abrirReceptor()],
      ['marcar "Campos especiales"', () => marcarCasilla('Campos especiales')],
      ['marcar "Agregar Referencia"', () => marcarCasilla('Agregar Referencia')],
    ]) {
      try {
        await fn();
        notas.push(`OK ${nombre}`);
      } catch (e) {
        notas.push(`FALLÓ ${nombre}: ${e.message}`);
      }
    }
    const datos = volcar();
    try {
      datos.listas = await listasDelFormulario();
    } catch (e) {
      datos.listas_error = e.message;
    }
    datos.asistente = VERSION;
    datos.navegador = navigator.userAgent;
    datos.notas = notas;
    datos.ultimo_error = ultimoError;
    await odoo('robot_reconocimiento', {
      archivos: [{ nombre: 'formulario_boleta_39_ipad.json', mimetype: 'application/json', datos: base64Utf8(JSON.stringify(datos, null, 1)) }],
      mensaje: `Diagnóstico del asistente de boletas ${VERSION}. ${ultimoError ? `Último error: ${ultimoError} · ` : ''}${notas.join(' · ')}`,
    });
    ui.aviso = 'Diagnóstico enviado a Odoo (Robot de boletas MP). Recarga la página antes de llenar una boleta.';
  }

  // -------------------------------------------------------------------------
  // Panel
  // -------------------------------------------------------------------------
  const ui = {
    vista: 'lista', lista: null, error: '', aviso: '', ocupado: false, log: [],
    minimizado: false, arriba: false, cfg: { url: '', apiKey: '', db: '' },
    pdf: null, // {emision, archivo}: la boleta de la ventana, para registrarla a mano con su PDF
    dtesVistos: [], // firmas de las boletas de la ventana ya mandadas a Odoo
  };

  const CSS = `
    :host { all: initial; }
    .caja { position: fixed; right: 12px; bottom: 12px; z-index: 2147483647; width: 340px; max-width: calc(100vw - 24px);
      max-height: 72vh; overflow: auto; background: #fff; color: #1d1d1f; border: 1px solid #d1d1d6; border-radius: 14px;
      box-shadow: 0 8px 30px rgba(0,0,0,.25); font: 15px/1.35 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
    .caja.arriba { bottom: auto; top: 12px; }
    .caja.min { width: auto; background: transparent; box-shadow: none; border: 0; overflow: visible; }
    .cabeza { display: flex; justify-content: space-between; align-items: center; padding: 6px 6px 6px 12px; background: #1d1d1f;
      color: #fff; border-radius: 13px 13px 0 0; position: sticky; top: 0; }
    .cabeza button { background: transparent; color: #fff; border: 0; font-size: 18px; min-width: 40px; min-height: 36px; padding: 0; }
    .cuerpo { padding: 12px; }
    button { font: inherit; border-radius: 10px; border: 1px solid #c7c7cc; background: #f2f2f7; color: #1d1d1f;
      padding: 8px 12px; min-height: 42px; cursor: pointer; }
    button.pri { background: ${ACENTO}; border-color: ${ACENTO}; color: #fff; font-weight: 600; }
    button:disabled { opacity: .5; }
    button.enlace { background: transparent; border: 0; color: #0a66c2; padding: 4px 0; min-height: 0; }
    .item { display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 8px 0; border-bottom: 1px solid #eee; }
    .fila { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
    .gris { color: #6e6e73; font-size: 13px; }
    .alerta { background: #fdecea; color: #b3261e; padding: 8px 10px; border-radius: 8px; margin: 8px 0; }
    .ok { background: #e7f6ec; color: #1b5e20; padding: 8px 10px; border-radius: 8px; margin: 8px 0; }
    .aviso { background: #fff4e5; color: #7a4100; padding: 8px 10px; border-radius: 8px; margin: 8px 0; }
    .titulo { margin-bottom: 6px; }
    .folio { font-size: 22px; font-weight: 700; letter-spacing: 1px; }
    input { font: inherit; width: 100%; box-sizing: border-box; padding: 8px; border: 1px solid #c7c7cc; border-radius: 8px; margin-top: 4px; }
    label { display: block; margin: 8px 0; font-size: 13px; color: #3a3a3c; }
    .log { margin: 8px 0 0; padding-left: 18px; font-size: 13px; color: #3a3a3c; max-height: 150px; overflow: auto; }
    .pastilla { background: ${ACENTO}; color: #fff; border: 0; border-radius: 999px; padding: 10px 16px; font-weight: 600;
      box-shadow: 0 4px 14px rgba(0,0,0,.25); }
    details { margin-top: 10px; }
    summary { cursor: pointer; color: #3a3a3c; font-size: 14px; }
  `;

  const host = document.createElement('div');
  host.id = 'oulalab-asistente';
  const raiz = host.attachShadow({ mode: 'open' });
  try {
    const hoja = new CSSStyleSheet();
    hoja.replaceSync(CSS);
    raiz.adoptedStyleSheets = [hoja];
  } catch {
    const estilo = document.createElement('style');
    estilo.textContent = CSS;
    raiz.appendChild(estilo);
  }
  const caja = document.createElement('div');
  raiz.appendChild(caja);
  const montar = () => {
    if (!host.isConnected) (document.body || document.documentElement).appendChild(host);
  };
  montar();
  setInterval(montar, 2000); // si el portal rehace la página, el panel vuelve

  function registrar(linea) {
    ui.log.push(linea);
    if (ui.log.length > 30) ui.log.shift();
    pintar();
  }

  function vistaConfig() {
    const c = ui.cfg;
    return `
      <p>Conecta el asistente con Odoo. La clave queda guardada solo en este navegador.</p>
      <label>Dirección de Odoo<input id="c_url" type="url" inputmode="url" autocapitalize="off" autocorrect="off"
        placeholder="https://tu-empresa.odoo.com" value="${h(c.url)}"></label>
      <label>API Key de Odoo<input id="c_key" type="password" autocomplete="new-password" autocapitalize="off"
        placeholder="${c.apiKey ? 'Guardada (escribe otra para cambiarla)' : 'Pégala aquí'}"></label>
      <details><summary>Avanzado</summary>
        <label>Base de datos (solo si Odoo la pide)<input id="c_db" autocapitalize="off" autocorrect="off" value="${h(c.db)}"></label>
      </details>
      ${ui.error ? `<div class="alerta">${h(ui.error)}</div>` : ''}
      <div class="fila">
        <button class="pri" data-accion="guardar">Guardar y probar</button>
        ${c.url && c.apiKey ? '<button data-accion="cerrar_config">Volver</button>' : ''}
      </div>
      ${c.apiKey ? '<div class="fila"><button class="enlace" data-accion="olvidar">Borrar la API Key de este navegador</button></div>' : ''}
      <p class="gris">Asistente ${VERSION}</p>`;
  }

  function vistaLista() {
    const partes = [];
    if (ui.aviso) partes.push(`<div class="aviso">${h(ui.aviso)}</div>`);
    if (ui.error) partes.push(`<div class="alerta">${h(ui.error)}</div>`);
    if (ui.lista === null) {
      partes.push('<p class="gris">Buscando las boletas aprobadas en Odoo…</p>');
    } else if (!ui.lista.length) {
      partes.push('<p>No hay boletas aprobadas. En Odoo: Boletas por emitir → selecciona → <b>Aprobar para emitir</b>.</p>');
    } else {
      for (const b of ui.lista) {
        const medias = b.estado === 'en_proceso';
        partes.push(`<div class="item"><div><b>${h(b.origen)}</b><br><span class="gris">${h(b.cliente)} · $${montoTexto(b.total)}${medias ? ' · quedó a medias' : ''}</span></div>
          <button class="pri" data-accion="llenar" data-id="${Number(b.id)}">${medias ? 'Retomar' : 'Llenar'}</button></div>`);
      }
    }
    partes.push(`<div class="fila"><button data-accion="actualizar">Actualizar</button>
      <button data-accion="diagnostico">Diagnóstico</button></div>`);
    return partes.join('');
  }

  function vistaBoleta(a) {
    const partes = [`<div class="titulo"><b>${h(a.origen)}</b> · $${montoTexto(a.total)}<br><span class="gris">${h(a.cliente || '')}</span></div>`];
    if (ui.error) partes.push(`<div class="alerta">${h(ui.error)}</div>`);
    if (ui.aviso) partes.push(`<div class="aviso">${h(ui.aviso)}</div>`);
    switch (a.paso) {
      case 'navegando':
      case 'llenando':
        partes.push('<p>Llenando el formulario… no toques la página.</p>');
        break;
      case 'error':
        partes.push(`<div class="alerta">${h(a.error)}</div>
          <p class="gris">No emitas el formulario así. Si no la emitiste, puedes volver a llenarla o devolverla a la cola.</p>
          <div class="fila"><button class="pri" data-accion="reintentar">Volver a llenar</button>
          <button data-accion="soltar">Devolver a la cola</button></div>
          <div class="fila"><button class="enlace" data-accion="diagnostico_error">Enviar diagnóstico a Odoo</button></div>`);
        break;
      case 'lleno':
        partes.push(`<div class="ok">Formulario listo. El total calza con Odoo.</div>
          <p>Revisa, presiona <b>Previsualizar Documento</b> y luego <b>Emitir</b> en el portal. El folio se lee solo.</p>`);
        if (a.prueba && a.pruebaOk) {
          partes.push('<p class="gris">✓ Odoo pudo leer la vista previa: al emitir, el folio y el PDF se registran solos.</p>');
        } else if (a.prueba) {
          partes.push(`<div class="aviso">No pude leer la vista previa de la ventana: ${h(a.prueba.motivo || a.prueba.error || 'sin detalle')}. Puedes emitir igual y registrar el folio a mano. Ya mandé el diagnóstico a Odoo.</div>`);
        }
        partes.push(`<div class="fila"><button data-accion="reintentar">Volver a llenar</button>
          <button data-accion="soltar">No la voy a emitir</button></div>`);
        break;
      case 'emitiendo':
        partes.push(a.leyendo ? '<p>Leyendo la boleta de la ventana del portal…</p>'
          : '<p>Esperando la boleta emitida (ventana «Visualización del DTE»)…</p>');
        if (a.dudaDTE) {
          partes.push(`<div class="aviso">${h(a.dudaDTE)} Revisa el N° de la boleta en la ventana y regístralo abajo.</div>
            <div class="fila"><button class="enlace" data-accion="diagnostico_ventana">Enviar diagnóstico de la ventana</button></div>`);
        } else if (a.avisoTarde) {
          partes.push(`<div class="aviso">No veo la boleta emitida. Búscala en Reportes y registra el folio a mano.</div>
            <div class="fila"><button class="enlace" data-accion="diagnostico_ventana">Enviar diagnóstico de la ventana</button></div>`);
        }
        partes.push('<div class="fila"><button data-accion="soltar">No la emití</button></div>');
        break;
      case 'folio':
        partes.push(`<p>El portal muestra el folio</p><div class="folio">${h(a.folio)}</div>
          <p class="gris">Al registrarlo, Odoo escribe el folio en el borrador y publica la boleta.</p>
          <div class="fila"><button class="pri" data-accion="registrar">Registrar en Odoo</button>
          <button data-accion="no_es">No es ese</button></div>`);
        break;
      case 'registrada':
        partes.push(`<div class="ok">✅ ${h(a.boleta || `Folio ${a.folio}`)} ${a.publicada ? 'quedó publicada en Odoo' : 'quedó con el folio, pero Odoo no la publicó: revísala en Odoo'}${a.pdf ? ', con la boleta en PDF adjunta' : ''}.</div>
          <div class="fila"><button class="pri" data-accion="siguiente">Siguiente boleta</button></div>`);
        break;
      default:
        break;
    }
    if (['lleno', 'emitiendo', 'folio', 'error'].includes(a.paso)) {
      // Si Odoo no la registró sola, el folio leído (o el siguiente al último) queda escrito.
      const abierto = a.paso === 'emitiendo' && Boolean(a.dudaDTE);
      const sugerido = abierto && Number(a.sugerido) > 0 ? String(Number(a.sugerido)) : '';
      partes.push(`<details${abierto ? ' open' : ''}><summary>Registrar el folio a mano</summary>
        <div class="fila"><input id="folio_manual" inputmode="numeric" pattern="[0-9]*" placeholder="Folio emitido" value="${h(sugerido)}">
        <button data-accion="manual">Registrar</button></div>
        ${sugerido ? '<p class="gris">Compáralo con el N° de la boleta en la ventana antes de registrarlo.</p>' : ''}</details>`);
    }
    if (ui.log.length) partes.push(`<ul class="log">${ui.log.map((l) => `<li>${h(l)}</li>`).join('')}</ul>`);
    return partes.join('');
  }

  function pintar() {
    const a = estado.leer();
    caja.className = `caja${ui.arriba ? ' arriba' : ''}${ui.minimizado ? ' min' : ''}`;
    if (ui.minimizado) {
      const n = a ? '·' : (ui.lista && ui.lista.length) || '';
      caja.innerHTML = `<button class="pastilla" data-accion="abrir">OulaLab${n ? ` ${n}` : ''}</button>`;
      return;
    }
    let cuerpo;
    if (ui.vista === 'config') cuerpo = vistaConfig();
    else if (a) cuerpo = vistaBoleta(a);
    else cuerpo = vistaLista();
    caja.innerHTML = `<div class="cabeza"><span><b>OulaLab</b> · Boletas</span><span>
      <button data-accion="mover" title="Subir o bajar el panel">⇅</button>
      <button data-accion="config" title="Conexión con Odoo">⚙︎</button>
      <button data-accion="minimizar" title="Minimizar">–</button></span></div>
      <div class="cuerpo">${cuerpo}</div>`;
    if (ui.ocupado) caja.querySelectorAll('.cuerpo button').forEach((b) => { b.disabled = true; });
  }

  // -------------------------------------------------------------------------
  // Flujo
  // -------------------------------------------------------------------------
  async function cargarLista() {
    ui.error = '';
    ui.lista = null;
    pintar();
    try {
      const r = await odoo('asistente_pendientes');
      ui.lista = (r && r.boletas) || [];
    } catch (e) {
      ui.error = e.message;
      ui.lista = [];
    }
    pintar();
  }

  function fallo(mensaje) {
    const a = estado.leer();
    if (a) {
      a.paso = 'error';
      a.error = mensaje;
      estado.guardar(a);
    }
    pintar();
  }

  async function tomar(id) {
    ui.error = '';
    ui.aviso = '';
    ui.ocupado = true;
    pintar();
    let r;
    try {
      r = await odoo('asistente_tomar', { emision_id: Number(id) });
    } catch (e) {
      ui.ocupado = false;
      ui.error = e.message;
      pintar();
      return;
    }
    ui.ocupado = false;
    if (!r || !r.ok) {
      ui.error = (r && r.motivo) || 'Odoo no la entregó.';
      await cargarLista();
      return;
    }
    const b = r.boleta;
    estado.guardar({ id: b.id, origen: b.origen, cliente: b.cliente, total: b.total, paso: 'llenando', recargas: 0 });
    await continuarLlenado(r);
  }

  async function continuarLlenado(tomada = null) {
    const a = estado.leer();
    if (!a) return;
    a.paso = 'llenando';
    a.error = '';
    estado.guardar(a);
    ui.log = [];
    ui.error = '';
    pintar();
    let r = tomada;
    if (!r) {
      try {
        r = await odoo('asistente_tomar', { emision_id: a.id }); // retoma (y renueva la hora)
      } catch (e) {
        fallo(e.message);
        return;
      }
      if (!r || !r.ok) {
        estado.guardar(null);
        ui.error = (r && r.motivo) || 'Odoo ya no la entrega.';
        await cargarLista();
        return;
      }
    }
    const enRuta = /\/documento\/39\/?$/.test(location.pathname);
    if (!enFormulario() && !(enRuta && await esperarFormulario(10000))) {
      if (a.recargas >= 2) {
        fallo('No pude abrir el formulario de Boleta Afecta (39). Ábrelo a mano en el portal y toca «Volver a llenar».');
        return;
      }
      a.recargas += 1;
      a.paso = 'navegando';
      estado.guardar(a);
      location.assign(`${location.origin}/documento/39`);
      return;
    }
    if (!(await formularioVacio())) {
      if (a.recargas >= 2) {
        fallo('El formulario no quedó vacío. Recarga la página y toca «Volver a llenar».');
        return;
      }
      a.recargas += 1;
      a.paso = 'navegando';
      estado.guardar(a);
      location.reload();
      return;
    }
    try {
      await llenar(r.boleta.datos, r.emisor || {});
    } catch (e) {
      fallo(`No se pudo llenar: ${e instanceof ErrorPortal ? e.message : `error inesperado (${e.message})`}`);
      return;
    }
    const actual = estado.leer() || a;
    actual.paso = 'lleno';
    actual.recargas = 0;
    actual.propios = numerosPropios(r.boleta.datos);
    actual.antes = foliosEn(textoPagina());
    estado.guardar(actual);
    resaltarPrevisualizar();
    pintar();
    vigilarFolio();
  }

  // El folio se busca desde que el formulario quedó lleno: cualquier folio nuevo en la página
  // (que no estaba antes y no es un número de la propia boleta) se ofrece para registrar.
  let vigia = null;
  function vigilarFolio() {
    if (vigia) return;
    let espera = null;
    const revisar = () => {
      const a = estado.leer();
      if (!a || !['lleno', 'emitiendo'].includes(a.paso)) {
        if (vigia) vigia.detener();
        return;
      }
      if (a.paso === 'lleno') probarVistaPrevia().catch(() => {});
      if (a.paso === 'emitiendo') {
        revisarDTE().catch(() => {});
        if (a.leyendo) return;
      }
      const nuevos = foliosEn(textoPagina())
        .filter((f) => !(a.antes || []).includes(f) && !(a.propios || []).includes(f));
      if (nuevos.length) {
        a.paso = 'folio';
        a.folio = nuevos[0];
        estado.guardar(a);
        vigia.detener();
        pintar();
      } else if (a.paso === 'emitiendo' && !a.avisoTarde && Date.now() - (a.desde || 0) > ESPERA_FOLIO_MS) {
        // Se repinta una sola vez (repintar seguido borraría el folio que se esté escribiendo).
        a.avisoTarde = true;
        estado.guardar(a);
        pintar();
      }
    };
    const obs = new MutationObserver(() => {
      clearTimeout(espera);
      espera = setTimeout(revisar, 300);
    });
    obs.observe(document.body, { childList: true, subtree: true, characterData: true });
    const intervalo = setInterval(revisar, 1500);
    vigia = {
      detener() {
        obs.disconnect();
        clearInterval(intervalo);
        clearTimeout(espera);
        vigia = null;
      },
    };
  }

  // Al presionar "Emitir" en el portal, el panel pasa a esperar el folio.
  document.addEventListener('click', (e) => {
    const a = estado.leer();
    if (!a || a.paso !== 'lleno') return;
    const b = e.target && e.target.closest && e.target.closest('button, [role=button], input[type=submit], input[type=button]');
    if (!b || !/^emitir( documento| dte| boleta)?$/.test(normalizar(b.innerText || b.value || ''))) return;
    a.paso = 'emitiendo';
    a.desde = Date.now();
    a.firmaPrevia = (documentoDTE() || {}).firma || '';
    a.firmasVistas = [];
    a.dudaDTE = '';
    a.sugerido = '';
    a.leyendo = false;
    a.sinBoleta = false;
    a.diagVentana = false;
    estado.guardar(a);
    pintar();
    vigilarFolio();
  }, true);

  // Con la vista previa en la ventana ("N° 0"), Odoo prueba que puede leerla: no registra nada.
  // Si no puede, se avisa antes de emitir y se manda el diagnóstico de la ventana.
  let probandoDTE = false;
  async function probarVistaPrevia() {
    let a = estado.leer();
    if (probandoDTE || !a || a.paso !== 'lleno') return;
    const doc = documentoDTE();
    if (!doc || !doc.url || doc.firma === a.firmaProbada) return;
    probandoDTE = true;
    a.firmaProbada = doc.firma;
    estado.guardar(a);
    const prueba = { tipo: tipoUrl(doc.url), kb: 0, error: '', motivo: '', odoo: null };
    try {
      const archivo = await archivoDe(doc);
      prueba.kb = Math.round((archivo.datos.length * 3) / 4 / 1024);
      prueba.odoo = await odoo('asistente_probar_pdf', { archivo });
      prueba.motivo = prueba.odoo.motivo || '';
    } catch (e) {
      prueba.error = (e && e.message) || String(e);
    }
    probandoDTE = false;
    a = estado.leer();
    if (!a || a.paso !== 'lleno' || a.firmaProbada !== doc.firma) return;
    a.prueba = prueba;
    a.pruebaOk = Boolean(prueba.odoo && prueba.odoo.ok);
    estado.guardar(a);
    pintar();
    if (!a.pruebaOk) await enviarDiagnosticoVentana(`la vista previa no se pudo leer (${prueba.motivo || prueba.error})`).catch(() => {});
  }

  // Después de Emitir: la boleta de la ventana va a Odoo, que la registra sola si calza.
  let leyendoDTE = false;
  async function revisarDTE() {
    let a = estado.leer();
    if (leyendoDTE || !a || a.paso !== 'emitiendo') return;
    const doc = documentoDTE();
    if (!doc) {
      // La ventana está abierta y no se encuentra la boleta (el portal la mostraría de otra
      // forma): Odoo dice el folio que sigue, para registrarla a mano y mandar el diagnóstico.
      const abierta = ventanasDTE().some(esVisible);
      if (abierta && !a.dudaDTE && !a.sinBoleta && Date.now() - (a.desde || 0) > 8000) {
        a.lecturaDTE = { tipo: 'ninguna', error: 'la ventana está abierta y no tiene un PDF reconocible' };
        a.sinBoleta = true;
        estado.guardar(a);
        leyendoDTE = true;
        let r = null;
        try {
          r = await odoo('asistente_dte', { emision_id: a.id, archivo: null, texto: '' });
        } catch { r = null; }
        leyendoDTE = false;
        a = estado.leer();
        if (!a || a.paso !== 'emitiendo') return;
        a.dudaDTE = 'No encuentro la boleta (PDF) en la ventana del portal.';
        a.sugerido = (r && r.sugerido) || '';
        estado.guardar(a);
        pintar();
        await enviarDiagnosticoVentana(a.dudaDTE).catch(() => {});
      }
      return;
    }
    if (doc.firma === a.firmaPrevia || (a.firmasVistas || []).includes(doc.firma)) return;
    leyendoDTE = true;
    a.firmasVistas = [...(a.firmasVistas || []), doc.firma].slice(-6);
    a.leyendo = true;
    estado.guardar(a);
    pintar();
    let r = null;
    let archivo = null;
    let error = '';
    if (doc.url) {
      try {
        archivo = await archivoDe(doc);
      } catch (e) {
        error = (e && e.message) || String(e);
      }
    }
    try {
      // Sin el PDF, Odoo igual responde el folio sugerido para registrarla a mano.
      r = await odoo('asistente_dte', { emision_id: a.id, archivo, texto: archivo ? '' : (doc.texto || '') });
    } catch (e) {
      error = error || (e && e.message) || String(e);
    }
    leyendoDTE = false;
    a = estado.leer();
    if (!a || a.paso !== 'emitiendo') return;
    a.leyendo = false;
    if (archivo) ui.pdf = { emision: a.id, archivo };
    if (r && r.ok) {
      Object.assign(a, {
        paso: 'registrada', folio: r.folio, boleta: r.boleta, publicada: Boolean(r.publicada),
        pdf: Boolean(r.pdf), dudaDTE: '',
      });
      ui.pdf = null;
      ui.dtesVistos = [...ui.dtesVistos, doc.firma].slice(-30);
      if (vigia) vigia.detener();
    } else if (!(r && r.vista_previa)) {
      // La vista previa ("N° 0") no cuenta: se sigue esperando. Lo demás se revisa a mano.
      a.dudaDTE = error ? `No pude leer la boleta de la ventana: ${error}.`
        : (r && r.motivo) || 'No pude leer la boleta de la ventana.';
      a.sugerido = (r && r.sugerido) || a.sugerido || '';
      a.lecturaDTE = { tipo: doc.url ? tipoUrl(doc.url) : 'texto', pdf: Boolean(archivo), error, motivo: (r && r.motivo) || '' };
    }
    estado.guardar(a);
    pintar();
    if (a.paso === 'emitiendo' && a.dudaDTE) await enviarDiagnosticoVentana(a.dudaDTE).catch(() => {});
  }

  // Sin boleta en curso: si la ventana muestra una boleta ya publicada en Odoo sin su PDF (por
  // ejemplo, abierta desde Reportes), Odoo se lo adjunta.
  async function adjuntarDTEVisto() {
    if (leyendoDTE || estado.leer() || !ui.cfg.url || !ui.cfg.apiKey) return;
    const doc = documentoDTE();
    if (!doc || !doc.url || ui.dtesVistos.includes(doc.firma)) return;
    ui.dtesVistos = [...ui.dtesVistos, doc.firma].slice(-30);
    leyendoDTE = true;
    try {
      const r = await odoo('asistente_adjuntar_pdf', { archivo: await archivoDe(doc) });
      if (r && r.ok && r.nuevo && !estado.leer()) {
        ui.aviso = `📎 Odoo adjuntó la boleta en PDF a ${r.boleta}.`;
        pintar();
      }
    } catch { /* no se reintenta hasta que la ventana muestre otra boleta */ }
    leyendoDTE = false;
  }

  async function registrarFolio(folio) {
    const a = estado.leer();
    if (!a) return;
    ui.error = '';
    ui.ocupado = true;
    pintar();
    try {
      let archivo = ui.pdf && ui.pdf.emision === a.id ? ui.pdf.archivo : null;
      if (!archivo) {
        const doc = documentoDTE();
        if (doc && doc.url && doc.firma !== a.firmaPrevia) archivo = await archivoDe(doc).catch(() => null);
      }
      let r;
      try {
        r = await odoo('asistente_folio', { emision_id: a.id, folio: String(folio), ...(archivo ? { archivo } : {}) });
      } catch (e) {
        // Odoo todavía sin la versión que recibe el PDF: se registra solo el folio.
        if (!archivo || !/archivo|argument/i.test(e.message)) throw e;
        r = await odoo('asistente_folio', { emision_id: a.id, folio: String(folio) });
      }
      a.paso = 'registrada';
      a.folio = r.folio;
      a.boleta = r.boleta;
      a.publicada = Boolean(r.publicada);
      a.pdf = Boolean(r.pdf);
      estado.guardar(a);
      ui.pdf = null;
      if (vigia) vigia.detener();
    } catch (e) {
      ui.error = e.message;
    }
    ui.ocupado = false;
    pintar();
  }

  const acciones = {
    abrir: async () => {
      ui.minimizado = false;
      await GM.setValue('panel_min', false);
      pintar();
    },
    minimizar: async () => {
      ui.minimizado = true;
      await GM.setValue('panel_min', true);
      pintar();
    },
    mover: async () => {
      ui.arriba = !ui.arriba;
      await GM.setValue('panel_arriba', ui.arriba);
      pintar();
    },
    config: async () => {
      ui.cfg = await leerConfig();
      ui.error = '';
      ui.vista = 'config';
      pintar();
    },
    cerrar_config: async () => {
      ui.vista = 'lista';
      ui.error = '';
      pintar();
      if (!estado.leer()) await cargarLista();
    },
    guardar: async () => {
      let url = caja.querySelector('#c_url').value.trim().replace(/\/+$/, '');
      if (url && !/^https?:\/\//i.test(url)) url = `https://${url}`;
      url = url.replace(/\/(odoo|web)(\/.*)?$/i, '');
      const clave = caja.querySelector('#c_key').value.trim();
      const db = caja.querySelector('#c_db').value.trim();
      if (!url) {
        ui.error = 'Escribe la dirección de Odoo.';
        pintar();
        return;
      }
      await GM.setValue('odoo_url', url);
      if (clave) await GM.setValue('odoo_api_key', clave);
      await GM.setValue('odoo_db', db);
      ui.cfg = await leerConfig();
      if (!ui.cfg.apiKey) {
        ui.error = 'Pega la API Key de Odoo.';
        pintar();
        return;
      }
      ui.ocupado = true;
      ui.error = '';
      pintar();
      try {
        const r = await odoo('asistente_pendientes');
        ui.lista = (r && r.boletas) || [];
        ui.aviso = `Conectado a Odoo como ${r && r.usuario ? r.usuario : 'tu usuario'}.`;
        ui.vista = 'lista';
      } catch (e) {
        ui.error = e.message;
      }
      ui.ocupado = false;
      pintar();
    },
    olvidar: async () => {
      if (!window.confirm('¿Borrar la API Key de Odoo de este navegador? El asistente dejará de funcionar hasta que guardes otra.')) return;
      await GM.deleteValue('odoo_api_key');
      ui.cfg = await leerConfig();
      pintar();
    },
    actualizar: async () => {
      ui.aviso = '';
      await cargarLista();
    },
    llenar: async (d) => {
      await tomar(d.id);
    },
    reintentar: async () => {
      const a = estado.leer();
      if (!a) return;
      a.paso = 'navegando';
      a.recargas = 0;
      estado.guardar(a);
      location.assign(`${location.origin}/documento/39`);
    },
    soltar: async () => {
      const a = estado.leer();
      if (!a) return;
      const emitio = ['emitiendo', 'folio'].includes(a.paso);
      const pregunta = emitio
        ? `¿Confirmas que la boleta ${a.origen} NO se emitió en el portal? Revisa Reportes si no estás seguro. Vuelve a la lista de aprobadas.`
        : `¿Devolver ${a.origen} a la lista de aprobadas sin emitirla?`;
      if (!window.confirm(pregunta)) return;
      ui.ocupado = true;
      pintar();
      try {
        await odoo('asistente_soltar', { emision_id: a.id, motivo: a.error ? `Error al llenar: ${a.error}` : '' });
      } catch (e) {
        ui.ocupado = false;
        ui.error = e.message;
        pintar();
        return;
      }
      ui.ocupado = false;
      estado.guardar(null);
      if (vigia) vigia.detener();
      location.assign(`${location.origin}/documento/39`);
    },
    no_es: async () => {
      const a = estado.leer();
      if (!a) return;
      a.antes = [...new Set([...(a.antes || []), a.folio])];
      a.folio = '';
      a.paso = 'emitiendo';
      a.desde = Date.now();
      a.avisoTarde = false;
      estado.guardar(a);
      pintar();
      vigilarFolio();
    },
    registrar: async () => {
      const a = estado.leer();
      if (a && a.folio) await registrarFolio(a.folio);
    },
    manual: async () => {
      const a = estado.leer();
      const valor = (caja.querySelector('#folio_manual').value || '').replace(/\D/g, '');
      if (!a || !valor || Number(valor) <= 0) {
        ui.error = 'Escribe el folio que muestra el portal (solo números).';
        pintar();
        return;
      }
      if (!window.confirm(`¿Registrar el folio ${Number(valor)} para ${a.origen} ($${montoTexto(a.total)})? Odoo publicará la boleta con ese número.`)) return;
      await registrarFolio(valor);
    },
    siguiente: async () => {
      estado.guardar(null);
      ui.log = [];
      location.assign(`${location.origin}/documento/39`);
    },
    diagnostico: async () => {
      if (!window.confirm('Se envía a Odoo la estructura del formulario vacío (etiquetas y campos, sin datos de clientes). ¿Seguir?')) return;
      ui.error = '';
      try {
        await diagnostico();
      } catch (e) {
        ui.error = e.message;
        ui.aviso = '';
      }
      pintar();
    },
    diagnostico_ventana: async () => {
      if (!window.confirm('Se envía a Odoo cómo está armada la ventana de la boleta (etiquetas y tipo de contenido, sin datos de clientes). ¿Seguir?')) return;
      const a = estado.leer();
      await enviarDiagnosticoVentana((a && (a.dudaDTE || (a.prueba && a.prueba.motivo))) || 'enviado a mano', false);
      ui.aviso = 'Diagnóstico de la ventana enviado a Odoo (Robot de boletas MP).';
      pintar();
    },
    diagnostico_error: async () => {
      const a = estado.leer();
      if (!window.confirm('Se recarga el formulario (vacío) y se envía a Odoo su estructura, sin datos de clientes. ¿Seguir?')) return;
      estado.guardar({ pendiente: true, error: (a && a.error) || '' }, CLAVE_DIAGNOSTICO);
      location.assign(`${location.origin}/documento/39`);
    },
  };

  caja.addEventListener('click', async (e) => {
    const b = e.target.closest('[data-accion]');
    if (!b || b.disabled) return;
    e.preventDefault();
    e.stopPropagation();
    const fn = acciones[b.dataset.accion];
    if (!fn) return;
    try {
      await fn({ ...b.dataset });
    } catch (err) {
      ui.ocupado = false;
      ui.error = err.message || String(err);
      pintar();
    }
  });

  async function iniciar() {
    ui.minimizado = Boolean(await GM.getValue('panel_min', false));
    ui.arriba = Boolean(await GM.getValue('panel_arriba', false));
    ui.cfg = await leerConfig();
    if (!ui.cfg.url || !ui.cfg.apiKey) {
      ui.vista = 'config';
      pintar();
      return;
    }
    const diag = estado.leer(CLAVE_DIAGNOSTICO);
    if (diag && diag.pendiente) {
      estado.guardar(null, CLAVE_DIAGNOSTICO);
      try {
        await diagnostico(diag.error || '');
      } catch (e) {
        ui.error = e.message;
        ui.aviso = '';
      }
    }
    const a = estado.leer();
    if (!a) {
      pintar();
      await cargarLista();
      return;
    }
    if (a.paso === 'navegando') {
      await continuarLlenado();
      return;
    }
    if (['llenando', 'lleno', 'emitiendo'].includes(a.paso)) {
      // La página cambió con la boleta a medias: si el portal ya muestra un folio nuevo, se
      // ofrece; si no y el formulario quedó vacío, no se puede seguir sin saber si se emitió.
      await esperar(1500);
      const nuevos = foliosEn(textoPagina())
        .filter((f) => !(a.antes || []).includes(f) && !(a.propios || []).includes(f));
      if (nuevos.length && a.paso !== 'llenando') {
        a.paso = 'folio';
        a.folio = nuevos[0];
        estado.guardar(a);
      } else if (a.paso === 'llenando' || (a.paso === 'lleno' && await formularioVacio())) {
        a.paso = 'error';
        a.error = 'La página se recargó y el formulario quedó vacío. Si alcanzaste a presionar Emitir, '
          + 'no la vuelvas a llenar: busca el folio en Reportes y regístralo a mano. Si no, toca «Volver a llenar».';
        estado.guardar(a);
      } else {
        if (a.paso === 'emitiendo') {
          // Si la página cambió mientras se leía la boleta, se vuelve a mirar la ventana.
          a.leyendo = false;
          a.firmasVistas = [];
          estado.guardar(a);
        }
        vigilarFolio();
      }
    }
    pintar();
  }

  iniciar().catch((e) => {
    ui.error = e.message || String(e);
    pintar();
  });
  setInterval(() => { adjuntarDTEVisto().catch(() => {}); }, 2500);
}());
