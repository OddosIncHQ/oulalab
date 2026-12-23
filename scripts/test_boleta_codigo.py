"""Pruebas del código de producto que va al portal de boletas (máximo 15 caracteres) y de la
tarifa de suscriptora de Book The Look.

Carga addons/oulalab_buk_sii_import/models/boleta_formato.py directamente (funciones puras, sin
Odoo). Datos ficticios. Correr con:

    python3 -I scripts/test_boleta_codigo.py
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


class CodigoParaElPortal(unittest.TestCase):
    """Código de barras (o referencia interna) en 15 caracteres como máximo."""

    def test_codigo_de_barras_que_cabe_va_igual(self):
        self.assertEqual(fmt.codigo_portal('202611PREMFLX', '202611PREMFLX'), ('202611PREMFLX', False))

    def test_sin_codigo_de_barras_va_la_referencia(self):
        self.assertEqual(fmt.codigo_portal(False, '202612LUXURY'), ('202612LUXURY', False))

    def test_se_quitan_los_ceros_del_correlativo_dejando_dos_digitos(self):
        self.assertEqual(fmt.codigo_portal('DRSALPMADMDM00002', 'PV26SHN-ALM-DRS-FLOWERS-M-00002'),
                         ('DRSALPMADMDM02', False))

    def test_correlativo_de_tres_digitos(self):
        self.assertEqual(fmt.codigo_portal('ABCDEFGHIMDM00123', ''), ('ABCDEFGHIMDM123', False))

    def test_la_talla_antes_del_correlativo_no_se_toca(self):
        # Nueve letras, talla 038 y correlativo 00001.
        self.assertEqual(fmt.codigo_portal('BLZCLDMAD03800001', ''), ('BLZCLDMAD03801', False))

    def test_si_aun_no_cabe_se_corta_el_texto_y_se_avisa(self):
        self.assertEqual(fmt.codigo_portal('PV26BYLCAMCACTUSS00001', ''), ('PV26BYLCAMCAC01', True))

    def test_sin_correlativo_se_corta_al_final(self):
        self.assertEqual(fmt.codigo_portal(False, '202612PREMSUMMER'), ('202612PREMSUMME', True))

    def test_un_solo_digito_no_se_rellena(self):
        self.assertEqual(fmt.codigo_portal('ABCDEFGHIJKLMNOP5', ''), ('ABCDEFGHIJKLMN5', True))

    def test_sin_codigo(self):
        self.assertEqual(fmt.codigo_portal(False, False), ('', False))


class TarifaDeSuscriptora(unittest.TestCase):
    """Book The Look: contrato activo al reservar, sin término o con término > reserva + 15 días."""

    RESERVA = date(2026, 10, 14)

    def test_contrato_sin_fecha_de_termino(self):
        self.assertTrue(fmt.tarifa_suscriptora([(date(2026, 8, 1), None)], self.RESERVA))

    def test_termino_mas_de_15_dias_despues(self):
        self.assertTrue(fmt.tarifa_suscriptora([(date(2026, 8, 1), date(2026, 10, 30))], self.RESERVA))

    def test_termino_justo_a_los_15_dias_no_alcanza(self):
        self.assertFalse(fmt.tarifa_suscriptora([(date(2026, 8, 1), date(2026, 10, 29))], self.RESERVA))

    def test_contrato_que_empieza_despues_de_reservar(self):
        self.assertFalse(fmt.tarifa_suscriptora([(date(2026, 10, 20), None)], self.RESERVA))

    def test_sin_contratos_o_sin_fecha(self):
        self.assertFalse(fmt.tarifa_suscriptora([], self.RESERVA))
        self.assertFalse(fmt.tarifa_suscriptora([(date(2026, 8, 1), None)], False))


if __name__ == '__main__':
    unittest.main()
