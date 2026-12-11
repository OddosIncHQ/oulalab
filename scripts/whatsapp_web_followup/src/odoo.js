// Cliente mínimo de Odoo por JSON-RPC (sin dependencias; usa fetch de Node >=18).
// Autentica con API Key usada como "password" en execute_kw.

export class Odoo {
  constructor({ url, db, login, apiKey }) {
    this.url = url.replace(/\/+$/, '');
    this.db = db;
    this.login = login;
    this.apiKey = apiKey;
    this.uid = null;
    this._commentSubtypeId = null;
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

  searchRead(model, domain, fields, limit = 0, order = '') {
    const kw = {};
    if (limit) kw.limit = limit;
    if (order) kw.order = order;
    return this.execute(model, 'search_read', [domain, fields], kw);
  }

  // ---------- Aviso de leads al responsable ----------

  async ensureTag(name) {
    const found = await this.searchRead('crm.tag', [['name', '=', name]], ['id'], 1);
    if (found.length) return found[0].id;
    const ids = await this.execute('crm.tag', 'create', [{ name }]);
    return Array.isArray(ids) ? ids[0] : ids;
  }

  leadsNuevosSinAvisar(stageName, alertTagId, limit) {
    const domain = [['stage_id.name', '=', stageName], ['tag_ids', 'not in', [alertTagId]]];
    return this.searchRead('crm.lead', domain, ['id', 'contact_name', 'email_from', 'phone'], limit);
  }

  async marcarAvisado(leadIds, alertTagId) {
    if (!leadIds.length) return;
    await this.execute('crm.lead', 'write', [leadIds, { tag_ids: [[4, alertTagId]] }]);
  }

  // ---------- Helpdesk (tickets) ----------

  async teamIdByName(name) {
    const teams = await this.searchRead('helpdesk.team', [['name', '=', name]], ['id']);
    if (!teams.length) return null;
    return teams.map((t) => t.id).sort((a, b) => a - b)[0]; // determinista si hay duplicados
  }

  // Busca un contacto por los últimos 8 dígitos del teléfono. Odoo 19: solo 'phone'.
  async partnerByPhone(digits) {
    const last8 = String(digits).replace(/\D/g, '').slice(-8);
    if (last8.length < 7) return null;
    const found = await this.searchRead('res.partner', [['phone', 'ilike', last8]], ['id', 'name', 'phone'], 5);
    return found.length ? found[0] : null;
  }

  // Ticket de WhatsApp ABIERTO (etapa no plegada) del cliente, si existe.
  // Si el último ticket está cerrado (Solved/Cancelled => fold), no matchea y se abre uno nuevo.
  async ticketAbiertoDeCliente(partnerId) {
    const domain = [
      ['partner_id', '=', partnerId],
      ['name', 'ilike', 'WhatsApp:'],
      ['stage_id.fold', '=', false],
    ];
    const found = await this.searchRead('helpdesk.ticket', domain, ['id'], 1, 'id desc');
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

  // ---------- Respuestas del ticket -> WhatsApp al cliente ----------

  async commentSubtypeId() {
    if (this._commentSubtypeId) return this._commentSubtypeId;
    const ref = await this.execute('ir.model.data', 'check_object_reference', ['mail', 'mt_comment']);
    this._commentSubtypeId = Array.isArray(ref) ? ref[1] : null;
    return this._commentSubtypeId;
  }

  // Respuestas al cliente (subtipo Discusiones) en tickets, posteriores a lastId.
  async ticketRepliesSince(lastId, subtypeId) {
    const domain = [
      ['model', '=', 'helpdesk.ticket'],
      ['id', '>', lastId],
      ['subtype_id', '=', subtypeId],
    ];
    return this.searchRead('mail.message', domain, ['id', 'res_id', 'body', 'author_id'], 50, 'id asc');
  }

  // Datos del ticket y su cliente para poder enviar la respuesta.
  async ticketPartner(ticketId) {
    const t = await this.searchRead('helpdesk.ticket', [['id', '=', ticketId]], ['partner_id'], 1);
    if (!t.length || !t[0].partner_id) return null;
    const partnerId = t[0].partner_id[0];
    const p = await this.searchRead('res.partner', [['id', '=', partnerId]], ['id', 'name', 'phone'], 1);
    return p.length ? p[0] : null;
  }
}
