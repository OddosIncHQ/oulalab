// Pantalla virtual (Xvfb) donde corre el navegador del robot, y la vista remota (x11vnc +
// noVNC) que se usa solo para iniciar sesión. Todo escucha solo en localhost de la VM: se
// llega por un túnel SSH desde Cloud Shell, cuya vista previa web exige tu cuenta de Google.
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';

export const esperar = (ms) => new Promise((r) => setTimeout(r, ms));

function vivo(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

export async function asegurarPantalla(cfg) {
  const n = String(cfg.pantalla).replace(':', '');
  const candado = `/tmp/.X${n}-lock`;
  if (fs.existsSync(candado)) {
    const pid = Number(fs.readFileSync(candado, 'utf8').trim());
    if (pid && vivo(pid)) {
      process.env.DISPLAY = cfg.pantalla;
      return;
    }
    try { fs.unlinkSync(candado); } catch { /* lo recrea Xvfb */ }
  }
  let error = null;
  const xvfb = spawn('Xvfb', [cfg.pantalla, '-screen', '0', `${cfg.ancho}x${cfg.alto}x24`, '-nolisten', 'tcp'],
    { detached: true, stdio: 'ignore' });
  xvfb.on('error', (e) => { error = e; });
  xvfb.unref();
  for (let i = 0; i < 60 && !error && !fs.existsSync(candado); i++) await esperar(100);
  if (error || !fs.existsSync(candado)) {
    throw new Error(`No pude iniciar la pantalla virtual (Xvfb): ${error ? error.message : 'sin respuesta'}. ¿Corriste instalar.sh?`);
  }
  process.env.DISPLAY = cfg.pantalla;
}

function puertoAbierto(puerto) {
  return new Promise((resolve) => {
    const s = net.connect({ port: puerto, host: '127.0.0.1' });
    s.once('connect', () => { s.destroy(); resolve(true); });
    s.once('error', () => resolve(false));
  });
}

async function esperarPuerto(puerto, ms = 10000) {
  const fin = Date.now() + ms;
  while (Date.now() < fin) {
    if (await puertoAbierto(puerto)) return true;
    await esperar(200);
  }
  return false;
}

// Carpeta web de noVNC con una portada que conecta sola y ajusta la pantalla al tamaño de la
// ventana (útil en el iPad).
export function prepararWebNovnc(origen, destino) {
  if (!fs.existsSync(path.join(origen, 'vnc.html'))) {
    throw new Error(`No encuentro noVNC en ${origen}. ¿Corriste instalar.sh?`);
  }
  fs.mkdirSync(destino, { recursive: true });
  for (const nombre of fs.readdirSync(origen)) {
    if (nombre === 'index.html') continue;
    const enlace = path.join(destino, nombre);
    if (!fs.existsSync(enlace)) fs.symlinkSync(path.join(origen, nombre), enlace);
  }
  fs.writeFileSync(path.join(destino, 'index.html'),
    '<!doctype html><meta charset="utf-8"><title>Robot de boletas</title>'
    + '<meta http-equiv="refresh" content="0; url=vnc.html?autoconnect=1&resize=scale&reconnect=1&path=websockify">\n');
  return destino;
}

export async function iniciarVistaRemota(cfg, log = console.log) {
  if (await puertoAbierto(cfg.puertoWeb)) {
    throw new Error(`El puerto ${cfg.puertoWeb} ya está en uso: ¿hay otro inicio de sesión abierto?`);
  }
  const web = prepararWebNovnc(cfg.dirNovnc, path.join(cfg.dirBase, 'novnc'));
  const procesos = [];
  const lanzar = (cmd, args) => {
    const p = spawn(cmd, args, { stdio: 'ignore' });
    p.on('error', (e) => log(`⚠️ ${cmd}: ${e.message}`));
    procesos.push(p);
    return p;
  };
  lanzar('x11vnc', ['-display', cfg.pantalla, '-localhost', '-rfbport', String(cfg.puertoVnc),
    '-forever', '-shared', '-nopw', '-quiet', '-noxdamage']);
  if (!(await esperarPuerto(cfg.puertoVnc))) throw new Error('x11vnc no partió. ¿Corriste instalar.sh?');
  lanzar('websockify', ['--web', web, `127.0.0.1:${cfg.puertoWeb}`, `127.0.0.1:${cfg.puertoVnc}`]);
  if (!(await esperarPuerto(cfg.puertoWeb))) throw new Error('websockify no partió. ¿Corriste instalar.sh?');
  return {
    detener() {
      for (const p of procesos.reverse()) {
        try { p.kill('SIGTERM'); } catch { /* ya terminó */ }
      }
    },
  };
}
