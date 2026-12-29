"""Pruebas de las reglas puras de planes de bo_sync_rules (nombre normalizado, UUID y compañía).

No se conectan a Odoo. Los UUID son ficticios. Correr con:

    python3 -I scripts/test_plan_map.py
"""
import importlib.util
import unittest
from pathlib import Path

RUTA = Path(__file__).resolve().parent.parent / "addons" / "oulalab_bo_sync" / "models" / "bo_sync_rules.py"
_spec = importlib.util.spec_from_file_location("bo_sync_rules", RUTA)
reglas = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reglas)

UUID_A = "aaaaaaaa-0000-4000-8000-000000000001"
UUID_B = "bbbbbbbb-0000-4000-8000-000000000002"
UUID_C = "cccccccc-0000-4000-8000-000000000003"


class NombreDePlan(unittest.TestCase):
    def test_espacios_y_mayusculas(self):
        self.assertEqual(reglas.plan_name_key("Premium  Summer"), "premium summer")
        self.assertEqual(reglas.plan_name_key("  premium summer "), "premium summer")
        self.assertEqual(reglas.plan_name_key("PREMIUM\tSUMMER"), "premium summer")
        self.assertEqual(reglas.plan_name_key(None), "")


class ElegirPlan(unittest.TestCase):
    PLANES = [
        (1, UUID_A, "Básico"),
        (2, UUID_B, "Premium"),
        (6, False, "Premium Summer"),
    ]

    def test_doble_espacio_calza_con_un_espacio(self):
        self.assertEqual(reglas.plan_pick(self.PLANES, name="Premium  Summer"), (6, ""))

    def test_uuid_manda_sobre_el_nombre(self):
        planes = self.PLANES + [(7, UUID_C, "Otro nombre")]
        self.assertEqual(reglas.plan_pick(planes, uuid=UUID_C, name="Premium  Summer"), (7, ""))

    def test_uuid_nuevo_con_nombre_de_plan_sin_uuid(self):
        # El plan de Odoo no tiene UUID todavía: el nombre basta y el upsert le pondrá el UUID.
        self.assertEqual(reglas.plan_pick(self.PLANES, uuid=UUID_C, name="Premium  Summer"), (6, ""))

    def test_homonimo_con_otro_uuid_no_se_pisa(self):
        # BO tiene dos planes "Premium": el segundo no debe pisar el UUID del primero.
        pid, motivo = reglas.plan_pick(self.PLANES, uuid=UUID_C, name="Premium")
        self.assertIsNone(pid)
        self.assertIn("otro UUID", motivo)

    def test_dos_planes_mismo_nombre_en_odoo(self):
        planes = self.PLANES + [(8, False, "premium  summer")]
        pid, motivo = reglas.plan_pick(planes, name="Premium Summer")
        self.assertIsNone(pid)
        self.assertIn("2 planes", motivo)

    def test_sin_plan(self):
        self.assertEqual(reglas.plan_pick(self.PLANES, name="Luxury"), (None, ""))
        self.assertEqual(reglas.plan_pick(self.PLANES, name=""), (None, ""))


class Compania(unittest.TestCase):
    def test_por_defecto_es_2(self):
        self.assertEqual(reglas.OULALAB_COMPANY_ID, 2)
        for raw in (None, "", "abc", "0", "-1"):
            self.assertEqual(reglas.company_id_from_param(raw), 2)

    def test_parametro(self):
        self.assertEqual(reglas.company_id_from_param(" 3 "), 3)


if __name__ == "__main__":
    unittest.main()
