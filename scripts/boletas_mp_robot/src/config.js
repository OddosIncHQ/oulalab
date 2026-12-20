import os from 'node:os';
import path from 'node:path';

function num(valor, porDefecto) {
  if (valor === undefined || valor === null || String(valor).trim() === '') return porDefecto;
  const n = Number(valor);
  return Number.isFinite(n) ? n : porDefecto;
}

// Configuración desde variables de entorno (.env). Los datos del emisor y el modo (pausado,
// ensayo, emitir) NO van acá: se editan en Odoo (Contabilidad › Clientes › Robot de boletas MP).
export function leerConfig(env = process.env) {
  const base = env.ROBOT_DIR || path.join(os.homedir(), '.boletas_mp');
  return {
    odoo: {
      url: env.ODOO_URL || '',
      db: env.ODOO_DB || '',
      login: env.ODOO_LOGIN || '',
      apiKey: env.ODOO_API_KEY || '',
    },
    dirBase: base,
    // Perfil del navegador: guarda la sesión de Mercado Pago. No lo copies ni lo subas a nada.
    perfilDir: env.PERFIL_DIR || path.join(base, 'perfil'),
    bandejaDir: path.join(base, 'pendientes'),
    intervaloMin: num(env.INTERVALO_MIN, 10),
    pantalla: env.PANTALLA || ':99',
    ancho: num(env.ANCHO, 1366),
    alto: num(env.ALTO, 900),
    puertoVnc: num(env.PUERTO_VNC, 5900),
    puertoWeb: num(env.PUERTO_WEB, 6080),
    dirNovnc: env.NOVNC_DIR || '/usr/share/novnc',
    chrome: env.CHROME_PATH || '',
    // Aislamiento (sandbox) de Chrome: vacío = activado salvo que el robot corra como root.
    sandbox: env.CHROME_SANDBOX === 'true' ? true : env.CHROME_SANDBOX === 'false' ? false : null,
    headless: env.HEADLESS === 'true',
    hubUrl: env.HUB_URL || 'https://www.mercadopago.cl/invoice/opt-in/hub',
    portalUrl: (env.PORTAL_URL || 'https://gestion-boletas-mercadopago.qpos.cl').replace(/\/+$/, ''),
    rutEmpresa: env.RUT_EMPRESA || '',
    timeoutMs: num(env.TIMEOUT_S, 45) * 1000,
    loginMinutos: num(env.LOGIN_MINUTOS, 20),
  };
}

export function faltantes(cfg) {
  const out = [];
  for (const [clave, nombre] of [['url', 'ODOO_URL'], ['db', 'ODOO_DB'], ['login', 'ODOO_LOGIN'], ['apiKey', 'ODOO_API_KEY']]) {
    if (!cfg.odoo[clave]) out.push(nombre);
  }
  return out;
}
