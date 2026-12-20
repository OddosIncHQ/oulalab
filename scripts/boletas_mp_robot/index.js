// Robot de boletas del portal de Mercado Pago para OulaLab.
//
//   npm start            servicio (pm2): cada INTERVALO_MIN minutos hace un ciclo
//   npm run ciclo        un solo ciclo y termina
//   npm run login        iniciar sesión en Mercado Pago (lo hace una persona, por noVNC)
//   npm run reconocer    pide a Odoo un reconocimiento del portal y hace un ciclo
//
// Qué emitir y cómo (pausado / ensayo / emitir) se decide en Odoo: Contabilidad › Clientes ›
// Robot de boletas MP. Ver README.md.
import 'dotenv/config';

import { ejecutarCiclo } from './src/ciclo.js';
import { faltantes, leerConfig } from './src/config.js';
import { iniciarSesion } from './src/login.js';
import { abrirNavegador } from './src/navegador.js';
import { Odoo } from './src/odoo.js';

const esperar = (ms) => new Promise((r) => setTimeout(r, ms));
const hora = () => new Date().toLocaleString('es-CL', { timeZone: 'America/Santiago' });
const log = (m) => console.log(m ? `[${hora()}] ${m}` : '');

async function main() {
  const args = new Set(process.argv.slice(2));
  const cfg = leerConfig();
  const sinConfig = faltantes(cfg);
  if (sinConfig.length) {
    console.error(`Falta configurar en .env: ${sinConfig.join(', ')} (ver .env.example).`);
    process.exit(2);
  }
  const odoo = new Odoo(cfg.odoo);

  if (args.has('--probar')) {
    // Solo lee: confirma la conexión y que el módulo de Odoo tiene el robot.
    await odoo.authenticate();
    const [robot] = await odoo.execute('oulalab.boleta.robot', 'search_read', [[], ['name', 'modo', 'estado']], { limit: 1 });
    if (!robot) throw new Error('Odoo no tiene el robot: actualiza el módulo oulalab_buk_sii_import (1.6.0).');
    log(`✅ Conectado a Odoo como ${cfg.odoo.login}: "${robot.name}" en modo ${robot.modo} (estado ${robot.estado}).`);
    return;
  }
  if (args.has('--login')) {
    await iniciarSesion({ cfg, odoo, log });
    return;
  }
  if (args.has('--reconocer')) {
    await odoo.execute('oulalab.boleta.robot', 'write', [[await robotId(odoo)], { pedir_reconocimiento: true }]);
  }
  const ciclo = () => ejecutarCiclo({ odoo, cfg, log, abrir: abrirNavegador });
  if (args.has('--una-vez') || args.has('--reconocer')) {
    const r = await ciclo();
    log(`Ciclo terminado: ${r.estado}${r.resultados ? ` (${r.resultados.join(', ')})` : ''}.`);
    return;
  }

  log(`🤖 Robot de boletas: un ciclo cada ${cfg.intervaloMin} min. El modo se cambia en Odoo.`);
  let detener = false;
  for (const senal of ['SIGINT', 'SIGTERM']) {
    process.on(senal, () => {
      log('Deteniendo al terminar el ciclo en curso…');
      detener = true;
    });
  }
  let ultimo = '';
  while (!detener) {
    try {
      const r = await ciclo();
      const texto = r.estado + (r.resultados ? ` (${r.resultados.join(', ')})` : '');
      if (texto !== ultimo || r.resultados) log(`Ciclo: ${texto}.`);
      ultimo = texto;
    } catch (e) {
      log(`⚠️ Ciclo con error${e.transitorio ? ' (Odoo no responde)' : ''}: ${e.message}`);
      ultimo = '';
    }
    for (let i = 0; i < cfg.intervaloMin * 60 && !detener; i++) await esperar(1000);
  }
}

async function robotId(odoo) {
  const r = await odoo.execute('oulalab.boleta.robot', 'search', [[]], { limit: 1 });
  if (!r.length) throw new Error('No existe el robot en Odoo: ¿está actualizado el módulo oulalab_buk_sii_import?');
  return r[0];
}

main().catch((e) => {
  console.error(`❌ ${e.message}`);
  process.exit(1);
});
