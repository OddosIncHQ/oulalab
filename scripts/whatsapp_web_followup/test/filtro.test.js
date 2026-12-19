// Pruebas del filtro de mensajes que no piden nada (sin red).
// Correr: npm test

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { clasificarMensaje, normalizarTexto } from '../src/filtro.js';

test('normaliza tildes, signos, emojis y letras repetidas', () => {
  assert.equal(normalizarTexto('¡¡Holaaa, BUENAS tardes!! 😊'), 'hola buenas tardes');
  assert.equal(normalizarTexto('Graciassss'), 'gracias');
});

test('saludo: solo saludar, sin agradecer, asentir ni despedirse', () => {
  for (const t of [
    'Hola', 'hola!!', 'Holaaa buenas tardes', 'Buenos días', 'Buen día', 'Buenas', 'Holi 😊',
    'Hola, ¿cómo estás?', 'Estimados, buenas tardes', 'Hola equipo', 'Hola, buenas, saludos',
  ]) {
    assert.equal(clasificarMensaje(t, 'chat'), 'saludo', t);
  }
});

test('cortesía: gracias, asentimientos, despedidas, risas y emojis', () => {
  for (const t of [
    'Muchas gracias!!! 😊', 'mil gracias', 'ok', 'Okkk', 'dale, gracias', 'Listo, perfecto', 'Sí',
    'no gracias', '👍', '🙏🙏', 'jajaja', 'JSJSJS', 'gracias por la ayuda', 'Gracias, el pedido llegó perfecto',
    'Buenas noches, que estés bien', 'Feliz Navidad!', 'Saludos al equipo', 'Hola, gracias', 'Buen finde',
    'Buena', 'Chao', 'Hola, feliz año nuevo',
  ]) {
    assert.equal(clasificarMensaje(t, 'chat'), 'cortesia', t);
  }
});

test('solicitudes: pasan aunque empiecen con un saludo o un gracias', () => {
  for (const t of [
    'Hola, ¿cuándo llega mi pedido?', 'Hola, tengo un problema con mi caja', 'hola? me pueden ayudar',
    'gracias pero no me llegó', 'Gracias, ¿cuándo llega mi caja?', 'necesito cambiar la talla',
    '¿Están atendiendo?', 'ayuda', '12345', 'Buenas tardes, quería consultar por mi suscripción',
    'Gracias, todavía no me llega el reembolso',
  ]) {
    assert.equal(clasificarMensaje(t, 'chat'), null, t);
  }
});

test('fotos, audios y documentos siempre pasan; los stickers nunca', () => {
  assert.equal(clasificarMensaje('gracias', 'image'), null);
  assert.equal(clasificarMensaje('', 'ptt'), null);
  assert.equal(clasificarMensaje('', 'document'), null);
  assert.equal(clasificarMensaje('', 'sticker'), 'sticker');
  assert.equal(clasificarMensaje('', 'chat'), null);
});
