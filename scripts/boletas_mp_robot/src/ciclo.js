// Un ciclo del robot: pregunta a Odoo qué hacer, entra al portal y trabaja cada boleta
// aprobada. Reglas de seguridad:
// * En ensayo nunca presiona Emitir.
// * Antes de emitir busca en Reportes si ya hay una boleta del mismo RUT y monto en el período.
// * Desde el clic en Emitir, cualquier problema queda como "Revisar en el portal" (nunca se
//   reintenta solo) y el resultado se guarda en disco hasta que Odoo lo recibe.
import fs from 'node:fs';
import path from 'node:path';

import {
  filaDuplicada, hoyChile, mismoRut, montoTexto, rangoDuplicados, resumen,
} from './formato.js';
import * as portalReal from './portal.js';
import { captura, reconocer as reconocerReal } from './reconocer.js';
import { entrarAlPortal } from './sesion.js';

const esperar = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------------------------------------------------------------------------
// Resultados: se reintentan y, si Odoo no responde, quedan en disco para el próximo ciclo.
// ---------------------------------------------------------------------------
function guardarPendiente(cfg, id, resultado) {
  fs.mkdirSync(cfg.bandejaDir, { recursive: true, mode: 0o700 });
  fs.writeFileSync(path.join(cfg.bandejaDir, `${id}.json`), JSON.stringify({ id, resultado }), { mode: 0o600 });
}

export async function enviarResultado(odoo, cfg, id, resultado, { log = console.log, esperas = [5000, 15000, 30000, 60000] } = {}) {
  for (let intento = 0; ; intento++) {
    try {
      await odoo.robotResultado(id, resultado);
      return true;
    } catch (e) {
      if (!e.transitorio || intento >= esperas.length) {
        if (e.transitorio) {
          guardarPendiente(cfg, id, resultado);
          log(`⚠️ Odoo no recibió el resultado de la emisión ${id}; quedó guardado para el próximo ciclo.`);
        } else {
          log(`❌ Odoo rechazó el resultado de la emisión ${id}: ${e.message}`);
        }
        return false;
      }
      await esperar(esperas[intento]);
    }
  }
}

export async function reenviarPendientes(odoo, cfg, log = console.log) {
  if (!fs.existsSync(cfg.bandejaDir)) return 0;
  let enviados = 0;
  for (const nombre of fs.readdirSync(cfg.bandejaDir).filter((n) => n.endsWith('.json'))) {
    const archivo = path.join(cfg.bandejaDir, nombre);
    const { id, resultado } = JSON.parse(fs.readFileSync(archivo, 'utf8'));
    try {
      await odoo.robotResultado(id, resultado);
      fs.unlinkSync(archivo);
      enviados++;
      log(`📨 Resultado pendiente de la emisión ${id} enviado a Odoo.`);
    } catch (e) {
      if (e.transitorio) throw e; // Odoo sigue sin responder: se intenta en el próximo ciclo
      fs.renameSync(archivo, `${archivo}.rechazado`);
      log(`❌ Odoo rechazó el resultado guardado de la emisión ${id}: ${e.message}`);
    }
  }
  return enviados;
}

// ---------------------------------------------------------------------------
// Una boleta
// ---------------------------------------------------------------------------
async function buscarDuplicado(portal, page, cfg, datos) {
  const rango = rangoDuplicados(datos, hoyChile());
  const filtro = datos.receptor
    ? { rut: datos.receptor.rut, desde: rango.desde, hasta: rango.hasta }
    : { monto: datos.total, desde: rango.desde, hasta: rango.hasta };
  const filas = await portal.buscarEnReportes(page, cfg, filtro);
  return filaDuplicada(filas, datos, rango);
}

// Después de emitir, el folio se confirma en Reportes (mismo RUT y monto).
async function confirmarFolio(portal, page, cfg, datos, folio) {
  const hoy = hoyChile();
  const filas = await portal.buscarEnReportes(page, cfg, { folio, desde: rangoDuplicados(datos, hoy).desde, hasta: rangoDuplicados(datos, hoy).hasta });
  const fila = filas.find((f) => String(Number(String(f.folio).replace(/\D/g, ''))) === String(Number(folio)));
  if (!fila) return { ok: false, motivo: `el folio ${folio} no aparece en Reportes` };
  if (datos.receptor && !mismoRut(fila.rut, datos.receptor.rut)) return { ok: false, motivo: `el folio ${folio} es de otro RUT (${fila.rut})` };
  if (fila.total != null && Math.round(fila.total) !== Math.round(datos.total)) {
    return { ok: false, motivo: `el folio ${folio} tiene otro monto ($${montoTexto(fila.total)})` };
  }
  return { ok: true };
}

