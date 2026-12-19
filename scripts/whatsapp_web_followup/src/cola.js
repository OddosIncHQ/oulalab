// Orden y reintentos de los mensajes entrantes.
//
// crearCola: los mensajes se procesan de a uno y en el orden en que llegan. En paralelo,
// dos mensajes seguidos de la misma persona alcanzaban a buscar "ticket o lead abierto"
// antes de que el primero lo creara, y se creaban dos.
//
// conReintentos: si Odoo no responde (por ejemplo, los minutos de 503 mientras Odoo.sh
// reconstruye después de un merge a main), el mensaje se reintenta con esperas crecientes
// en vez de perderse; mientras tanto la cola retiene los siguientes, así no se desordenan.
// Repetir el mensaje completo no duplica: vuelve a buscar el ticket o lead abierto, y si el
// intento anterior alcanzó a crearlo, el mensaje se agrega ahí.

export function crearCola() {
  let ultima = Promise.resolve();
  return (tarea) => {
    const resultado = ultima.then(() => tarea());
    ultima = resultado.catch(() => {});
    return resultado;
  };
}

// Esperas entre reintentos: unos 6 minutos en total.
export const ESPERAS_MS = [10, 20, 30, 60, 60, 60, 60, 60].map((s) => s * 1000);

const dormir = (ms) => new Promise((r) => setTimeout(r, ms));

// Reintenta solo los errores marcados como transitorios (Odoo caído, en mantención o sin
// red); cualquier otro error sale de inmediato.
export async function conReintentos(tarea, { que = 'Tarea', esperasMs = ESPERAS_MS, esperar = dormir, log = console.log } = {}) {
  for (let intento = 0; ; intento++) {
    try {
      return await tarea();
    } catch (e) {
      if (!e || !e.transitorio || intento >= esperasMs.length) throw e;
      const ms = esperasMs[intento];
      log(`⏳ ${que}: Odoo no responde (${e.message}); reintento ${intento + 1}/${esperasMs.length} en ${Math.round(ms / 1000)} s.`);
      await esperar(ms);
    }
  }
}
