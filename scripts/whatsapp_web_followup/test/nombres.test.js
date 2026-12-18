// Pruebas del cruce agenda de WhatsApp <-> Contactos de Odoo (sin red).
// Correr: npm test

import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  normalizarNombre, palabras, prepararDirectorio, buscarPorNombre, planTelefonos, filasACsv, telefonoRegistrado,
} from '../src/nombres.js';

const P = (id, name, phone = false, extra = {}) => ({ id, name, phone, phone_sanitized: phone ? `+${String(phone).replace(/\D/g, '')}` : false, email: false, ...extra });

const PARTNERS = [
  P(1, 'Camila Andrea Torres Pérez'),
  P(2, 'Josefa Muñoz'),
  P(3, 'María José Rojas', '+56 9 8765 4321'),
  P(4, 'Valentina Soto'),
  P(5, 'Valentina Soto'),
  P(6, 'Francisca Díaz Lagos'),
  P(7, 'Francisca Díaz Vera'),
  P(8, 'Antonia'),
];
const DIR = prepararDirectorio(PARTNERS);

test('normaliza tildes, ñ, mayúsculas, signos y emojis', () => {
  assert.equal(normalizarNombre('  JOSEFA   Muñoz 💜 '), 'josefa munoz');
  assert.equal(normalizarNombre('María-José O\'Higgins'), 'maria jose o higgins');
  assert.deepEqual(palabras('Sra. Josefa Muñoz (clienta) 2'), ['josefa', 'munoz']);
  assert.deepEqual(palabras('Camila T. Oulalab'), ['camila']);
});

test('nombre exacto: mismas palabras sin importar tildes ni orden', () => {
  assert.equal(buscarPorNombre('josefa munoz', DIR).partner.id, 2);
  assert.equal(buscarPorNombre('Muñoz Josefa', DIR).partner.id, 2);
  assert.equal(buscarPorNombre('Josefa Muñoz Oulalab', DIR).tipo, 'exacto');
});

test('nombre parcial: probable solo si hay un único cliente', () => {
  const m = buscarPorNombre('Camila Torres', DIR);
  assert.equal(m.tipo, 'probable');
  assert.equal(m.partner.id, 1);
  const a = buscarPorNombre('Francisca Díaz', DIR);
  assert.equal(a.tipo, 'ambiguo');
  assert.equal(a.criterio, 'probable');
  assert.deepEqual(a.candidatos.map((p) => p.id), [6, 7]);
});

test('dos clientes con el mismo nombre: ambiguo; una sola palabra: nada', () => {
  const a = buscarPorNombre('Valentina Soto', DIR);
  assert.equal(a.tipo, 'ambiguo');
  assert.equal(a.criterio, 'exacto');
  assert.equal(buscarPorNombre('Antonia', DIR).tipo, 'ninguno');
  assert.equal(buscarPorNombre('Camila', DIR).tipo, 'ninguno');
  assert.equal(buscarPorNombre('Pedro Pérez', DIR).tipo, 'ninguno');
});

test('teléfono ya registrado: por número completo o por los últimos 8 dígitos', () => {
  assert.equal(telefonoRegistrado('56987654321', DIR).id, 3);
  assert.equal(telefonoRegistrado('987654321', DIR).id, 3);
  assert.equal(telefonoRegistrado('56911112222', DIR), null);
});

test('plan: completa solo a clientes sin teléfono y reporta el resto', () => {
  const filas = planTelefonos([
    { numero: '56911111111', nombre: 'Josefa Muñoz' }, // exacto, sin teléfono -> completar
    { numero: '56922222222', nombre: 'Camila Torres' }, // probable -> completar (probable)
    { numero: '56933333333', nombre: 'Maria Jose Rojas' }, // tiene otro teléfono -> distinto
    { numero: '56987654321', nombre: 'Otra Persona' }, // número ya en Odoo -> ya_registrado
    { numero: '56944444444', nombre: 'Valentina Soto' }, // dos clientes -> ambiguo
    { numero: '56955555555', nombre: 'Pedro Pérez' }, // nadie -> sin_cliente
    { numero: null, nombre: 'Sin Número' }, // @lid sin número -> sin_telefono
    { numero: '56911111111', nombre: 'Josefa M' }, // número repetido -> se ignora
  ], DIR);
  const por = Object.fromEntries(filas.map((f) => [f.nombreWhatsapp, f]));
  assert.equal(filas.length, 7);
  assert.deepEqual([por['Josefa Muñoz'].accion, por['Josefa Muñoz'].criterio, por['Josefa Muñoz'].partnerId], ['completar', 'exacto', 2]);
  assert.deepEqual([por['Camila Torres'].accion, por['Camila Torres'].criterio], ['completar', 'probable']);
  assert.equal(por['Maria Jose Rojas'].accion, 'distinto');
  assert.equal(por['Otra Persona'].accion, 'ya_registrado');
  assert.equal(por['Otra Persona'].partnerId, 3);
  assert.equal(por['Valentina Soto'].accion, 'ambiguo');
  assert.equal(por['Pedro Pérez'].accion, 'sin_cliente');
  assert.equal(por['Sin Número'].accion, 'sin_telefono');
});

test('plan: dos números para el mismo cliente quedan en conflicto', () => {
  const filas = planTelefonos([
    { numero: '56911111111', nombre: 'Josefa Muñoz' },
    { numero: '56966666666', nombre: 'Muñoz Josefa' },
  ], DIR);
  assert.deepEqual(filas.map((f) => f.accion), ['conflicto', 'conflicto']);
});

test('CSV: separador ;, BOM, comillas y sin fórmulas', () => {
  const csv = filasACsv([
    { accion: 'sin_cliente', nombreWhatsapp: '=HYPERLINK("x")', telefono: '569' },
    { accion: 'ambiguo', nombreWhatsapp: 'Valentina Soto', telefono: '5694', candidatos: [PARTNERS[3], PARTNERS[4]] },
  ]);
  assert.ok(csv.startsWith('\ufeffaccion;criterio;'));
  assert.match(csv, /"'=HYPERLINK\(""x""\)"/);
  assert.match(csv, /Valentina Soto \(#4\) \| Valentina Soto \(#5\)/);
});