export async function procesarTarea({ odoo, page, tarea, plan, cfg, log, portal = portalReal }) {
  const { id, datos } = tarea;
  const modo = plan.modo;
  if (!(await odoo.robotTomar(id, modo))) {
    log(`↷ ${tarea.origen}: ya no está para ${modo} (la cambiaron en Odoo).`);
    return 'omitida';
  }
  const marca = { presionado: false };
  const capturas = [];
  const foto = async (nombre) => {
    try { capturas.push(await captura(page, nombre)); } catch { /* sin captura */ }
  };
  try {
    const duplicada = await buscarDuplicado(portal, page, cfg, datos);
    if (duplicada) {
      const mensaje = `En el portal ya hay una boleta del mismo cliente y monto en el período: folio ${duplicada.folio} `
        + `del ${duplicada.fecha}. No se emitió: revisa si corresponde a este período.`;
      await enviarResultado(odoo, cfg, id, { estado: 'revisar', mensaje }, { log });
      log(`⚠️ ${tarea.origen}: posible duplicado (folio ${duplicada.folio}).`);
      return 'revisar';
    }
    await portal.llenar(page, datos, plan.emisor, cfg);
    const vista = await portal.previsualizar(page, datos, cfg);
    await foto('vista_previa.jpg');
    const verificada = vista.verificada ? 'vista previa verificada' : 'vista previa sin texto para verificar (se revisaron el formulario y el total)';

    if (modo === 'ensayo') {
      await portal.cerrarVista(page).catch(() => {});
      await enviarResultado(odoo, cfg, id, {
        estado: 'ensayada', capturas, mensaje: `Ensayo OK (${verificada}): ${resumen(datos)}. No se emitió.`,
      }, { log });
      log(`🧪 ${tarea.origen}: ensayo OK.`);
      return 'ensayada';
    }

    const emision = await portal.emitir(page, cfg, marca);
    await foto('emitida.jpg');
    await portal.cerrarAvisos(page).catch(() => {});
    if (!emision.folio) {
      await enviarResultado(odoo, cfg, id, {
        estado: 'revisar', capturas,
        mensaje: 'Se presionó Emitir pero no pude leer el folio: búscalo en Reportes del portal e ingrésalo en el borrador.',
      }, { log });
      return 'revisar';
    }
    let confirmacion;
    try {
      confirmacion = await confirmarFolio(portal, page, cfg, datos, emision.folio);
    } catch (e) {
      confirmacion = { ok: null, motivo: `no pude abrir Reportes para confirmarlo (${e.message})` };
    }
    if (confirmacion.ok === false) {
      await enviarResultado(odoo, cfg, id, {
        estado: 'revisar', capturas,
        mensaje: `Se emitió, pero ${confirmacion.motivo}. Revisa en Reportes antes de registrar el folio.`,
      }, { log });
      return 'revisar';
    }
    const nota = confirmacion.ok ? 'confirmado en Reportes' : `sin confirmar: ${confirmacion.motivo}`;
    await enviarResultado(odoo, cfg, id, {
      estado: 'emitida', folio: emision.folio, fecha: hoyChile(), capturas,
      mensaje: `Emitida con folio ${emision.folio} (${nota}).`,
    }, { log });
    log(`✅ ${tarea.origen}: emitida con folio ${emision.folio} (${nota}).`);
    return 'emitida';
  } catch (e) {
    await foto('problema.jpg');
    const estado = marca.presionado ? 'revisar' : 'error';
    const mensaje = marca.presionado
      ? `Problema después de presionar Emitir: ${e.message} Revisa en Reportes si se emitió.`
      : `No se emitió: ${e.message}`;
    await enviarResultado(odoo, cfg, id, { estado, mensaje, capturas }, { log });
    log(`${estado === 'revisar' ? '⚠️' : '❌'} ${tarea.origen}: ${mensaje}`);
    return estado;
  }
}

// ---------------------------------------------------------------------------
// Ciclo
// ---------------------------------------------------------------------------
export async function ejecutarCiclo({
  odoo, cfg, log = console.log, abrir, portal = portalReal, entrar = entrarAlPortal, reconocer = reconocerReal,
}) {
  await reenviarPendientes(odoo, cfg, log);
  const plan = await odoo.robotCiclo();
  const tareas = plan.tareas || [];
  if (!plan.reconocer && !tareas.length && !plan.chequear_sesion) {
    return { estado: plan.modo === 'pausado' ? 'pausado' : 'sin_trabajo' };
  }
  let ctx;
  try {
    ctx = await abrir(cfg);
  } catch (e) {
    if (e.ocupado) {
      log(`⏸️ ${e.message} Se intenta en el próximo ciclo.`);
      return { estado: 'ocupado' };
    }
    throw e;
  }
  const resultados = [];
  try {
    let page;
    try {
      page = await entrar(ctx, cfg);
    } catch (e) {
      if (e.requiereLogin) {
        await odoo.robotEstado('login', e.message);
        log(`🔐 ${e.message} Inicia sesión con: npm run login`);
        return { estado: 'login' };
      }
      await odoo.robotEstado('error', `No pude entrar al portal: ${e.message}`);
      throw e;
    }
    await odoo.robotEstado('ok', 'Sesión activa en el portal de boletas.');
    if (plan.reconocer) {
      const { archivos, notas } = await reconocer(page, cfg);
      await odoo.robotReconocimiento(archivos, notas.join(' · '));
      log('🔎 Reconocimiento del portal enviado a Odoo.');
    }
    for (const tarea of tareas) {
      resultados.push(await procesarTarea({ odoo, page, tarea, plan, cfg, log, portal }));
    }
  } finally {
    await ctx.close().catch(() => {});
  }
  return { estado: 'ok', resultados };
}
