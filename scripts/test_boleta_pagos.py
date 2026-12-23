# -*- coding: utf-8 -*-
"""Pruebas de los pagos de Boletas por emitir: "un pago por período, en orden", el pago de una
reserva Book The Look por su referencia, y la referencia de Mercado Pago que guarda la cartola.

Carga directamente addons/oulalab_buk_sii_import/models/boleta_formato.py (funciones puras) y
mp_release_service.py (con un Odoo de mentira: solo se prueba la lectura del reporte). Datos
ficticios. Correr con:

    python3 -I scripts/test_boleta_pagos.py
"""
import importlib.util
import sys
import types
import unittest
from datetime import date
from pathlib import Path

MODELOS = Path(__file__).resolve().parent.parent / 'addons' / 'oulalab_buk_sii_import' / 'models'


def cargar(nombre):
    spec = importlib.util.spec_from_file_location(nombre, MODELOS / f'{nombre}.py')
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def odoo_de_mentira():
    """Lo mínimo de odoo para importar mp_release_service sin Odoo."""
    odoo = types.ModuleType('odoo')
    odoo.api = types.SimpleNamespace(model=lambda funcion: funcion)
    odoo.models = types.SimpleNamespace(AbstractModel=object, Model=object)
    odoo._ = lambda texto, *args, **kwargs: texto
    excepciones = types.ModuleType('odoo.exceptions')
    excepciones.UserError = type('UserError', (Exception,), {})
    sys.modules.setdefault('odoo', odoo)
    sys.modules.setdefault('odoo.exceptions', excepciones)


fmt = cargar('boleta_formato')
odoo_de_mentira()
liberaciones = cargar('mp_release_service')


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


class PagoDeLaReserva(unittest.TestCase):
    """Book The Look: el cobro de la reserva, buscado por su referencia (nunca por monto)."""

    def test_cobro_por_asociar_por_el_total(self):
        self.assertEqual(fmt.estado_pago_reserva(115000, 115000, 0, 115000), 'ok')

    def test_sin_cobro_con_la_referencia(self):
        self.assertEqual(fmt.estado_pago_reserva(115000, 0, 0, None), 'sin_cobro')

    def test_cobro_devuelto(self):
        self.assertEqual(fmt.estado_pago_reserva(92000, 92000, 92000, 92000), 'devuelto')

    def test_cobro_sin_conciliar_con_la_clienta(self):
        self.assertEqual(fmt.estado_pago_reserva(115000, 115000, 0, None), 'sin_conciliar')

    def test_cobro_ya_asociado_a_otro_documento(self):
        self.assertEqual(fmt.estado_pago_reserva(115000, 115000, 0, 0), 'asociado')

    def test_devolucion_parcial(self):
        self.assertEqual(fmt.estado_pago_reserva(115000, 115000, 15000, 115000),
                         'devolucion_parcial')

    def test_monto_distinto_no_queda_lista(self):
        # La boleta y el cobro de la reserva no calzan: se revisa, no se busca otro pago.
        self.assertEqual(fmt.estado_pago_reserva(95000, 115000, 0, 115000), 'monto_distinto')


REPORTE = """DATE,SOURCE_ID,EXTERNAL_REFERENCE,RECORD_TYPE,DESCRIPTION,NET_CREDIT_AMOUNT,NET_DEBIT_AMOUNT,GROSS_AMOUNT,BALANCE_AMOUNT,METADATA
2026-12-01T00:00:00.000-03:00,,,initial_available_balance,,1000.00,0.00,0.00,1000.00,
2026-12-15T10:00:00.000-03:00,111,00000000-0000-4000-8000-000000000001,release,payment,110000.00,0.00,115000.00,111000.00,
2026-12-16T11:00:00.000-03:00,111,00000000-0000-4000-8000-000000000001,release,refund,0.00,110000.00,-115000.00,1000.00,
2026-12-17T09:00:00.000-03:00,222,,release,payment,90000.00,0.00,95000.00,91000.00,
2026-12-17T09:30:00.000-03:00,333,Venta presencial,release,payment,5000.00,0.00,5000.00,96000.00,
2026-12-18T12:00:00.000-03:00,444,loan-777,release,payment,500000.00,0.00,0.00,596000.00,
2026-12-19T15:00:00.000-03:00,555,,release,payout,0.00,50000.00,0.00,546000.00,
"""


class ReferenciaDeMercadoPago(unittest.TestCase):
    """La carga de la cartola guarda la referencia externa de cada cobro y devolución."""

    def setUp(self):
        self.servicio = liberaciones.MpReleaseService()
        self.refs = self.servicio._refs_externas(self.servicio.parse_report(REPORTE))

    def test_cobro_y_devolucion_guardan_la_referencia(self):
        ref = '00000000-0000-4000-8000-000000000001'
        for uid in ('MPAS-111-LIB-GROSS', 'MPAS-111-LIB-FEE', 'MPAS-111-LIB-NET',
                    'MPAS-111-DEV-20261216110000-GROSS', 'MPAS-111-DEV-20261216110000-FEE'):
            self.assertEqual(self.refs.get(uid), ref, uid)

    def test_sin_referencia_prestamo_o_venta_presencial_no_se_guardan(self):
        self.assertEqual(set(self.refs.values()), {'00000000-0000-4000-8000-000000000001'})
        self.assertFalse([uid for uid in self.refs if uid.startswith(('MPAS-222', 'MPAS-333',
                                                                       'MPAS-444', 'MPAS-555'))])


if __name__ == '__main__':
    unittest.main()
