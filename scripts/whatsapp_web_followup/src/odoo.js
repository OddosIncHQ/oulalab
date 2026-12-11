// Cliente mínimo de Odoo por JSON-RPC (sin dependencias; usa fetch de Node >=18).
// Autentica con API Key usada como "password" en execute_kw.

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
      body: JSON.stringify({ jsonrpc: '2.0', method: 'call', params: { service, method, args }, id: Date.now() }),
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

  // ---------- Aviso de leads al responsable ----------

  async ensureTag(name) {
    const found = await this.searchRead('crm.tag', [['name', '=', name]], ['id'], 1);
    if (found.length) return found[0].id;
    const ids = await this.execute('crm.tag', 'create', [{ name }]);
    return Array.isArray(ids) ? ids[0] : ids;
  }

  // Leads nuevos en la etapa que todavía no fueron avisados.
  leadsNuevosSinAvisar(stageName, alertTagId, limit) {
    const domain = [
      ['stage_id.name', '=', stageName],
      ['tag_ids', 'not in', [alertTagId]],
    ];
    return this.searchRead('crm.lead', domain, ['id', 'contact_name', 'email_from', 'phone'], limit);
  }

  async marcarAvisado(leadIds, alertTagId) {
    if (!leadIds.length) return;
    await this.execute('crm.lead', 'write', [leadIds, { tag_ids: [[4, alertTagId]] }]);
  }

  // ---------- Helpdesk (tickets desde mensajes entrantes) ----------

  async teamIdByName(name) {
    const teams = await this.searchRead('helpdesk.team', [['name', '=', name]], ['id'], 0);
    if (!teams.length) return null;
    // Determinista si hay nombres duplicados: el id más bajo.
    return teams.map((t) => t.id).sort((a, b) => a - b)[0];
  }

  // Busca un contacto por los últimos 8 dígitos del teléfono (robusto a formato/país).
  async partnerByPhone(digits) {
    const last8 = String(digits).replace(/\D/g, '').slice(-8);
    if (last8.length < 7) return null;
    const domain = ['|', ['phone', 'ilike', last8], ['mobile', 'ilike', last8]];
    const found = await this.searchRead('res.partner', domain, ['id', 'name', 'phone', 'mobile'], 5);
    return found.length ? found[0] : null;
  }

  // Ticket de WhatsApp abierto reciente para un contacto (para no duplicar).
  async ticketAbiertoReciente(partnerId, horas) {
    const desde = new Date(Date.now() - horas * 3600 * 1000).toISOString().slice(0, 19).replace('T', ' ');
    const domain = [
      ['partner_id', '=', partnerId],
      ['name', 'ilike', 'WhatsApp:'],
      ['create_date', '>=', desde],
    ];
    const found = await this.searchRead('helpdesk.ticket', domain, ['id'], 1);
    return found.length ? found[0].id : null;
  }

  createTicket({ name, partnerId, teamId, description }) {
    const vals = { name, description };
    if (partnerId) vals.partner_id = partnerId;
    if (teamId) vals.team_id = teamId;
    return this.execute('helpdesk.ticket', 'create', [vals]);
  }

  postChatter(model, id, body) {
    return this.execute(model, 'message_post', [[id]], {
      body, message_type: 'comment', subtype_xmlid: 'mail.mt_note',
    });
  }
}
