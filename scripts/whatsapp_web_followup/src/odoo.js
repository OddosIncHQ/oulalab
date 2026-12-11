// Cliente mínimo de Odoo por JSON-RPC (sin dependencias; usa fetch de Node >=18).
// Autentica con API Key (recomendado) usada como "password" en execute_kw.

export class Odoo {
  constructor({ url, db, login, apiKey }) {
    this.url = url.replace(/\/+$/, '');
    this.db = db;
    this.login = login;
    this.apiKey = apiKey;
    this.uid = null;
  }

  async _rpc(service, method, args) {
    const res = await fetch(`${this.url}/jsonrpc`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        jsonrpc: '2.0',
        method: 'call',
        params: { service, method, args },
        id: Date.now(),
      }),
    });
    const data = await res.json();
    if (data.error) {
      const d = data.error.data || {};
      throw new Error(`Odoo RPC: ${d.message || data.error.message || 'error'}`);
    }
    return data.result;
  }

  async authenticate() {
    this.uid = await this._rpc('common', 'authenticate', [this.db, this.login, this.apiKey, {}]);
    if (!this.uid) throw new Error('Autenticación Odoo falló: revisa ODOO_LOGIN / ODOO_API_KEY / ODOO_DB.');
    return this.uid;
  }

  execute(model, method, args = [], kwargs = {}) {
    return this._rpc('object', 'execute_kw', [this.db, this.uid, this.apiKey, model, method, args, kwargs]);
  }

  searchRead(model, domain, fields, limit = 0) {
    return this.execute(model, 'search_read', [domain, fields], limit ? { limit } : {});
  }

  // Devuelve el id del tag (lo crea si no existe).
  async ensureTag(name) {
    const found = await this.searchRead('crm.tag', [['name', '=', name]], ['id'], 1);
    if (found.length) return found[0].id;
    const ids = await this.execute('crm.tag', 'create', [{ name }]);
    return Array.isArray(ids) ? ids[0] : ids;
  }

  // Lee leads de una etapa que todavía no tengan el tag de "enviado" y tengan teléfono.
  async leadsPendientes(stageName, sentTagId, limit) {
    const domain = [
      ['stage_id.name', '=', stageName],
      ['phone', '!=', false],
      ['tag_ids', 'not in', [sentTagId]],
    ];
    return this.searchRead('crm.lead', domain, ['id', 'contact_name', 'partner_id', 'phone', 'email_from'], limit);
  }

  // Marca un lead como contactado: agrega el tag y deja nota en el chatter.
  async marcarEnviado(leadId, sentTagId, nota) {
    await this.execute('crm.lead', 'write', [[leadId], { tag_ids: [[4, sentTagId]] }]);
    await this.execute('crm.lead', 'message_post', [[leadId]], {
      body: nota,
      message_type: 'comment',
      subtype_xmlid: 'mail.mt_note',
    });
  }
}
