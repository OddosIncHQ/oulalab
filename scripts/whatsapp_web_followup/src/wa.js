// Envoltorio de whatsapp-web.js: sesión persistente (QR una sola vez),
// resolución de números y envío de mensajes.

import pkg from 'whatsapp-web.js';
import qrcode from 'qrcode-terminal';

const { Client, LocalAuth } = pkg;

export class WhatsAppWeb {
  constructor({ sessionDir, defaultCountryCode }) {
    this.defaultCountryCode = String(defaultCountryCode || '56');
    this.client = new Client({
      authStrategy: new LocalAuth({ dataPath: sessionDir }),
      puppeteer: {
        headless: true,
        args: ['--no-sandbox', '--disable-setuid-sandbox'],
      },
    });
    this.ready = false;
  }

  // Normaliza un teléfono a solo dígitos con código país.
  normalize(raw) {
    let d = String(raw || '').replace(/\D/g, '');
    if (!d) return null;
    // Quitar prefijo internacional 00.
    if (d.startsWith('00')) d = d.slice(2);
    // Si no trae código país, anteponerlo.
    if (!d.startsWith(this.defaultCountryCode)) {
      // Chile: móvil local de 9 dígitos que empieza en 9.
      d = this.defaultCountryCode + d;
    }
    return d;
  }

  init() {
    return new Promise((resolve, reject) => {
      this.client.on('qr', (qr) => {
        console.log('\n📱 Escanea este QR con WhatsApp del teléfono de la empresa');
        console.log('   (WhatsApp > Dispositivos vinculados > Vincular dispositivo):\n');
        qrcode.generate(qr, { small: true });
      });
      this.client.on('authenticated', () => console.log('🔐 Sesión de WhatsApp autenticada.'));
      this.client.on('auth_failure', (m) => reject(new Error('Fallo de autenticación WhatsApp: ' + m)));
      this.client.on('ready', () => {
        this.ready = true;
        console.log('✅ WhatsApp Web listo.');
        resolve();
      });
      this.client.initialize();
    });
  }

  // Resuelve el chatId serializado correcto (maneja el 9 de más de algunos países).
  async resolveChatId(phone) {
    const num = this.normalize(phone);
    if (!num) return null;
    try {
      const id = await this.client.getNumberId(num);
      return id ? id._serialized : null; // null => el número no tiene WhatsApp
    } catch {
      return `${num}@c.us`;
    }
  }

  async send(phone, message) {
    const chatId = await this.resolveChatId(phone);
    if (!chatId) return { ok: false, reason: 'sin_whatsapp' };
    await this.client.sendMessage(chatId, message);
    return { ok: true, chatId };
  }

  // Registra un handler para mensajes entrantes de personas (ignora grupos,
  // estados y los mensajes propios). handler({ fromNumber, body }).
  onMessage(handler) {
    this.client.on('message', async (msg) => {
      try {
        if (msg.fromMe) return;
        const from = msg.from || '';
        if (from.endsWith('@g.us') || from === 'status@broadcast') return;
        if (!from.endsWith('@c.us')) return;
        const fromNumber = from.replace('@c.us', '');
        await handler({ fromNumber, body: msg.body || '' });
      } catch (e) {
        console.log('⚠️  Error procesando mensaje entrante:', e.message);
      }
    });
  }

  async destroy() {
    try { await this.client.destroy(); } catch { /* ignore */ }
  }
}
