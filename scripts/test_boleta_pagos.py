# -*- coding: utf-8 -*-
"""Pruebas de la regla "un pago por período, en orden" de Boletas por emitir.

Carga addons/oulalab_buk_sii_import/models/boleta_formato.py directamente (son funciones puras,
sin Odoo). Datos ficticios. Correr con:

    python3 -I scripts/test_boleta_pagos.py
"""
import importlib.util
import unittest
from datetime import date
from pathlib import Path

RUTA = (Path(__file__).resolve().parent.parent
        / 'addons' / 'oulalab_buk_sii_import' / 'models' / 'boleta_formato.py')
_spec = importlib.util.spec_from_file_location('boleta_formato', RUTA)
fmt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fmt)


def inicio(glosa):
    """Inicio del período de una glosa "1 mes … hasta …", como lo lee Odoo."""
    return fmt.periodo_glosa(glosa)[1]


class EmparejarEnOrden(unittest.TestCase):

    def test_pago_antes_del_inicio_del_periodo(self):
        # Mercado Pago cobra el 20 y el período parte el 22: el pago es de ese período.
        periodos = [(inicio('1 mes 22-12-2026 hasta 21-01-2027'), 10)]
        pagos = [(date(2026, 12, 20), 900)]
        self.assertEqual(fmt.emparejar_en_orden(periodos, pagos), {10: 900})

    def test_pago_despues_del_inicio_del_periodo(self):
        # Período desde el 28 y cobro el 2 del mes siguiente: también le corresponde.
        periodos = [(inicio('1 mes 28-12-2026 hasta 27-01-2027'), 11)]
        pagos = [(date(2027, 1, 2), 901)]
        self.assertEqual(fmt.emparejar_en_orden(periodos, pagos), {11: 901})

    def test_el_pago_va_al_periodo_mas_antiguo_sin_pago(self):
        periodos = [
            (inicio('1 mes 18-12-2026 hasta 17-01-2027'), 21),
            (inicio('1 mes 18-11-2026 hasta 17-12-2026'), 20),
        ]
        pagos = [(date(2026, 12, 4), 902)]
        self.assertEqual(fmt.emparejar_en_orden(periodos, pagos), {20: 902})

    def test_el_periodo_toma_el_pago_mas_antiguo(self):
        periodos = [(inicio('1 mes 14-12-2026 hasta 13-01-2027'), 30)]
        pagos = [(date(2026, 12, 15), 904), (date(2026, 11, 15), 903)]
        self.assertEqual(fmt.emparejar_en_orden(periodos, pagos), {30: 903})

    def test_un_pago_por_periodo(self):
        periodos = [(date(2026, 10, 22), 40), (date(2026, 11, 22), 41), (date(2026, 12, 22), 42)]
        pagos = [(date(2026, 11, 20), 911), (date(2026, 12, 20), 912)]
        self.assertEqual(fmt.emparejar_en_orden(periodos, pagos), {40: 911, 41: 912})

    def test_mismo_dia_ordena_por_id(self):
        periodos = [(date(2026, 12, 16), 51), (date(2026, 12, 16), 50)]
        pagos = [(date(2026, 12, 16), 921), (date(2026, 12, 16), 920)]
        self.assertEqual(fmt.emparejar_en_orden(periodos, pagos), {50: 920, 51: 921})

    def test_sin_periodo_en_la_glosa_va_al_final(self):
        # Sin glosa, Odoo usa la fecha de la factura (o date.max si no tiene).
        periodos = [(date.max, 61), (date(2026, 12, 16), 60)]
        pagos = [(date(2026, 12, 16), 930)]
        self.assertEqual(fmt.emparejar_en_orden(periodos, pagos), {60: 930})

    def test_sin_pagos_o_sin_periodos(self):
        self.assertEqual(fmt.emparejar_en_orden([(date(2026, 12, 1), 70)], []), {})
        self.assertEqual(fmt.emparejar_en_orden([], [(date(2026, 12, 1), 940)]), {})


if __name__ == '__main__':
    unittest.main()
