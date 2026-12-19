// Mensajes de WhatsApp que no piden nada: no abren un ticket. Sin dependencias ni red,
// para poder probarlo.
//
//   saludo   -> solo un saludo ("Hola", "Buenas tardes", "Hola, ¿cómo estás?"). Para una
//               clienta registrada cuenta como cortesía; un número nuevo sí abre lead,
//               porque así suele empezar una consulta (ver bridge.js).
//   cortesia -> gracias, "ok", despedidas, risas o solo emojis ("Muchas gracias 😊",
//               "dale", "jajaja", "👍"). Si la persona ya tiene un ticket abierto, el texto
//               se agrega igual (p. ej. el "gracias" final); si no, no se crea uno nuevo.
//   sticker  -> nunca se agrega ni abre ticket.
//
// Solo se evalúan mensajes de texto: fotos, audios, documentos o ubicaciones pueden ser
// una solicitud y siempre pasan.

// Minúsculas, sin tildes, sin signos ni emojis y sin letras repetidas ("Holaaa" -> "hola").
export function normalizarTexto(s) {
  return String(s || '')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, ' ')
    .replace(/([a-z])\1+/g, '$1')
    .trim();
}

const lista = (s) => new Set(normalizarTexto(s).split(' '));

// Palabras que por sí solas no piden nada. Las de relleno ("que", "como", "mi") solo
// cuentan si TODO el mensaje está hecho de estas palabras: "como estas" es cortesía,
// "como cambio la talla" no.
const CORTESIA = lista(`
  hola holi holis hello hi buenas buenos buen buena dia dias tarde tardes noche noches
  saludos saludo estimado estimada estimados estimadas chao chau adios hasta luego pronto
  nos vemos hablamos besos beso abrazo abrazos carinos cuidate cuidese bendiciones
  feliz felices fin finde semana navidad ano nuevo fiestas
  gracias grax muchas muchisimas mil agradezco agradecida agradecido agradecidos agradecemos
  thanks thank you amable amables
  ok oka okey okay oki okis vale dale listo lista listos perfecto perfecta genial super bacan
  excelente buenisimo buenisima bueno bien si sip yes ya yap claro entendido entendida
  recibido recibida anotado acuerdo conforme no
  que tal como estas esta estan estes este todo todos y e o a al de del el la lo los las le les
  te ti tu usted ustedes mi me su sus un una por para con muy tan tambien igualmente equipo
`);

const AGRADECE = lista('gracias grax agradezco agradecida agradecido agradecidos agradecemos thanks');

// Un mensaje de cortesía es un SALUDO si tiene una de estas palabras y ninguna de CIERRE.
const SALUDA = lista('hola holi holis hello hi buenas buenos buen estimado estimada estimados estimadas');

// Agradecer, asentir, despedirse o desear algo: "Hola, gracias", "Buenas noches, que estés
// bien" o "Buen finde" no abren una consulta.
const CIERRE = lista(`
  gracias grax muchas muchisimas mil agradezco agradecida agradecido agradecidos agradecemos
  thanks thank you amable amables chao chau adios hasta luego pronto nos vemos hablamos
  besos beso abrazo abrazos carinos cuidate cuidese bendiciones feliz felices fin finde
  semana navidad ano nuevo fiestas ok oka okey okay oki okis vale dale listo lista listos
  perfecto perfecta genial super bacan excelente buenisimo buenisima bueno bien si sip yes
  ya yap claro entendido entendida recibido recibida anotado acuerdo conforme no igualmente
`);

// Si aparecen, el "gracias" viene con un problema: "gracias, pero no me llegó".
const SENALES_DE_PROBLEMA = lista('no pero problema reclamo error falta nunca todavia aun');

const RISA = /^(?:[jh][aeiou]|js)+[jh]?$|^(?:xd|lol)$/;

// 'sticker' | 'saludo' | 'cortesia' | null (null = puede ser una solicitud).
export function clasificarMensaje(texto, tipo = 'chat') {
  if (tipo === 'sticker') return 'sticker';
  if (tipo !== 'chat') return null;
  const palabras = normalizarTexto(texto).split(' ').filter(Boolean);
  // Solo emojis o signos.
  if (!palabras.length) return String(texto || '').trim() ? 'cortesia' : null;
  if (palabras.length <= 12 && palabras.every((p) => CORTESIA.has(p) || RISA.test(p))) {
    const saluda = palabras.some((p) => SALUDA.has(p)) && !palabras.some((p) => CIERRE.has(p));
    return saluda ? 'saludo' : 'cortesia';
  }
  // Un agradecimiento corto, sin pregunta ni señales de problema: "gracias por la ayuda".
  if (
    palabras.length <= 6 &&
    palabras.some((p) => AGRADECE.has(p)) &&
    !palabras.some((p) => SENALES_DE_PROBLEMA.has(p)) &&
    !String(texto).includes('?')
  ) return 'cortesia';
  return null;
}
