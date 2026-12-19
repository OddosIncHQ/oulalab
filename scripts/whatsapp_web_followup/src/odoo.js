// Cliente mínimo de Odoo por JSON-RPC (sin dependencias; usa fetch de Node >=18).
// Autentica con API Key usada como "password" en execute_kw.

// Respuestas HTTP que significan "Odoo no está disponible ahora" (p. ej. Odoo.sh
// reconstruyendo tras un merge): el mensaje se puede reintentar más tarde.
const HTTP_TRANSITORIOS = new Set([429, 502, 503, 504]);

function transitorio(mensaje) {
  const e = new Error(mensaje);
  e.transitorio = true;
  return e;
}

export class Odoo {
  constructor({ url, db, login, apiKey, timeoutMs = 60000 }) {
    this.url = url.replace(/\/+$/, '');
    this.db = db;
    this.login = login;
    this.apiKey = apiKey;
    this.timeoutMs = timeoutMs;
    this.uid = null;
  }

  // Los errores de red, de tiempo y los HTTP de HTTP_TRANSITORIOS salen con
  // e.transitorio = true; los errores que devuelve Odoo (permisos, validaciones) no.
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

  // Nota sobre message_post: por RPC el cuerpo llega como texto y Odoo lo escaparía;
  // body_is_html: true hace que lo trate como HTML (Odoo deja un aviso en su log).

  searchRead(model, domain, fields, limit = 0, order = '') {
    const kw = {};
    if (limit) kw.limit = limit;
    if (order) kw.order = order;
    return this.execute(model, 'search_read', [domain, fields], kw);
  }

  // ---------- Aviso de leads al responsable (por Odoo, nunca por WhatsApp) ----------

  // Id de la etiqueta CRM; con crear=false no la crea si no existe (modo en seco).
  async tagId(name, crear = true) {
    const found = await this.searchRead('crm.tag', [['name', '=', name]], ['id'], 1);
    if (found.length) return found[0].id;
    if (!crear) return null;
    const ids = await this.execute('crm.tag', 'create', [{ name }]);
    return Array.isArray(ids) ? ids[0] : ids;
  }

  // Leads de la etapa sin la etiqueta de "ya avisado", creados en los últimos sinceDays
  // días (así la primera ejecución no avisa todos los leads antiguos de la etapa).
  leadsNuevosSinAvisar(stageName, alertTagId, limit, sinceDays = 0) {
    const domain = [['stage_id.name', '=', stageName]];
    if (alertTagId) domain.push(['tag_ids', 'not in', [alertTagId]]);
    if (sinceDays > 0) {
      const desde = new Date(Date.now() - sinceDays * 86400000).toISOString().slice(0, 19).replace('T', ' ');
      domain.push(['create_date', '>=', desde]);
    }
    return this.searchRead('crm.lead', domain, ['id', 'name'], limit, 'id asc');
  }

  async marcarAvisado(leadIds, alertTagId) {
    if (!leadIds.length) return;
    await this.execute('crm.lead', 'write', [leadIds, { tag_ids: [[4, alertTagId]] }]);
  }

  // Partner del usuario de Odoo con ese login (para mencionarlo en el aviso).
  async partnerDeUsuario(login) {
    if (!login) return null;
    const u = await this.searchRead('res.users', [['login', '=', login]], ['partner_id'], 1);
    return u.length && u[0].partner_id ? u[0].partner_id[0] : null;
  }

  // Partners de varios usuarios (por login), en el mismo orden; omite los que no existen.
  async partnersDeUsuarios(logins) {
    const out = [];
    for (const login of logins) {
      const pid = await this.partnerDeUsuario(login);
      if (pid) out.push(pid);
    }
    return out;
  }

  // Nota interna en el lead que menciona a partnerIds: Odoo se la notifica por correo o en
  // su bandeja, según la preferencia de cada usuario (también al usuario del puente, que
  // por defecto no recibe avisos de lo que él mismo publica). Al lead no le llega nada.
  avisarEnLead(leadId, partnerIds, body) {
    return this.execute('crm.lead', 'message_post', [[leadId]], {
      body, body_is_html: true, message_type: 'comment', subtype_xmlid: 'mail.mt_note',
      partner_ids: partnerIds, notify_author_mention: true,
    });
  }

