// Entrar al portal de boletas con la sesión guardada: Mercado Pago › Boletas y facturas ›
// Emisión (abre gestion-boletas-mercadopago.qpos.cl). Si Mercado Pago pide iniciar sesión o
// verificar la cuenta, el robot se detiene: eso lo hace una persona (npm run login).
import { normalizar } from './formato.js';
import { esperar } from './portal.js';

export class RequiereLogin extends Error {
  constructor(mensaje) {
    super(mensaje);
    this.requiereLogin = true;
  }
}

// Se comparan sin tildes (normalizar) para no depender de cómo venga codificada la página.
const TEXTOS_LOGIN = [
  /ingresa tu run, e-mail o tel.{1,3}fono/,
  /elige un m.{1,3}todo de verificaci/,
  /ingresa tu contrase/,
  /ingresa el c.{1,3}digo/,
  /te enviamos un c.{1,3}digo/,
  /no soy un robot/,
];

// Solo el inicio de sesión de Mercado Libre/Mercado Pago cuenta (el portal de boletas puede
// tener su propia ruta /login mientras dice "Ingresando…").
export function esPaginaDeLogin(url, texto = '') {
  if (/^https:\/\/(www\.)?mercado(libre|pago)\.[a-z.]+\/jms\/[^/]+\/lgz\//i.test(url)) return true;
  const plano = normalizar(texto);
  return TEXTOS_LOGIN.some((re) => re.test(plano));
}

async function pideLogin(page) {
  const texto = await page.locator('body').innerText({ timeout: 5000 }).catch(() => '');
  return esPaginaDeLogin(page.url(), texto);
}

export async function enPortal(page, cfg) {
  if (!page.url().startsWith(cfg.portalUrl)) return false;
  const salir = page.getByText('Salir', { exact: true }).first();
  return salir.isVisible().catch(() => false);
}

async function esperarPortal(page, cfg) {
  const fin = Date.now() + Math.max(cfg.timeoutMs, 60000);
  while (Date.now() < fin) {
    if (await enPortal(page, cfg)) return;
    if (await pideLogin(page)) throw new RequiereLogin('Mercado Pago pide iniciar sesión o verificar la cuenta.');
    await esperar(1000);
  }
  throw new Error('El portal de boletas no terminó de cargar ("Ingresando…").');
}

// Devuelve la pestaña del portal con la sesión iniciada.
export async function entrarAlPortal(ctx, cfg) {
  for (const p of ctx.pages()) {
    if (await enPortal(p, cfg)) return p;
  }
  const hub = ctx.pages()[0] || await ctx.newPage();
  await hub.goto(cfg.hubUrl, { waitUntil: 'domcontentloaded' });
  await hub.waitForLoadState('networkidle', { timeout: 15000 }).catch(() => {});
  if (await pideLogin(hub)) throw new RequiereLogin('Mercado Pago pide iniciar sesión.');
  const emision = hub.getByText('Emisión', { exact: true }).first();
  try {
    await emision.waitFor({ timeout: cfg.timeoutMs });
  } catch {
    if (await pideLogin(hub)) throw new RequiereLogin('Mercado Pago pide iniciar sesión.');
    throw new Error('No encontré "Emisión" en Boletas y facturas de Mercado Pago.');
  }
  const [nueva] = await Promise.all([
    ctx.waitForEvent('page', { timeout: 20000 }).catch(() => null),
    emision.click(),
  ]);
  const portal = nueva || hub;
  await portal.waitForLoadState('domcontentloaded').catch(() => {});
  await esperarPortal(portal, cfg);
  if (nueva) await hub.close().catch(() => {});
  return portal;
}
