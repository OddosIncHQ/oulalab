"""Pruebas de qué reservas Book The Look de BO se registran en Odoo.

Hasta el 30-11-2026 solo cuentan las órdenes BTL de Odoo; desde el 01-12-2026 (hora de Chile)
toda reserva se registra, salvo pruebas, simulaciones, ajustes o cuentas internas, y si hay
dudas se pregunta. Carga addons/oulalab_bo_sync/models/bo_sync_rules.py directamente
(funciones puras, sin Odoo). Datos ficticios. Correr con:

    python3 -I scripts/test_btl_reservas.py
"""
import importlib.util
import unittest
from pathlib import Path

RUTA = (Path(__file__).resolve().parent.parent
        / 'addons' / 'oulalab_bo_sync' / 'models' / 'bo_sync_rules.py')
_spec = importlib.util.spec_from_file_location('bo_sync_rules', RUTA)
reglas = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reglas)


class CorteDelPrimeroDeDiciembre(unittest.TestCase):
    """Hasta el 30-11-2026 (hora de Chile) es historia de BO."""

    def test_el_ultimo_minuto_de_noviembre_en_chile_es_historia(self):
        # 23:59 del 30-11 en Chile (verano, UTC-3) = 02:59 UTC del 01-12.
        self.assertTrue(reglas.btl_es_historia('2026-12-01T02:59:00.000Z'))

    def test_desde_la_medianoche_del_primero_ya_no(self):
        self.assertFalse(reglas.btl_es_historia('2026-12-01T03:00:00.000Z'))
        self.assertFalse(reglas.btl_es_historia('2026-12-16T00:48:31.040Z'))

    def test_septiembre_es_historia(self):
        self.assertTrue(reglas.btl_es_historia('2026-09-13T15:01:00.000Z'))

    def test_sin_fecha_no_es_historia(self):
        self.assertFalse(reglas.btl_es_historia(''))


class PruebasYCuentasInternas(unittest.TestCase):

    def test_correo_interno(self):
        self.assertIn('cuenta interna', reglas.btl_prueba('alguien@oulalab.com', 'Ana Pérez'))

    def test_proveedor_que_prueba_el_sistema(self):
        self.assertIn('cuenta interna', reglas.btl_prueba('dev@aidadigital.cl', 'Ana Pérez'))

    def test_palabras_de_prueba_en_el_nombre(self):
        self.assertIn('"test"', reglas.btl_prueba('ana@gmail.com', 'Ana Test'))
        self.assertIn('"prueba"', reglas.btl_prueba('x@gmail.com', 'Reserva de prueba'))
        self.assertIn('"simulación"', reglas.btl_prueba('x@gmail.com', 'Simulación BTL'))
        self.assertIn('"ajuste"', reglas.btl_prueba('x@gmail.com', 'Ajuste de stock'))

    def test_apellidos_que_contienen_esas_letras_no_son_prueba(self):
        self.assertEqual(reglas.btl_prueba('ana.demonte@gmail.com', 'Ana Demonte'), '')
        self.assertEqual(reglas.btl_prueba('celeste.contesse@gmail.com', 'Celeste Contesse'), '')

    def test_clienta_comun(self):
        self.assertEqual(reglas.btl_prueba('clienta@gmail.com', 'María Pérez'), '')


class Dudas(unittest.TestCase):
    """Se registra solo si alguien aprueba la línea."""

    def test_sin_correo(self):
        self.assertEqual(reglas.btl_dudas('', 92000, '2026-12-05T10:00:00.000Z', '2026-12-09'),
                         ['BO no identifica a la clienta (perfil sin correo)'])

    def test_creada_despues_de_la_entrega(self):
        dudas = reglas.btl_dudas('a@b.cl', 92000, '2026-12-10T19:30:00.000Z', '2026-12-09')
        self.assertEqual(len(dudas), 1)
        self.assertIn('después de su entrega del 09-12-2026', dudas[0])

    def test_creada_el_mismo_dia_de_la_entrega_no_es_duda(self):
        self.assertEqual(reglas.btl_dudas('a@b.cl', 92000, '2026-12-09T14:00:00.000Z', '2026-12-09'), [])

    def test_monto_de_prueba(self):
        self.assertEqual(reglas.btl_dudas('a@b.cl', 1, '2026-12-05T10:00:00.000Z', '2026-12-09'),
                         ['monto de 1 CLP'])


class EstadosSinConfirmar(unittest.TestCase):

    def test_hold_abierto_o_desistido(self):
        self.assertTrue(reglas.btl_hold_abierto('Pending Payment'))
        self.assertTrue(reglas.btl_hold_abierto('hold'))
        self.assertFalse(reglas.btl_hold_abierto('expired'))
        self.assertFalse(reglas.btl_hold_abierto('abandoned'))

    def test_fase_de_los_holds(self):
        self.assertEqual(reglas.btl_booking_phase('Pending Payment'), 'unconfirmed')
        self.assertEqual(reglas.btl_booking_phase('abandoned'), 'unconfirmed')


if __name__ == '__main__':
    unittest.main()
