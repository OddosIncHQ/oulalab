// Navegador del robot: Chromium con un perfil propio que guarda la sesión de Mercado Pago.
// Corre con ventana (en la pantalla virtual de la VM), el mismo navegador en que se inició
// sesión: para Mercado Pago es siempre el mismo equipo. No esconde que es automatizado.
import fs from 'node:fs';
import path from 'node:path';
import { chromium } from 'playwright';

import { asegurarPantalla } from './pantalla.js';

function vivo(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

// Un solo proceso a la vez usa el perfil (el servicio o el inicio de sesión).
function tomarCandado(cfg) {
  fs.mkdirSync(cfg.dirBase, { recursive: true });
  const archivo = path.join(cfg.dirBase, 'navegador.lock');
  if (fs.existsSync(archivo)) {
    const pid = Number(fs.readFileSync(archivo, 'utf8').trim());
    if (pid && pid !== process.pid && vivo(pid)) {
      const e = new Error(`El navegador del robot está en uso por otro proceso (pid ${pid}).`);
      e.ocupado = true;
      throw e;
    }
  }
  fs.writeFileSync(archivo, String(process.pid));
  return () => {
    try {
      if (Number(fs.readFileSync(archivo, 'utf8').trim()) === process.pid) fs.unlinkSync(archivo);
    } catch { /* ya no está */ }
  };
}

// Chrome corre aislado (sandbox), salvo como root, donde no se puede. Playwright lo apaga por
// defecto (--no-sandbox, con un aviso amarillo en la ventana); el robot lo enciende.
function usarSandbox(cfg) {
  if (cfg.sandbox !== null && cfg.sandbox !== undefined) return cfg.sandbox;
  return !(typeof process.getuid === 'function' && process.getuid() === 0);
}

export async function abrirNavegador(cfg, log = console.log) {
  if (!cfg.headless) await asegurarPantalla(cfg);
  const soltar = tomarCandado(cfg);
  try {
    fs.mkdirSync(cfg.perfilDir, { recursive: true, mode: 0o700 });
    let sandbox = usarSandbox(cfg);
    const abrir = () => chromium.launchPersistentContext(cfg.perfilDir, {
      headless: cfg.headless,
      chromiumSandbox: sandbox,
      executablePath: cfg.chrome || undefined,
      viewport: null,
      locale: 'es-CL',
      timezoneId: 'America/Santiago',
      acceptDownloads: true,
      args: [
        `--window-size=${cfg.ancho},${cfg.alto}`,
        '--window-position=0,0',
        '--no-first-run',
        '--no-default-browser-check',
        '--disable-dev-shm-usage',
      ],
      env: { ...process.env, DISPLAY: cfg.pantalla },
    });
    let ctx;
    try {
      ctx = await abrir();
    } catch (e) {
      if (!sandbox || !/sandbox/i.test(String(e && e.message))) throw e;
      log('⚠️ Chrome no pudo partir aislado (sandbox) en este equipo: parte sin aislamiento.');
      sandbox = false;
      ctx = await abrir();
    }
    ctx.setDefaultTimeout(cfg.timeoutMs);
    ctx.setDefaultNavigationTimeout(Math.max(cfg.timeoutMs, 60000));
    const cerrar = ctx.close.bind(ctx);
    ctx.close = async () => {
      try { await cerrar(); } finally { soltar(); }
    };
    return ctx;
  } catch (e) {
    soltar();
    throw e;
  }
}
