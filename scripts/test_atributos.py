"""Pruebas del aplanado de respuestas de la API de atributos de BO. Sin red. Correr:

    python3 -I scripts/test_atributos.py
"""
import importlib.util
import tempfile
import unittest
from pathlib import Path

RUTA = Path(__file__).resolve().parent / "bo_atributos.py"
_spec = importlib.util.spec_from_file_location("bo_atributos", RUTA)
atrib = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(atrib)


class Aplanado(unittest.TestCase):
    def test_lista_directa(self):
        p = [{"id": "a", "name": "Negro", "hex": "#000"}, {"id": "b", "name": "Blanco"}]
        self.assertEqual(atrib.flatten_payload(p), p)

    def test_envuelto_en_data(self):
        p = {"data": [{"id": "a", "name": "Oficina"}]}
        self.assertEqual(atrib.flatten_payload(p), [{"id": "a", "name": "Oficina"}])

    def test_anidado_data_items(self):
        p = {"data": {"items": [{"id": "a", "label": "Gala"}], "total": 1}}
        self.assertEqual(atrib.flatten_payload(p), [{"id": "a", "label": "Gala"}])

    def test_ignora_campos_anidados(self):
        p = [{"id": "a", "name": "Rojo", "parent": {"id": "x"}, "tags": [1, 2]}]
        self.assertEqual(atrib.flatten_payload(p), [{"id": "a", "name": "Rojo"}])

    def test_vacio_o_desconocido(self):
        for mala in ({}, {"meta": 1}, None, [], 5):
            self.assertEqual(atrib.flatten_payload(mala), [])

    def test_csv_union_de_columnas(self):
        rows = [{"id": "a", "name": "Negro", "hex": "#000"}, {"id": "b", "name": "Blanco"}]
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / "colors.csv"
            cols = atrib.write_rows_csv(dest, rows)
            self.assertEqual(cols, ["id", "name", "hex"])
            texto = dest.read_text(encoding="utf-8-sig")
            self.assertIn("id,name,hex", texto)
            self.assertIn("a,Negro,#000", texto)
            self.assertIn("b,Blanco,", texto)


if __name__ == "__main__":
    unittest.main(verbosity=2)