  // Deja a partnerIds como seguidores del registro (no duplica a quien ya sigue).
  seguir(model, id, partnerIds) {
    return this.execute(model, 'message_subscribe', [[id]], { partner_ids: partnerIds });
  }

  // ---------- Prospectos: números que no están en Contactos -> CRM ----------

  async crmTeamId(nombre) {
    const r = await this.searchRead('crm.team', [['name', '=', nombre]], ['id']);
    return r.length ? r.map((t) => t.id).sort((a, b) => a - b)[0] : null;
  }

  async crmStageId(nombre) {
    const r = await this.searchRead('crm.stage', [['name', '=', nombre]], ['id'], 1, 'sequence, id');
    return r.length ? r[0].id : null;
  }

  async usuarioId(login) {
    if (!login) return null;
    const r = await this.searchRead('res.users', [['login', '=', login]], ['id'], 1);
    return r.length ? r[0].id : null;
  }

  // Lead abierto con ese teléfono: activo, no ganado, en una etapa no plegada y que no sea
  // de cierre (etapasCerradas, por nombre). El más reciente si hay varios.
  async leadAbiertoPorTelefono(digits, etapasCerradas = []) {
    const d = String(digits || '').replace(/\D/g, '');
    if (d.length < 8) return null;
    const base = [['active', '=', true], ['stage_id.is_won', '=', false], ['stage_id.fold', '=', false]];
    if (etapasCerradas.length) base.push(['stage_id.name', 'not in', etapasCerradas]);
    let r = await this.searchRead('crm.lead', [...base, ['phone_sanitized', '=', `+${d}`]], ['id'], 1, 'id desc');
    if (!r.length) {
      const last8 = d.slice(-8);
      r = await this.searchRead(
        'crm.lead', [...base, '|', ['phone_sanitized', 'ilike', last8], ['phone', 'ilike', last8]], ['id'], 1, 'id desc',
      );
    }
    return r.length ? r[0].id : null;
  }

  // Oportunidad nueva en el embudo. Sin el aviso automático de "te asignaron": el aviso es
  // la nota que deja el puente (con el contexto del mensaje).
  async crearLead({ name, contactName, phone, teamId, stageId, userId, tagIds, description }) {
    const vals = { name, type: 'opportunity', phone, description };
    if (contactName) vals.contact_name = contactName;
    if (teamId) vals.team_id = teamId;
    if (stageId) vals.stage_id = stageId;
    if (userId) vals.user_id = userId;
    if (tagIds && tagIds.length) vals.tag_ids = [[6, 0, tagIds]];
    const r = await this.execute('crm.lead', 'create', [vals], { context: { mail_auto_subscribe_no_notify: true } });
    return Array.isArray(r) ? r[0] : r;
  }

  // Nota interna en el lead; menciona a partnerIds (Odoo les avisa según su preferencia).
  notaEnLead(leadId, body, partnerIds = []) {
    return this.execute('crm.lead', 'message_post', [[leadId]], {
      body, body_is_html: true, message_type: 'comment', subtype_xmlid: 'mail.mt_note',
      partner_ids: partnerIds, notify_author_mention: true,
    });
  }

  // ---------- Soporte (tickets) ----------

  async teamIdByName(name) {
    const teams = await this.searchRead('helpdesk.team', [['name', '=', name]], ['id']);
    if (!teams.length) return null;
    return teams.map((t) => t.id).sort((a, b) => a - b)[0]; // determinista si hay duplicados
  }

  async teamExiste(id) {
    const t = await this.searchRead('helpdesk.team', [['id', '=', id]], ['id'], 1);
    return t.length > 0;
  }

