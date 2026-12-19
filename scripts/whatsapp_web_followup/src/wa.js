// Envoltorio de whatsapp-web.js en modo SOLO LECTURA: vincula la sesión (QR una sola
// vez), escucha los mensajes entrantes y lee los nombres de la agenda. No tiene funciones
// para enviar mensajes ni para marcarlos como leídos; lo único que cambia en la cuenta es
// la presencia (abajo).

import pkg from 'whatsapp-web.js';
import qrcode from 'qrcode-terminal';
import { esChatPersonal, soloDigitos, telefonoDeRemitente } from './ids.js';
import { crearCola } from './cola.js';

const { Client, LocalAuth } = pkg;

// Con una sesión web "disponible", WhatsApp deja de mandar notificaciones push al
// teléfono. Se marca "no disponible" al conectar y se repite cada 10 minutos para que
// el iPhone de la empresa siga avisando los mensajes.
const PRESENCIA_CADA_MS = 10 * 60 * 1000;

// Avisos del sistema que llegan como "mensaje" pero no son de una persona.
const TIPOS_IGNORADOS = new Set([
  'e2e_notification', 'notification', 'notification_template', 'gp2', 'protocol',
  'revoked', 'ciphertext', 'call_log', 'reaction', 'broadcast_notification',
]);

export class WhatsAppWeb {
  constructor({ sessionDir }) {
    this.client = new Client({
      authStrategy: new LocalAuth({ dataPath: sessionDir }),
      puppeteer: {
        headless: true,
        args: ['--no-sandbox', '--disable-setuid-sandbox'],
      },
    });
    this.ready = false;
    this._timerPresencia = null;
  }

  init() {
    return new Promise((resolve, reject) => {
      this.client.on('qr', (qr) => {
        console.log('\n📱 Escanea este QR con el teléfono principal de la empresa:');
        console.log('   WhatsApp › Configuración › Dispositivos vinculados › Vincular un dispositivo\n');
        qrcode.generate(qr, { small: true });
      });
      this.client.on('authenticated', () => console.log('🔐 Sesión de WhatsApp autenticada.'));
      this.client.on('auth_failure', (m) => reject(new Error('Fallo de autenticación WhatsApp: ' + m)));
      this.client.on('disconnected', (motivo) => console.log(`⚠️  WhatsApp desconectado (${motivo}).`));
      this.client.on('ready', async () => {
        this.ready = true;
        await this.marcarNoDisponible();
        this._timerPresencia = setInterval(() => this.marcarNoDisponible(), PRESENCIA_CADA_MS);
        console.log('✅ WhatsApp Web listo (solo lectura).');
        resolve();
      });
      this.client.initialize();
    });
  }

  async marcarNoDisponible() {
    try {
      await this.client.sendPresenceUnavailable();
    } catch (e) {
      console.log('⚠️  No se pudo marcar la presencia como no disponible:', e.message);
    }
  }

  // Id '<número>@c.us' detrás de un '<id>@lid' (o null).
  async _resolverLid(lid) {
    const [r] = await this.client.getContactLidAndPhone([lid]);
    return r && r.pn ? r.pn : null;
  }

  // Nombres del remitente. guardado: como está en la agenda del teléfono de la empresa
  // (null si no está guardado); es el único que sirve para identificar a una clienta.
  // perfil: el que la persona se puso en WhatsApp; solo rotula un lead nuevo.
  async _nombres(msg, fromNumber) {
    let guardado = null;
    let perfil = (msg._data && msg._data.notifyName) || null;
    try {
      let c = await msg.getContact();
      if (c && !perfil && c.pushname) perfil = c.pushname;
      if (c && c.isMyContact && c.name) guardado = c.name;
      // Si llegó como @lid, la agenda puede tenerlo bajo su número.
      else if (fromNumber && String(msg.from || '').endsWith('@lid')) {
        c = await this.client.getContactById(`${fromNumber}@c.us`);
        if (c && c.isMyContact && c.name) guardado = c.name;
      }
    } catch { /* sin nombre */ }
    return { guardado, perfil };
  }

  // Contactos guardados en la agenda: [{ numero, nombre }] (numero null si WhatsApp no lo
  // muestra). Se lee lo que el navegador ya tiene cargado, sin consultar a WhatsApp por
  // cada contacto. Recién vinculada la sesión, la agenda tarda en llegar: se relee cada
  // 5 s hasta que el total deja de cambiar (máximo 90 s).
  async contactosGuardados({ esperaMaxMs = 90000, pasoMs = 5000 } = {}) {
    const leer = () => this.client.pupPage.evaluate(() => {
      const ser = (w) => (w ? w._serialized || String(w) : '');
      return window.require('WAWebCollections').Contact.getModelsArray()
        .map((c) => window.WWebJS.getContactModel(c))
        .filter((c) => c && c.isMyContact && !c.isGroup && !c.isMe && c.name)
        .map((c) => ({ id: ser(c.id), nombre: c.name }));
    });
    let lista = [];
    let previo = -1;
    const fin = Date.now() + esperaMaxMs;
    for (;;) {
      lista = await leer();
      if ((lista.length && lista.length === previo) || Date.now() >= fin) break;
      previo = lista.length;
      await new Promise((r) => setTimeout(r, pasoMs));
    }
    return lista.map(({ id, nombre }) => ({
      numero: id.endsWith('@c.us') ? soloDigitos(id.slice(0, -'@c.us'.length)) : null,
      nombre,
    }));
  }

  // Registra un handler para los mensajes entrantes de personas (ignora grupos,
  // estados, canales, avisos del sistema y los mensajes propios).
  // handler({ fromNumber, body, type, contactName, profileName }).
  // Los mensajes se procesan de a uno y en el orden en que llegan (ver src/cola.js): en
  // paralelo, dos mensajes seguidos de la misma persona creaban dos tickets o dos leads.
  onMessage(handler) {
    const encolar = crearCola();
    this.client.on('message', (msg) => {
      encolar(() => this._procesar(msg, handler)).catch(() => {});
    });
  }

  async _procesar(msg, handler) {
    let fromNumber = null;
    try {
      if (msg.fromMe) return;
      const from = msg.from || '';
      if (!esChatPersonal(from)) return;
      if (TIPOS_IGNORADOS.has(msg.type)) return;
      fromNumber = await telefonoDeRemitente(from, (lid) => this._resolverLid(lid));
      if (!fromNumber) {
        console.log(`↩️  Mensaje de ${from}: no se pudo obtener el teléfono; omitido.`);
        return;
      }
      const { guardado, perfil } = await this._nombres(msg, fromNumber);
      await handler({
        fromNumber, body: msg.body || '', type: msg.type || 'chat', contactName: guardado, profileName: perfil,
      });
    } catch (e) {
      console.log(`⚠️  Error procesando el mensaje${fromNumber ? ` de +${fromNumber}` : ''}: ${e.message}`);
    }
  }

  async destroy() {
    if (this._timerPresencia) clearInterval(this._timerPresencia);
    try { await this.client.destroy(); } catch { /* ignore */ }
  }
}
