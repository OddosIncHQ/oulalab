// Inicio de sesión hecho por una persona: abre el navegador del robot en la pantalla virtual
// y la muestra por noVNC (solo en localhost de la VM; se ve por el túnel de Cloud Shell).
// La persona escribe su usuario, su clave y cualquier código que pida Mercado Pago; el robot
// no ve ni guarda la clave. Cuando el portal de boletas queda abierto, guarda la sesión y
// cierra todo.
import { abrirNavegador } from './navegador.js';
import { asegurarPantalla, esperar, iniciarVistaRemota } from './pantalla.js';
import { enPortal } from './sesion.js';

export async function iniciarSesion({ cfg, odoo, log = console.log }) {
  await asegurarPantalla(cfg);
  const vista = await iniciarVistaRemota(cfg, log);
  let ctx;
  try {
    ctx = await abrirNavegador(cfg);
    const page = ctx.pages()[0] || await ctx.newPage();
    await page.goto(cfg.hubUrl, { waitUntil: 'domcontentloaded' }).catch(() => {});
    log('');
    log('🖥️  Navegador del robot abierto. Para verlo desde el iPad:');
    log('   1. En Cloud Shell (el que abrió este túnel): Vista previa web › Vista previa en el puerto 8080.');
    log('   2. Inicia sesión en Mercado Pago con tu usuario (la clave la escribes tú; el robot no la guarda).');
    log('   3. Entra a Boletas y facturas › Emisión hasta ver el portal de boletas ("Hola, Oulalab").');
    log(`   Tienes ${cfg.loginMinutos} minutos. Ctrl+C para cancelar.`);
    log('');
    const fin = Date.now() + cfg.loginMinutos * 60000;
    let clicEmision = false;
    while (Date.now() < fin) {
      for (const p of ctx.pages()) {
        if (await enPortal(p, cfg)) {
          log('✅ Portal de boletas abierto: sesión guardada en el perfil del robot.');
          await esperar(3000);
          if (odoo) await odoo.robotEstado('ok', 'Sesión iniciada por una persona.').catch(() => {});
          return true;
        }
      }
      // Con la sesión ya iniciada en Boletas y facturas, abre el portal (una sola vez).
      if (!clicEmision && page.url().startsWith('https://www.mercadopago.cl/invoice')) {
        const emision = page.getByText('Emisión', { exact: true }).first();
        if (await emision.isVisible().catch(() => false)) {
          clicEmision = true;
          await emision.click().catch(() => {});
        }
      }
      await esperar(2000);
    }
    throw new Error(`Pasaron ${cfg.loginMinutos} minutos sin llegar al portal de boletas.`);
  } finally {
    if (ctx) await ctx.close().catch(() => {});
    vista.detener();
  }
}
