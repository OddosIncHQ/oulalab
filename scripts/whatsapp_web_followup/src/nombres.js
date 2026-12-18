// Cruce entre los contactos guardados en el WhatsApp de la empresa y Contactos de Odoo.
// Sin dependencias ni red, para poder probarlo.
//
// Solo se usa el nombre con que el contacto está GUARDADO en la agenda del teléfono de
// la empresa (lo escribió el equipo). Nunca el nombre de perfil de WhatsApp: ese lo elige
// cada persona y cualquiera podría ponerse el nombre de una clienta.

import { soloDigitos } from './ids.js';

// Palabras que el equipo suele agregar al guardar un contacto y que no son del nombre.
const IGNORAR = new Set(['oulalab', 'ulalab', 'cliente', 'clienta', 'sra', 'sr', 'srta', 'dra', 'dr', 'don', 'dona']);

// Minúsculas, sin tildes (ñ -> n) y sin signos ni emojis.
export function normalizarNombre(s) {
  return String(s || '')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, ' ')
    .trim();
}

// Palabras que cuentan para comparar: sin números, iniciales ni palabras de relleno.
export function palabras(s) {
  return normalizarNombre(s)
    .split(' ')
    .filter((p) => p.length > 1 && !/^\d+$/.test(p) && !IGNORAR.has(p));
}

export function tieneTelefono(p) {
  return !!(soloDigitos(p && p.phone_sanitized) || soloDigitos(p && p.phone));
}

// Índices para buscar rápido. partners: [{ id, name, email, phone, phone_sanitized }].
export function prepararDirectorio(partners) {
  const items = [];
  const porTelefono = new Map();
  const porUltimos8 = new Map();
  for (const p of partners || []) {
    const pp = palabras(p.name);
    if (pp.length >= 2) items.push({ p, clave: [...pp].sort().join(' '), set: new Set(pp) });
    for (const t of [p.phone_sanitized, p.phone]) {
      const d = soloDigitos(t);
      if (!d || d.length < 8) continue;
      if (!porTelefono.has(d)) porTelefono.set(d, p);
      if (!porUltimos8.has(d.slice(-8))) porUltimos8.set(d.slice(-8), p);
    }
  }
  return { items, porTelefono, porUltimos8 };
}

// Cliente que ya tiene ese número (mismo criterio que la búsqueda por teléfono del puente).
export function telefonoRegistrado(numero, dir) {
  const d = soloDigitos(numero);
  if (!d || d.length < 8) return null;
  return dir.porTelefono.get(d) || dir.porUltimos8.get(d.slice(-8)) || null;
}

// Cliente de Odoo para un nombre guardado en WhatsApp:
//   exacto   -> las mismas palabras, sin importar tildes, mayúsculas ni orden.
//   probable -> todas las palabras del contacto están en el nombre de Odoo
//               ("Camila Torres" en "Camila Andrea Torres Pérez").
// Exige al menos 2 palabras y un solo candidato; con más de uno es "ambiguo".
export function buscarPorNombre(nombre, dir) {
  const pc = palabras(nombre);
  if (pc.length < 2) return { tipo: 'ninguno' };
  const clave = [...pc].sort().join(' ');
  const exactos = [];
  const probables = [];
  for (const it of dir.items) {
    if (it.clave === clave) exactos.push(it.p);
    else if (pc.every((w) => it.set.has(w))) probables.push(it.p);
  }
  if (exactos.length === 1) return { tipo: 'exacto', partner: exactos[0] };
  if (exactos.length > 1) return { tipo: 'ambiguo', criterio: 'exacto', candidatos: exactos };
  if (probables.length === 1) return { tipo: 'probable', partner: probables[0] };
  if (probables.length > 1) return { tipo: 'ambiguo', criterio: 'probable', candidatos: probables };
  return { tipo: 'ninguno' };
}

// Qué hacer con cada contacto guardado en WhatsApp. contactos: [{ numero, nombre }].
// Acciones:
//   completar      -> el cliente no tiene teléfono en Odoo: se le puede agregar este.
//   distinto       -> el cliente ya tiene OTRO teléfono: no se toca.
//   ya_registrado  -> el número ya está en Odoo (en ese u otro contacto).
//   ambiguo        -> el nombre calza con más de un cliente.
//   conflicto      -> dos números distintos calzan con el mismo cliente.
//   sin_cliente    -> no calza con nadie.
//   sin_telefono   -> WhatsApp no muestra el número de ese contacto.
export function planTelefonos(contactos, dir) {
  const filas = [];
  const vistos = new Set();
  for (const c of contactos || []) {
    const nombreWhatsapp = String((c && c.nombre) || '').trim();
    const numero = soloDigitos(c && c.numero);
    const base = { nombreWhatsapp, telefono: numero || '' };
    if (!numero) {
      filas.push({ ...base, accion: 'sin_telefono' });
      continue;
    }
    if (vistos.has(numero)) continue;
    vistos.add(numero);

    const ya = telefonoRegistrado(numero, dir);
    if (ya) {
      filas.push({ ...base, accion: 'ya_registrado', partnerId: ya.id, nombreOdoo: ya.name, telefonoOdoo: ya.phone || '' });
      continue;
    }
    const m = buscarPorNombre(nombreWhatsapp, dir);
    if (m.tipo === 'ninguno') {
      filas.push({ ...base, accion: 'sin_cliente' });
    } else if (m.tipo === 'ambiguo') {
      filas.push({ ...base, accion: 'ambiguo', criterio: m.criterio, candidatos: m.candidatos });
    } else {
      const p = m.partner;
      filas.push({
        ...base,
        accion: tieneTelefono(p) ? 'distinto' : 'completar',
        criterio: m.tipo,
        partnerId: p.id,
        nombreOdoo: p.name,
        telefonoOdoo: p.phone || '',
      });
    }
  }
  const porCliente = new Map();
  for (const f of filas) {
    if (f.accion === 'completar') porCliente.set(f.partnerId, (porCliente.get(f.partnerId) || 0) + 1);
  }
  for (const f of filas) {
    if (f.accion === 'completar' && porCliente.get(f.partnerId) > 1) f.accion = 'conflicto';
  }
  return filas;
}

// Reporte para revisar en Excel (separador ';' y BOM para que abra bien en español).
export function filasACsv(filas) {
  const celda = (v) => {
    let s = v == null ? '' : String(v);
    if (/^[=+\-@]/.test(s)) s = `'${s}`; // que Excel no lo tome como fórmula
    return `"${s.replace(/"/g, '""')}"`;
  };
  const cab = ['accion', 'criterio', 'nombre_whatsapp', 'telefono_whatsapp', 'id_odoo', 'nombre_odoo', 'telefono_odoo', 'candidatos', 'aplicado'];
  const lineas = [cab.join(';')];
  for (const f of filas) {
    const candidatos = (f.candidatos || []).map((p) => `${p.name} (#${p.id})`).join(' | ');
    lineas.push([
      f.accion, f.criterio, f.nombreWhatsapp, f.telefono, f.partnerId, f.nombreOdoo, f.telefonoOdoo, candidatos,
      f.aplicado ? 'si' : '',
    ].map(celda).join(';'));
  }
  return '\ufeff' + lineas.join('\r\n') + '\r\n';
}
