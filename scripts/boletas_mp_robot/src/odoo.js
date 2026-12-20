// Cliente mínimo de Odoo por JSON-RPC (fetch de Node >= 18), con API Key como contraseña.
// Las llamadas del robot van al modelo oulalab.boleta.robot (módulo oulalab_buk_sii_import).

const HTTP_TRANSITORIOS = new Set([429, 502, 503, 504]);
const MODELO = 'oulalab.boleta.robot';

function transitorio(mensaje) {
  const e = new Error(mensaje);
  e.transitorio = true;
  return e;
}

export class Odoo {
  constructor({ url, db, login, apiKey, timeoutMs = 120000 }) {
    this.url = String(url || '').replace(/\/+$/, '');
    this.db = db;
    this.login = login;
    this.apiKey = apiKey;
    this.timeoutMs = timeoutMs;
    this.uid = null;
  }

  // Errores de red, de tiempo y HTTP 429/502/503/504 (p. ej. Odoo.sh reconstruyendo) salen con
  // e.transitorio = true; los errores de Odoo (permisos, validaciones) no.
  async _rpc(service, method, args) {
    let res;
    try {
      res = await fetch(`${this.url}/jsonrpc`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ jsonrpc: '2.0', method: 'call', params: { service, method, args }, id: Date.now() }),
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch (e) {
      const motivo = e && e.name === 'TimeoutError'
        ? `sin respuesta en ${Math.round(this.timeoutMs / 1000)} s`
        : (e && e.cause && e.cause.code) || (e && e.message) || 'error de red';
      throw transitorio(`sin conexión con Odoo (${motivo})`);
    }
    if (!res.ok) {
      await res.text().catch(() => {});
      const e = new Error(`Odoo respondió HTTP ${res.status}`);
      if (HTTP_TRANSITORIOS.has(res.status)) e.transitorio = true;
      throw e;
    }
    let data;
    try {
      data = await res.json();
    } catch {
      throw transitorio('Odoo respondió algo que no es JSON (¿en mantención?)');
    }
    if (data.error) {
      const d = data.error.data || {};
      throw new Error(`Odoo: ${d.message || data.error.message || 'error'}`);
    }
    return data.result;
  }

  async authenticate() {
    this.uid = await this._rpc('common', 'authenticate', [this.db, this.login, this.apiKey, {}]);
    if (!this.uid) throw new Error('Autenticación Odoo falló: revisa ODOO_LOGIN / ODOO_API_KEY / ODOO_DB.');
    return this.uid;
  }

  async execute(model, method, args = [], kwargs = {}) {
    if (!this.uid) await this.authenticate();
    return this._rpc('object', 'execute_kw', [this.db, this.uid, this.apiKey, model, method, args, kwargs]);
  }

  robotCiclo() {
    return this.execute(MODELO, 'robot_ciclo', []);
  }

  robotEstado(estado, mensaje = '') {
    return this.execute(MODELO, 'robot_estado', [estado, String(mensaje || '').slice(0, 500)]);
  }

  robotTomar(emisionId, modo) {
    return this.execute(MODELO, 'robot_tomar', [emisionId, modo]);
  }

  robotResultado(emisionId, resultado) {
    return this.execute(MODELO, 'robot_resultado', [emisionId, resultado]);
  }

  robotReconocimiento(archivos, mensaje = '') {
    return this.execute(MODELO, 'robot_reconocimiento', [archivos, mensaje]);
  }
}
