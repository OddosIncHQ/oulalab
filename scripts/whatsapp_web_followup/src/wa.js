// Envoltorio de whatsapp-web.js en modo SOLO LECTURA: vincula la sesión (QR una sola
// vez) y escucha los mensajes entrantes. No tiene funciones para enviar mensajes ni
// para marcarlos como leídos; lo único que cambia en la cuenta es la presencia (abajo).

import pkg from 'whatsapp-web.js';
import qrcode from 'qrcode-terminal';
import { esChatPersonal, telefonoDeRemitente } from './ids.js';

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

  // Registra un handler para los mensajes entrantes de personas (ignora grupos,
  // estados, canales, avisos del sistema y los mensajes propios).
  // handler({ fromNumber, body, type }).
  onMessage(handler) {
    this.client.on('message', async (msg) => {
      try {
        if (msg.fromMe) return;
        const from = msg.from || '';
        if (!esChatPersonal(from)) return;
        if (TIPOS_IGNORADOS.has(msg.type)) return;
        const fromNumber = await telefonoDeRemitente(from, (lid) => this._resolverLid(lid));
        if (!fromNumber) {
          console.log(`↩️  Mensaje de ${from}: no se pudo obtener el teléfono; omitido.`);
          return;
        }
        await handler({ fromNumber, body: msg.body || '', type: msg.type || 'chat' });
      } catch (e) {
        console.log('⚠️  Error procesando mensaje entrante:', e.message);
      }
    });
  }

  async destroy() {
    if (this._timerPresencia) clearInterval(this._timerPresencia);
    try { await this.client.destroy(); } catch { /* ignore */ }
  }
}
