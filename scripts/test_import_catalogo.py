"""Pruebas de qué CSV deja fuera la carga diaria a Odoo (el catálogo de BO).

Carga scripts/import_to_odoo.py con credenciales ficticias: al importarlo no se conecta a
nada (solo define funciones). Correr con:

    python3 -I scripts/test_import_catalogo.py
"""
import importlib.util
import os
import unittest
from pathlib import Path

for variable in ("ODOO_URL", "ODOO_DB", "ODOO_LOGIN", "ODOO_API_KEY"):
    os.environ.setdefault(variable, "prueba")
os.environ.pop("ODOO_CARGA_CATALOGO", None)

RUTA = Path(__file__).resolve().parent / "import_to_odoo.py"
_spec = importlib.util.spec_from_file_location("import_to_odoo", RUTA)
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)


class CatalogoFueraDeLaCargaDiaria(unittest.TestCase):
    def test_por_defecto_el_catalogo_no_entra(self):
        self.assertFalse(sync.CARGA_CATALOGO)

    def test_reconoce_los_archivos_del_catalogo(self):
        for nombre in (
            "garments-2027-01-20.csv", "categories-2027-01-20.csv", "brands-2027-01-20.csv", "collections-2027-01-20.csv",
            "colors-2027-01-20.csv", "occasions-2027-01-20.csv", "plans-2027-01-20.csv",
            "size-guides-2027-01-20.csv", "product-attributes-size-guides-2027-01-20.csv",
            "product-attributes-colors-2027-01-20.csv", "product-attributes-occasions-2027-01-20.csv",
            "bo_exports/Garments-2027-01-20 (1).csv",
        ):
            self.assertTrue(sync.es_catalogo(nombre), nombre)

    def test_lo_operativo_del_dia_sigue_entrando(self):
        for nombre in (
            "customers-2027-01-20.csv", "leads-2027-01-20.csv", "appointments-2027-01-20.csv", "subscriptions-2027-01-20.csv",
            "payments-2027-01-20.csv", "rentals-2027-01-20.csv", "orders-2027-01-20.csv", "return-orders-2027-01-20.csv",
            "inventory-2027-01-20.csv", "inventory-reservations-2027-01-20.csv", "btl-bookings-2027-01-20.csv",
            "mp_preapproval-2027-01-20.csv", "bo_exports/orders-2027-01-20.csv",
        ):
            self.assertFalse(sync.es_catalogo(nombre), nombre)


if __name__ == "__main__":
    unittest.main()
