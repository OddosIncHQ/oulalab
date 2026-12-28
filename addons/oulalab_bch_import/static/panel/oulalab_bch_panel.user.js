// ==UserScript==
// @name         OulaLab · Cartola Banco de Chile → Odoo
// @namespace    oulalab
// @version      1.1.0
// @description  Lee la tabla de movimientos de Banconexión 2.0 y los envía a Odoo (módulo oulalab_bch_import), sin descargar archivo. Compatible con Tampermonkey (Chrome) y Userscripts (Safari/iPad).
// @match        https://*.portalempresas.bancochile.cl/*
// @run-at       document-idle
// @grant        GM.xmlHttpRequest
// @grant        GM_xmlhttpRequest
// @connect      we.oulalab.com
// ==/UserScript==

(function () {
  "use strict";

  // ======================= CONFIG =======================
  const CONFIG = {
    ODOO_URL: "https://we.oulalab.com/oulalab/bch/push",
    TOKEN: "___PON_TU_TOKEN_AQUI___", // = parámetro de sistema oulalab_bch.import_token
    JOURNAL: "BCH",
  };
  // ======================================================

  const norm = (s) => (s || "").replace(/\s+/g, " ").trim().toLowerCase();

  // Parsea montos en formato chileno: "18.399.295" -> 18399295. Devuelve entero
  // positivo (el signo lo define la columna Cargos/Abonos).
  function parseCLP(txt) {
    if (!txt) return 0;
    let s = String(txt).replace(/[\s$]/g, "");
    if (!s || s === "-" || s === "—") return 0;
    const neg = /^-/.test(s) || /^\(.*\)$/.test(s);
    s = s.replace(/[()]/g, "").replace(/^-/, "");
    // quita separador de miles (punto) y decimales (coma, CLP no usa)
    s = s.replace(/\./g, "").replace(/,\d+$/, "").replace(/,/g, "");
    const n = parseInt(s || "0", 10) || 0;
    return neg ? -n : n;
  }

  function toISO(ddmmyyyy) {
    const m = String(ddmmyyyy).trim().match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})$/);
    if (!m) return null;
    const [, d, mo, y] = m;
    return `${y}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
  }

  // Encuentra la tabla de movimientos por los nombres de sus columnas.
  function findTable() {
    const tables = Array.from(document.querySelectorAll("table"));
    for (const t of tables) {
      const heads = Array.from(t.querySelectorAll("th, thead td")).map((h) =>
        norm(h.textContent)
      );
      const hasFecha = heads.some((h) => h.includes("fecha"));
      const hasCargo = heads.some((h) => h.includes("cargo"));
      const hasAbono = heads.some((h) => h.includes("abono"));
      if (hasFecha && (hasCargo || hasAbono)) return t;
    }
    return null;
  }

  function headerIndex(table) {
    const heads = Array.from(table.querySelectorAll("th, thead td")).map((h) =>
      norm(h.textContent)
    );
    const find = (...keys) =>
      heads.findIndex((h) => keys.some((k) => h.includes(k)));
    return {
      fecha: find("fecha"),
      desc: find("descrip", "glosa", "detalle"),
      docto: find("docto", "documento", "n° docto", "nro"),
      cargo: find("cargo"),
      abono: find("abono"),
    };
  }

  function scrape() {
    const table = findTable();
    if (!table) throw new Error("No encontré la tabla de movimientos en la página.");
    const idx = headerIndex(table);
    if (idx.fecha < 0) throw new Error("No ubiqué la columna 'Fecha'.");

    const rows = Array.from(table.querySelectorAll("tbody tr"));
    const movs = [];
    for (const tr of rows) {
      const cells = Array.from(tr.querySelectorAll("td")).map((c) =>
        c.textContent.trim()
      );
      if (!cells.length) continue;
      const date = toISO(cells[idx.fecha]);
      if (!date) continue; // fila sin fecha válida (encabezado/subtotal)

      const cargo = idx.cargo >= 0 ? parseCLP(cells[idx.cargo]) : 0;
      const abono = idx.abono >= 0 ? parseCLP(cells[idx.abono]) : 0;
      const amount = Math.abs(abono) - Math.abs(cargo);
      if (!amount) continue;

      movs.push({
        date,
        payment_ref: idx.desc >= 0 ? cells[idx.desc] : "Movimiento Banco de Chile",
        amount,
        external_id: idx.docto >= 0 ? cells[idx.docto] || "" : "",
      });
    }
    return movs;
  }

  // Elige la API GM disponible: GM.xmlHttpRequest (Userscripts/Safari/iPad,
  // Tampermonkey moderno) o GM_xmlhttpRequest (clásico). Usa el contexto de la
  // extensión, por lo que evade el CSP de la página del banco.
  function gmRequest(opts) {
    const fn =
      (typeof GM !== "undefined" && GM && GM.xmlHttpRequest) ||
      (typeof GM_xmlhttpRequest !== "undefined" && GM_xmlhttpRequest) ||
      null;
    if (!fn) throw new Error("Falta permiso GM.xmlHttpRequest / GM_xmlhttpRequest en el gestor de userscripts.");
    return fn(opts);
  }

  function send(movs) {
    return new Promise((resolve, reject) => {
      gmRequest({
        method: "POST",
        url: CONFIG.ODOO_URL,
        headers: { "Content-Type": "application/json" },
        data: JSON.stringify({
          jsonrpc: "2.0",
          method: "call",
          params: {
            token: CONFIG.TOKEN,
            journal_code: CONFIG.JOURNAL,
            movements: movs,
          },
        }),
        onload: (r) => {
          try {
            const body = JSON.parse(r.responseText);
            if (body.error) return reject(new Error(JSON.stringify(body.error)));
            resolve(body.result || body);
          } catch (e) {
            reject(new Error("Respuesta no válida: " + r.responseText.slice(0, 200)));
          }
        },
        onerror: () => reject(new Error("Error de red al llamar a Odoo.")),
      });
    });
  }

  function toast(msg, ok = true) {
    let box = document.getElementById("oula-bch-toast");
    if (!box) {
      box = document.createElement("div");
      box.id = "oula-bch-toast";
      box.style.cssText =
        "position:fixed;bottom:76px;right:20px;z-index:2147483647;max-width:340px;" +
        "padding:12px 14px;border-radius:10px;font:13px/1.4 system-ui,sans-serif;" +
        "color:#fff;box-shadow:0 6px 20px rgba(0,0,0,.25);white-space:pre-wrap";
      document.body.appendChild(box);
    }
    box.style.background = ok ? "#166534" : "#991b1b";
    box.textContent = msg;
    box.style.opacity = "1";
    clearTimeout(box._t);
    box._t = setTimeout(() => (box.style.opacity = "0"), 6000);
  }

  async function run(btn) {
    try {
      btn.disabled = true;
      btn.textContent = "Leyendo…";
      const movs = scrape();
      if (!movs.length) {
        toast("No encontré movimientos en la tabla visible.", false);
        return;
      }
      btn.textContent = `Enviando ${movs.length}…`;
      const res = await send(movs);
      if (res.error) {
        toast("Odoo rechazó: " + res.error, false);
      } else {
        toast(
          `✓ Odoo\nEnviados: ${movs.length}\nCreados: ${res.created_count}\n` +
            `Omitidos (ya existían): ${res.skipped}` +
            (res.errors && res.errors.length ? `\nErrores: ${res.errors.length}` : ""),
          true
        );
      }
    } catch (e) {
      toast("Error: " + e.message, false);
    } finally {
      btn.disabled = false;
      btn.textContent = "Enviar a Odoo";
    }
  }

  function injectButton() {
    if (document.getElementById("oula-bch-btn")) return;
    const btn = document.createElement("button");
    btn.id = "oula-bch-btn";
    btn.textContent = "Enviar a Odoo";
    btn.style.cssText =
      "position:fixed;bottom:20px;right:20px;z-index:2147483647;padding:10px 16px;" +
      "border:0;border-radius:10px;background:#111827;color:#fff;font:600 13px system-ui;" +
      "cursor:pointer;box-shadow:0 6px 20px rgba(0,0,0,.25)";
    btn.addEventListener("click", () => run(btn));
    document.body.appendChild(btn);
  }

  const obs = new MutationObserver(() => injectButton());
  obs.observe(document.documentElement, { childList: true, subtree: true });
  injectButton();
})();
