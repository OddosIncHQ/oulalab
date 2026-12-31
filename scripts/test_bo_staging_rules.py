"""Pruebas de las reglas puras de los lotes de revisión BO (bo_sync_rules).

Cubren: cuentas internas y buzones de rol en clientes, vínculo con un contacto existente
en vez de crear un duplicado, contratos ya cancelados y omisiones esperadas ("Omitido").
No se conectan a Odoo. Nombres, emails y teléfonos son ficticios. Correr con:

    python3 -I scripts/test_bo_staging_rules.py
"""
import importlib.util
import unittest
from pathlib import Path

RUTA = Path(__file__).resolve().parent.parent / "addons" / "oulalab_bo_sync" / "models" / "bo_sync_rules.py"
_spec = importlib.util.spec_from_file_location("bo_sync_rules", RUTA)
reglas = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reglas)


class CuentasExcluidas(unittest.TestCase):
    def test_dominios_internos(self):
        for email in ("persona@oulalab.com", "Dev@AcidLabs.com", "admin@oddosinc.com",
                      "jacinta@aidadigital.cl", "x@mail.oulalab.com"):
            self.assertTrue(reglas.bo_customer_exclusion(email).startswith(reglas.BO_SKIP_INTERNAL), email)

    def test_buzones_de_rol_con_etiqueta(self):
        for email in ("hola@gmail.com", "Ventas+web@empresa.cl", "contabilidad@estudio.cl",
                      "noreply@servicio.com"):
            self.assertTrue(reglas.bo_customer_exclusion(email).startswith(reglas.BO_SKIP_ALIAS), email)

    def test_personas_normales(self):
        for email in ("ana.perez@gmail.com", "hola.ana@gmail.com", "maria+bo@gmail.com",
                      "oulalab.fan@gmail.com", "", None, "sin-arroba"):
            self.assertEqual(reglas.bo_customer_exclusion(email), "", email)

    def test_partes_del_email(self):
        self.assertEqual(reglas.bo_email_parts(" Ana+BO@Gmail.com "), ("ana", "gmail.com"))
        self.assertEqual(reglas.bo_email_parts("a@b@c"), ("", ""))


class VincularContacto(unittest.TestCase):
    CANDS = [
        {"id": 10, "name": "Ana Pérez Soto", "phone_digits": "56987654321", "protected": False},
        {"id": 11, "name": "Ana Perez", "phone_digits": "", "protected": False},
        {"id": 1, "name": "Ana Pérez Soto", "phone_digits": "56987654321", "protected": True},
    ]

    def test_mismo_telefono_y_nombre(self):
        pid, motivo = reglas.bo_pick_link_partner("ana perez", "+56 9 8765 4321".replace(" ", "")
                                                  .replace("+", ""), self.CANDS)
        self.assertEqual(pid, 10)
        self.assertIn("teléfono", motivo)

    def test_sin_telefono_mismo_nombre_completo(self):
        pid, _ = reglas.bo_pick_link_partner("Ana Pérez", "", self.CANDS)
        self.assertEqual(pid, 11)

    def test_nunca_vincula_protegidos(self):
        solo_protegido = [self.CANDS[2]]
        self.assertEqual(reglas.bo_pick_link_partner("Ana Pérez Soto", "56987654321", solo_protegido)[0], None)

    def test_ambiguo_no_vincula(self):
        cands = [
            {"id": 20, "name": "Carla Rojas", "phone_digits": "", "protected": False},
            {"id": 21, "name": "Carla  Rojas", "phone_digits": "", "protected": False},
        ]
        pid, motivo = reglas.bo_pick_link_partner("Carla Rojas", "", cands)
        self.assertIsNone(pid)
        self.assertIn("2 contactos", motivo)

    def test_solo_nombre_no_alcanza(self):
        self.assertIsNone(reglas.bo_pick_link_partner("Ana", "", self.CANDS)[0])

    def test_telefono_igual_nombre_distinto(self):
        cands = [{"id": 30, "name": "Pedro Díaz", "phone_digits": "56911112222", "protected": False}]
        self.assertIsNone(reglas.bo_pick_link_partner("Lucía Mora", "56911112222", cands)[0])


class ContratoCerrado(unittest.TestCase):
    def test_baja_de_contrato_ya_cancelado(self):
        self.assertTrue(reglas.bo_subscription_closed("cancel", "3_progress", "cancelled"))
        self.assertTrue(reglas.bo_subscription_closed("sale", "6_churn", "Canceled"))

    def test_baja_de_contrato_vigente_sigue_alertando(self):
        self.assertFalse(reglas.bo_subscription_closed("sale", "3_progress", "cancelled"))

    def test_estado_activo_no_cuenta(self):
        self.assertFalse(reglas.bo_subscription_closed("cancel", "6_churn", "active"))


class OmisionesEsperadas(unittest.TestCase):
    # Mismos textos que arma sale_order.upsert_subscription y res_partner (datos ficticios).
    ESPERADAS = [
        "Ciclo histórico omitido para OULAPLAN-202601-00001: expiración BO (2026-02-01) es anterior "
        "a la vigencia actual en Odoo (2026-12-01).",
        "Suscripción cancelada de vigencia corta omitida (3 días) sin contrato ni factura en Odoo "
        "(Ana | ana@example.com | ID=x).",
        "Suscripción sin pago ni arriendo en Odoo omitida (Ana | ana@example.com | ID=x).",
        "Suscripción de prueba/sospechosa omitida sin contrato, orden ni factura en Odoo (Test | t@x | ID=x).",
        "Ciclo futuro pre-creado omitido para OULAPLAN-202612-00002: inicia el 2027-01-03 en estado "
        "'pending' y no debe alterar el contrato activo en curso.",
        "Cancelación informada por BO para el contrato vigente OULAPLAN-202612-00003 no se registra: "
        "sin preapproval. Un ciclo mensual o un registro de la migración en BO no prueba la baja; "
        "el estado real es el del preapproval de Mercado Pago.",
        "Cuenta BO purgada (abc@invalid.oulalab.com): no se crea ni se actualiza el contacto.",
        "Contrato OULAPLAN-202612-00004 ya cancelado en Odoo; BO informa 'cancelled': sin cambios.",
        "Cuenta interna (dev@acidlabs.com): el dominio acidlabs.com es del equipo o de un proveedor; "
        "no se crea ni se actualiza el contacto.",
        "Alias genérico (hola@empresa.cl): es un buzón de rol, no una persona; no se crea ni se actualiza el contacto.",
        "Cuenta interna: Ana (id 10) es del equipo; no se crea ni se vincula un contacto.",
    ]
    SIGUEN_ALERTA = [
        "Fila de suscripción sin Cliente ni ID.",
        "Omitido (Modo Solo Actualizar Existentes en Odoo): Cliente creado (x@y.cl)",
        "REVISAR: posible duplicado de Ana (id 10), Ana (id 11): 2 contactos con el mismo nombre.",
        "El email a@empresa.cl es de la empresa Empresa SpA (id 50); no se crea un contacto aparte.",
        "REVISAR: Otra cuenta BO de la misma persona: Ana (id 10) ya está ligada a otra cuenta BO "
        "(ana@x.cl); no se crea un duplicado ni se pisa.",
        "",
        None,
    ]

    def test_esperadas_son_omitido(self):
        for msg in self.ESPERADAS:
            self.assertTrue(reglas.bo_safe_skip(msg), msg)

    def test_otras_siguen_como_alerta(self):
        for msg in self.SIGUEN_ALERTA:
            self.assertFalse(reglas.bo_safe_skip(msg), msg)


if __name__ == "__main__":
    unittest.main()