  // Contacto por teléfono. Primero por phone_sanitized, que Odoo guarda en formato
  // internacional (+56912345678) sin importar cómo se escribió el número (con espacios,
  // sin código país...). Si no hay, por los últimos 8 dígitos (números mal guardados).
  async partnerByPhone(digits) {
    const d = String(digits || '').replace(/\D/g, '');
    if (d.length < 8) return null;
    const campos = ['id', 'name', 'email', 'partner_share', 'category_id'];
    let found = await this.searchRead('res.partner', [['phone_sanitized', '=', `+${d}`]], campos, 1);
    if (!found.length) {
      const last8 = d.slice(-8);
      found = await this.searchRead(
        'res.partner', ['|', ['phone_sanitized', 'ilike', last8], ['phone', 'ilike', last8]], campos, 1,
      );
    }
    return found.length ? found[0] : null;
  }

  // Personas de Contactos (sin empresas ni direcciones de despacho/facturación), para
  // identificar por el nombre guardado en WhatsApp. Se leen por lotes.
  async partnersIndividuos() {
    const LOTE = 2000;
    const dominio = [['is_company', '=', false], ['type', '=', 'contact']];
    const campos = ['id', 'name', 'email', 'phone', 'phone_sanitized', 'partner_share', 'category_id'];
    const todos = [];
    for (let offset = 0; ; offset += LOTE) {
      const lote = await this.execute('res.partner', 'search_read', [dominio, campos], { limit: LOTE, offset, order: 'id' });
      todos.push(...lote);
      if (lote.length < LOTE) return todos;
    }
  }

  // Etiqueta de contacto (Contactos › Configuración › Etiquetas) por nombre exacto; null si no existe.
  async categoriaContactoId(nombre) {
    if (!nombre) return null;
    const r = await this.searchRead('res.partner.category', [['name', '=', nombre]], ['id'], 1);
    return r.length ? r[0].id : null;
  }

  // Agrega el teléfono SOLO si el contacto no tiene uno (relee justo antes de escribir).
  async setTelefonoSiVacio(partnerId, phone) {
    const [p] = await this.execute('res.partner', 'read', [[partnerId], ['phone']]);
    if (!p || p.phone) return false;
    await this.execute('res.partner', 'write', [[partnerId], { phone }]);
    return true;
  }

  // Ticket de WhatsApp ABIERTO (etapa no plegada) del cliente, si existe.
  // Si el último ticket está cerrado (Solved/Cancelled => fold), no calza y se abre uno nuevo.
  async ticketAbiertoDeCliente(partnerId) {
    const domain = [
      ['partner_id', '=', partnerId],
      ['name', 'ilike', 'WhatsApp:'],
      ['stage_id.fold', '=', false],
    ];
    const found = await this.searchRead('helpdesk.ticket', domain, ['id'], 1, 'id desc');
    return found.length ? found[0].id : null;
  }

  // Al crear el ticket con partner_id, Soporte deja al cliente como seguidor: así le
  // llegan por correo las respuestas que el equipo envíe desde el ticket.
  createTicket({ name, partnerId, teamId, description }) {
    const vals = { name, description };
    if (partnerId) vals.partner_id = partnerId;
    if (teamId) vals.team_id = teamId;
    return this.execute('helpdesk.ticket', 'create', [vals]);
  }

  // Mensaje del cliente en su ticket, como si hubiera llegado por correo: queda a su
  // nombre y Odoo avisa a los seguidores internos. Al autor Odoo no se lo reenvía.
  postMensajeCliente(ticketId, partnerId, body) {
    return this.execute('helpdesk.ticket', 'message_post', [[ticketId]], {
      body, body_is_html: true, message_type: 'comment', subtype_xmlid: 'mail.mt_comment', author_id: partnerId,
    });
  }

  // Nota interna en el ticket (solo la ve el equipo); menciona a partnerIds.
  postNotaInterna(ticketId, body, partnerIds = []) {
    return this.execute('helpdesk.ticket', 'message_post', [[ticketId]], {
      body, body_is_html: true, message_type: 'comment', subtype_xmlid: 'mail.mt_note',
      partner_ids: partnerIds, notify_author_mention: true,
    });
  }
}
