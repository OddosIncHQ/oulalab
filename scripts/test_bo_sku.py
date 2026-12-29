"""Pruebas de las funciones puras de SKU de bo_sync_rules (parseo y detección BTL).

No se conectan a Odoo. Los SKU son ficticios, con el mismo formato que los reales. Correr con:

    python3 -I scripts/test_bo_sku.py
"""
import importlib.util
import unittest
from pathlib import Path

RUTA = Path(__file__).resolve().parent.parent / "addons" / "oulalab_bo_sync" / "models" / "bo_sync_rules.py"
_spec = importlib.util.spec_from_file_location("bo_sync_rules", RUTA)
reglas = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reglas)


class ParseoDeSku(unittest.TestCase):
    def test_formato_a_temporada_marca_tipo(self):
        # PV26-<MARCA>-<TIPO>-<MODELO>-<TALLA>: tramo 2 = marca, tramo 3 = tipo.
        self.assertEqual(reglas.parse_bo_sku("PV26-AAA-BLZ-MODELOUNO-M-00002"), ("a", "AAA", "BLZ"))
        self.assertEqual(reglas.parse_bo_sku("PV26-DDD-DRS-MODELOCUATRO-S-00002"), ("a", "DDD", "DRS"))

    def test_formato_a_con_temporada_shn(self):
        self.assertEqual(reglas.parse_bo_sku("PV26SHN-BBB-CJT-MODELODOS-L-00001"), ("a", "BBB", "CJT"))

    def test_formato_b_tipo_marca_canal(self):
        # <TIPO>-<MARCA>-<MAD|SCL|ONL>-…: tramo 1 = tipo, tramo 2 = marca.
        self.assertEqual(reglas.parse_bo_sku("PNT-CCC-MAD-MODELOTRES-L-00002"), ("b", "CCC", "PNT"))
        self.assertEqual(reglas.parse_bo_sku("TCH-FFF-SCL-MODELOSEIS-S"), ("b", "FFF", "TCH"))

    def test_sin_formato(self):
        for malo in ("", "OULABAGRENT", "ABC-DEF", None, "SOLO"):
            self.assertEqual(reglas.parse_bo_sku(malo), (None, "", ""))

    def test_marca_codigo(self):
        self.assertEqual(reglas.bo_sku_marca_codigo("PV26-AAA-BLZ-MODELOUNO-M"), "AAA")
        self.assertEqual(reglas.bo_sku_marca_codigo("PNT-CCC-MAD-MODELOTRES-M"), "CCC")
        self.assertEqual(reglas.bo_sku_marca_codigo("OULABAGRENT"), "")


class DeteccionBtl(unittest.TestCase):
    def test_shn_es_btl(self):
        self.assertTrue(reglas.is_btl_sku("PV26SHN-BBB-CJT-MODELODOS-L-00001"))
        self.assertTrue(reglas.is_btl_sku("pv26shn-eee-cjt-modelocinco-s-00002"))

    def test_btl_explicito(self):
        self.assertTrue(reglas.is_btl_sku("ALGO-BTL-COSA"))
        self.assertTrue(reglas.is_btl_sku("x-btl-y"))

    def test_collection_no_es_btl(self):
        for coll in ("PV26-AAA-BLZ-MODELOUNO-M-00002", "PNT-CCC-MAD-MODELOTRES-L", "", None, "OULABAGRENT"):
            self.assertFalse(reglas.is_btl_sku(coll))

    def test_temporada_que_no_es_shn(self):
        # Una temporada distinta (no terminada en SHN) no es BTL por sí sola.
        self.assertFalse(reglas.is_btl_sku("PV26-GGG-JKT-MODELOSIETE-S-00001"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
