// Funciones puras del robot (sin navegador ni Odoo): números y fechas como los muestra el
// portal, RUT, folio emitido y duplicados en Reportes.

// "149.000" -> 149000; "$ 119.200" -> 119200; "1,00" -> 1; "12,5" -> 12.5; "" -> null.
export function numeroDesdeTexto(texto) {
  const limpio = String(texto ?? '').replace(/[^\d,.-]/g, '');
  if (!/\d/.test(limpio)) return null;
  let s = limpio;
  if (s.includes(',')) {
    s = s.replace(/\./g, '').replace(',', '.');
  } else if (/^-?\d{1,3}(\.\d{3})+$/.test(s)) {
    s = s.replace(/\./g, '');
  }
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

// 149000 -> "149.000"
export function montoTexto(n) {
  return Math.round(Number(n) || 0).toLocaleString('es-CL').replace(/,/g, '.');
}

// 20 -> "20"; 12.5 -> "12,5"
export function textoPorcentaje(pct) {
  if (!pct) return '';
  return String(Number(pct.toFixed(2))).replace('.', ',');
}

// "11.111.111-1" / "11111111-1" / "111111111" -> "11111111-1"
export function rutSinPuntos(rut) {
  const s = String(rut || '').toUpperCase().replace(/[^0-9K]/g, '');
  if (s.length < 2) return '';
  return `${s.slice(0, -1)}-${s.slice(-1)}`;
}

export function mismoRut(a, b) {
  const x = rutSinPuntos(a);
  return Boolean(x) && x === rutSinPuntos(b);
}

// Sin tildes, minúsculas y un solo espacio.
export function normalizar(texto) {
  return String(texto ?? '')
    .normalize('NFD').replace(/[\u0300-\u036f]/g, '')
    .toLowerCase().replace(/\s+/g, ' ').trim();
}

// Fecha de hoy en Chile, "AAAA-MM-DD".
export function hoyChile(ahora = new Date()) {
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: 'America/Santiago', year: 'numeric', month: '2-digit', day: '2-digit',
  }).format(ahora);
}

export function sumarDias(iso, dias) {
  const [a, m, d] = String(iso).split('-').map(Number);
  const f = new Date(Date.UTC(a, m - 1, d + dias));
  return f.toISOString().slice(0, 10);
}

// "2026-12-20" -> "20/12/2026" (como los filtros de Reportes)
export function fechaPortal(iso) {
  const [a, m, d] = String(iso).split('-');
  return `${d}/${m}/${a}`;
}

// "20/12/2026", "20-12-2026" o "2026-12-20" (con o sin hora) -> "2026-12-20"
export function isoDesdeTexto(texto) {
  const s = String(texto || '').trim();
  let r = s.match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (r) return `${r[1]}-${r[2]}-${r[3]}`;
  r = s.match(/^(\d{1,2})[/-](\d{1,2})[/-](\d{4})/);
  if (r) return `${r[3]}-${r[2].padStart(2, '0')}-${r[1].padStart(2, '0')}`;
  return '';
}

// Folio de la boleta en el texto que muestra el portal después de Emitir: "Folio N° 17046",
// "folio: 17046" o el encabezado "BOLETA ELECTRÓNICA N° 17046" (la vista previa dice "N° 0":
// no cuenta). Un "N°" suelto no sirve: puede ser de una dirección ("Pasaje N° 5").
export function extraerFolio(texto) {
  const s = String(texto || '');
  const patrones = [
    /folio\s*(?:n[°ºo.]*\s*)?:?\s*(\d{3,9})\b/gi,
    /boleta\s+electr[óo]nica\s*(?:afecta\s*)?N\s*[°º.]?\s*(\d{1,9})\b/gi,
  ];
  for (const re of patrones) {
    for (const m of s.matchAll(re)) {
      const n = Number(m[1]);
      if (n > 0) return String(n);
    }
  }
  return '';
}

// ¿La vista previa muestra lo que se va a emitir? Si no hay texto legible (p. ej. la vista es
// una imagen), no se puede verificar y lo dice; el robot ya revisó el formulario y el total.
export function revisarVista(texto, datos) {
  const plano = normalizar(texto).replace(/\./g, '');
  if (!plano.includes('boleta')) return { verificada: false, faltan: [] };
  const faltan = [];
  if (datos.receptor && !plano.includes(normalizar(rutSinPuntos(datos.receptor.rut)))) faltan.push('RUT');
  if (!plano.includes(String(Math.round(datos.total)))) faltan.push('total');
  for (const linea of datos.lineas || []) {
    if (linea.codigo && !plano.includes(normalizar(linea.codigo))) faltan.push(`código ${linea.codigo}`);
  }
  if (datos.referencia && datos.referencia.folio
      && !plano.includes(normalizar(datos.referencia.folio).replace(/-/g, ''))) faltan.push('referencia');
  return { verificada: true, faltan };
}

// Rango de fechas donde buscar en Reportes una boleta ya emitida para lo mismo.
export function rangoDuplicados(datos, hoy = hoyChile(), margenDias = 5) {
  const base = datos.periodo_inicio || datos.fecha || hoy;
  return { desde: sumarDias(base < hoy ? base : hoy, -margenDias), hasta: sumarDias(hoy, 1) };
}

// Filas de Reportes que ya cubren esta boleta: boleta (39) del mismo RUT y total en el rango.
// Si el reporte no trae el total, cualquier boleta del RUT en el rango cuenta (mejor revisar
// que duplicar). Sin RUT (boleta sin receptor) se compara solo el total.
export function filaDuplicada(filas, datos, rango) {
  for (const f of filas || []) {
    if (f.tipo && !/39|boleta/i.test(f.tipo)) continue;
    if (/anulad|rechazad/i.test(f.estado || '')) continue;
    const fecha = isoDesdeTexto(f.fecha);
    if (rango && fecha && (fecha < rango.desde || fecha > rango.hasta)) continue;
    if (datos.receptor) {
      if (!mismoRut(f.rut, datos.receptor.rut)) continue;
    } else if (f.total == null || (rutSinPuntos(f.rut) && !mismoRut(f.rut, '66666666-6'))) {
      continue; // sin receptor: solo otras boletas sin receptor (consumidor final) del mismo monto
    }
    if (f.total != null && Math.round(f.total) !== Math.round(datos.total)) continue;
    return f;
  }
  return null;
}

// Resumen corto para el mensaje de la emisión.
export function resumen(datos) {
  const quien = datos.receptor ? `${datos.receptor.nombre} (${rutSinPuntos(datos.receptor.rut)})` : 'sin receptor';
  return `${datos.origen}: ${quien}, $${montoTexto(datos.total)}`;
}
