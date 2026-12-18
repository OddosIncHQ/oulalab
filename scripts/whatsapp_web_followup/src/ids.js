// Identificadores de WhatsApp -> teléfono. Sin dependencias, para poder probarlo.
//
// WhatsApp identifica a una persona de dos formas:
//   - '<número>@c.us': el teléfono con código país.
//   - '<id>@lid': un identificador de privacidad que NO es el teléfono. Desde 2025
//     muchos mensajes llegan así; el número real se consulta aparte (resolverLid).
// Grupos (@g.us), estados (status@broadcast) y canales (@newsletter) no son chats
// personales y se ignoran.

export function esChatPersonal(from) {
  return typeof from === 'string' && (from.endsWith('@c.us') || from.endsWith('@lid'));
}

export function soloDigitos(s) {
  const d = String(s || '').replace(/\D/g, '');
  return d || null;
}

// Teléfono del remitente (solo dígitos, con código país) o null si no se puede saber.
// resolverLid(lid) -> Promise con el id '<número>@c.us' asociado a ese lid (o null).
export async function telefonoDeRemitente(from, resolverLid) {
  if (!esChatPersonal(from)) return null;
  if (from.endsWith('@c.us')) return soloDigitos(from.slice(0, -'@c.us'.length));
  if (!resolverLid) return null;
  try {
    const pn = await resolverLid(from);
    return pn ? soloDigitos(String(pn).split('@')[0]) : null;
  } catch {
    return null;
  }
}
