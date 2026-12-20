import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  extraerFolio, fechaPortal, filaDuplicada, hoyChile, isoDesdeTexto, mismoRut, montoTexto,
  numeroDesdeTexto, rangoDuplicados, revisarVista, rutSinPuntos, sumarDias, textoPorcentaje,
} from '../src/formato.js';

test('números como los muestra el portal', () => {
  assert.equal(numeroDesdeTexto('149.000'), 149000);
  assert.equal(numeroDesdeTexto('$ 119.200'), 119200);
  assert.equal(numeroDesdeTexto('1,00'), 1);
  assert.equal(numeroDesdeTexto('12,5'), 12.5);
  assert.equal(numeroDesdeTexto('0'), 0);
  assert.equal(numeroDesdeTexto('1.234.567'), 1234567);
  assert.equal(numeroDesdeTexto(''), null);
  assert.equal(numeroDesdeTexto(null), null);
  assert.equal(montoTexto(149000), '149.000');
  assert.equal(montoTexto(92000.4), '92.000');
  assert.equal(textoPorcentaje(20), '20');
  assert.equal(textoPorcentaje(12.5), '12,5');
  assert.equal(textoPorcentaje(0), '');
});

test('RUT', () => {
  assert.equal(rutSinPuntos('11.111.111-1'), '11111111-1');
  assert.equal(rutSinPuntos('11111111-1'), '11111111-1');
  assert.equal(rutSinPuntos('7.654.321-k'), '7654321-K');
  assert.ok(mismoRut('11.111.111-1', '111111111'));
  assert.ok(!mismoRut('11.111.111-1', '22222222-2'));
  assert.ok(!mismoRut('', ''));
});

test('fechas', () => {
  assert.equal(hoyChile(new Date('2026-12-21T02:30:00Z')), '2026-12-20', 'de noche en Chile sigue siendo el 20');
  assert.equal(sumarDias('2026-12-30', 3), '2027-01-02');
  assert.equal(sumarDias('2026-03-01', -1), '2026-02-28');
  assert.equal(fechaPortal('2026-12-05'), '05/12/2026');
  assert.equal(isoDesdeTexto('05/12/2026'), '2026-12-05');
  assert.equal(isoDesdeTexto('5-12-2026 10:00'), '2026-12-05');
  assert.equal(isoDesdeTexto('2026-12-05T10:00:00'), '2026-12-05');
  assert.equal(isoDesdeTexto('ayer'), '');
});

test('folio emitido', () => {
  assert.equal(extraerFolio('Documento emitido correctamente con folio N° 17046'), '17046');
  assert.equal(extraerFolio('Folio: 17046'), '17046');
  assert.equal(extraerFolio('BOLETA ELECTRÓNICA\nN° 17046\nS.I.I. SANTIAGO ORIENTE'), '17046');
  assert.equal(extraerFolio('BOLETA ELECTRONICA N°17046'), '17046');
  assert.equal(extraerFolio('BOLETA ELECTRÓNICA\nN° 0\nDOCUMENTO SIN VALIDEZ TRIBUTARIA'), '', 'la vista previa no es un folio');
  assert.equal(extraerFolio('DIRECCIÓN : Pasaje Uno N° 5'), '', 'un N° de dirección no es folio');
  assert.equal(extraerFolio('Doc.Ref Folio Cod Ref\nCONTRATO OULAPLAN202611 04087'), '', 'la referencia no es el folio');
  assert.equal(extraerFolio(''), '');
});

const plan = {
  origen: 'OULAPLAN-202612-09001',
  fecha: '2026-12-18',
  periodo_inicio: '2026-12-18',
  receptor: { rut: '11111111-1', nombre: 'ANA PRUEBA', direccion: 'Calle 1', comuna: 'LAS CONDES', email: '' },
  lineas: [{ codigo: '202605PREMIUM', detalle: '1 mes 18122026 hasta 17012027', descripcion: '', cantidad: 1, precio: 149000, descuento: 0, descuento_pct: 0, subtotal: 149000 }],
  referencia: { tipo: '803', nombre: 'CONTRATO', folio: 'OULAPLAN202612', codigo: '09001' },
  total: 149000,
};

test('revisión de la vista previa', () => {
  const texto = 'BOLETA ELECTRÓNICA N° 0\nRUT : 11111111-1\n202605PREMIUM 1 UN 1 mes 18122026 hasta 17012027 149.000\nCONTRATO OULAPLAN202612 09001\nTOTAL $ 149.000';
  assert.deepEqual(revisarVista(texto, plan), { verificada: true, faltan: [] });
  const malo = texto.replace('11111111-1', '22222222-2').replace(/149\.000/g, '119.200');
  assert.deepEqual(revisarVista(malo, plan).faltan, ['RUT', 'total']);
  assert.equal(revisarVista('', plan).verificada, false, 'sin texto (imagen): no se puede verificar');
});

test('duplicados en Reportes', () => {
  const rango = rangoDuplicados(plan, '2026-12-20');
  assert.deepEqual(rango, { desde: '2026-12-13', hasta: '2026-12-21' });
  assert.deepEqual(rangoDuplicados({ ...plan, periodo_inicio: '2026-12-25' }, '2026-12-20'),
    { desde: '2026-12-15', hasta: '2026-12-21' }, 'período futuro: desde hoy');
  const filas = [
    { folio: '17001', rut: '11111111-1', fecha: '01/12/2026', tipo: '39', total: 149000, estado: 'Aceptado' }, // fuera de rango
    { folio: '17002', rut: '22222222-2', fecha: '19/12/2026', tipo: '39', total: 149000, estado: 'Aceptado' }, // otro RUT
    { folio: '17003', rut: '11111111-1', fecha: '19/12/2026', tipo: '39', total: 95000, estado: 'Aceptado' }, // otro monto
    { folio: '17004', rut: '11111111-1', fecha: '19/12/2026', tipo: '41', total: 149000, estado: 'Aceptado' }, // exenta
  ];
  assert.equal(filaDuplicada(filas, plan, rango), null);
  const dup = { folio: '17005', rut: '11.111.111-1', fecha: '19/12/2026', tipo: 'Boleta Electrónica (39)', total: 149000, estado: 'Aceptado' };
  assert.equal(filaDuplicada([...filas, dup], plan, rango).folio, '17005');
  assert.equal(filaDuplicada([{ ...dup, estado: 'Anulado' }], plan, rango), null, 'una anulada no cuenta');
  assert.equal(filaDuplicada([{ ...dup, total: null }], plan, rango).folio, '17005', 'sin total en el reporte: mejor revisar');
  const anonima = { ...plan, receptor: null };
  assert.equal(filaDuplicada([dup], anonima, rango), null, 'sin receptor: no la confunde con la de un cliente');
  assert.equal(filaDuplicada([{ ...dup, rut: '66666666-6' }], anonima, rango).folio, '17005');
});
