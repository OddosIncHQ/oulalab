"""Pruebas de scripts/alertas_sync.py con datos ficticios (sin Odoo ni red).

    python scripts/test_alertas_sync.py
"""
import csv
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alertas_sync as A  # noqa: E402

AHORA = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)


def iso(dias):
    """Fecha ISO de BO a `dias` desde AHORA (negativo = pasado)."""
    return (AHORA + timedelta(days=dias)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


SUBS = ["ID", "Cliente", "Plan de arriendo", "Inicio", "Expiración", "Estado", "Fecha de alta"]
PAGOS = ["ID", "Estado", "Cliente", "Plan de arriendo", "Monto (CLP)", "Método", "Referencia",
         "Fecha de pago", "Fecha de alta"]
MP = ["id", "status", "external_reference", "payer_email", "reason", "transaction_amount",
      "date_created", "last_modified"]
CLIENTES = ["Nombre", "Apellido", "Email", "Teléfono", "Comuna", "Dirección app", "Activo",
            "Fecha de alta"]
ARRIENDOS = ["ID", "Cliente", "Email", "Estado", "Prendas", "Fecha del arriendo",
             "Devolución estimada", "Fecha de alta"]
PEDIDOS = ["Código del pedido", "ID interno", "Email del cliente", "Nombre del cliente", "Estado",
           "Estado de pago", "Estado de despacho", "Arriendo vinculado",
           "Estado del arriendo vinculado", "Estado vínculo pedido–arriendo"]
DEVOLUCIONES = ["ID", "Arriendo", "Email", "Activo", "Prendas", "Fecha de alta"]


def escribir(carpeta, prefijo, columnas, filas):
    with open(os.path.join(carpeta, f"{prefijo}-2026-12-21.csv"), "w", newline="",
              encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(columnas)
        w.writerows(filas)


def datos_de_prueba(carpeta, filas_subs=None):
    relleno = range(A.MIN_FILAS)
    subs = [
        ["s-uno", "Clienta Uno", "Premium", iso(-10), iso(20), "active", iso(-10)],
        ["s-dos", "Clienta Dos", "Premium", iso(-10), iso(20), "active", iso(-10)],
        ["s-tres", "Clienta Tres", "Premium", iso(-60), iso(-30), "cancelled", iso(-60)],
        ["s-cuatro", "Clienta Cuatro", "Premium", iso(-5), iso(25), "active", iso(-5)],
        ["s-cinco", "Clienta Cinco", "Básico", iso(-3), iso(27), "active", iso(-3)],
        ["s-seis", "Clienta Seis", "Básico", iso(-3), iso(27), "active", iso(-3)],
        ["s-siete", "Clienta Siete", "Premium", iso(-8), iso(22), "active", iso(-8)],
        ["s-ocho", "Clienta Ocho", "Premium", iso(-40), iso(-12), "active", iso(-40)],
        ["s-demo", "Clienta Demo", "Premium", iso(-3), iso(27), "active", iso(-3)],
    ] + [[f"s-r{i}", f"Relleno {i}", "Premium", iso(-90), iso(-60), "cancelled", iso(-90)]
         for i in relleno]
    pagos = [
        ["p1", "paid", "Clienta Uno", "Premium", "149000", "mercadopago",
         "mp-recurring:s-uno:111", iso(-10), iso(-10)],
        ["p2", "paid", "Clienta Cuatro", "Premium", "149000", "card",
         "checkout:s-cuatro:x", iso(-5), iso(-5)],
        ["p3", "paid", "Clienta Cinco", "Básico", "95000", "mercadopago",
         "checkout:s-cinco:x", iso(-3), iso(-3)],
        ["p4", "paid", "Clienta Seis", "Básico", "95000", "cash", "efectivo-1", iso(-3), iso(-3)],
        ["p5", "failed", "Clienta Nueve", "Premium", "149000", "mercadopago",
         "mp-recurring:s-x:1", "", iso(-10)],
        ["p6", "failed", "Clienta Diez", "Premium", "149000", "mercadopago",
         "mp-recurring:s-y:1", "", iso(-100)],
        ["p7", "failed", "Clienta Once", "Premium", "149000", "mercadopago",
         "mp-recurring:s-z:1", "", iso(-20)],
        ["p8", "paid", "Clienta Once", "Premium", "149000", "mercadopago",
         "mp-recurring:s-z:2", iso(-15), iso(-15)],
        ["p9", "failed", "Clienta Doce", "Prueba Oulalab", "1000", "mercadopago",
         "mp-recurring:s-w:1", "", iso(-5)],
        ["p10", "paid", "Clienta Ocho", "Premium", "149000", "mercadopago",
         "mp-recurring:s-ocho:5", iso(-40), iso(-40)],
    ] + [[f"p-r{i}", "paid", f"Relleno {i}", "Premium", "149000", "cash", "efectivo",
          iso(-90), iso(-90)] for i in relleno]
    mp = [
        ["m-uno", "authorized", "s-uno", "uno@ejemplo.cl", "Premium", "149000", iso(-10), iso(-10)],
        ["m-dos", "cancelled", "s-dos", "dos@ejemplo.cl", "Premium", "149000", iso(-40), iso(-2)],
        ["m-tres", "authorized", "s-tres", "tres@ejemplo.cl", "Premium", "149000", iso(-90),
         iso(-90)],
        ["m-cinco", "authorized", "otra-ref", "otro@ejemplo.cl", "Básico", "95000", iso(-3),
         iso(-3)],
        ["m-siete-a", "authorized", "s-siete", "siete@ejemplo.cl", "Premium", "149000", iso(-200),
         iso(-180)],
        ["m-siete-b", "authorized", "", "siete@ejemplo.cl", "Premium", "149000", iso(-8), iso(-8)],
        ["m-ocho", "authorized", "s-ocho", "ocho@ejemplo.cl", "Premium", "149000", iso(-40),
         iso(-40)],
        ["m-demo", "cancelled", "s-demo", "demo@ejemplo.cl", "Premium", "149000", iso(-3), iso(-3)],
    ] + [[f"m-r{i}", "cancelled", f"r{i}", f"r{i}@ejemplo.cl", "Premium", "149000", iso(-90),
          iso(-90)] for i in relleno]
    clientes = [["Clienta", "Siete", "siete@ejemplo.cl", "", "", "", "true", iso(-200)],
                ["Clienta", "Quince", "quince@ejemplo.cl", "", "", "", "true", iso(-30)]]
    arriendos = [
        ["a-sin-pedido", "Clienta Uno", "uno@ejemplo.cl", "active", "3", iso(-5), iso(10), iso(-5)],
        ["a-overdue", "Clienta Dos", "dos@ejemplo.cl", "overdue", "3", iso(-30), iso(-2), iso(-30)],
        ["a-recibido", "Clienta Tres", "tres@ejemplo.cl", "active", "3", iso(-30), iso(-1),
         iso(-30)],
        ["a-atrasado", "", "quince@ejemplo.cl", "active", "3", iso(-30), iso(-10), iso(-30)],
        ["a-al-dia", "Clienta Seis", "seis@ejemplo.cl", "active", "3", iso(-5), iso(-3), iso(-5)],
    ] + [[f"a-r{i}", f"Relleno {i}", "", "returned", "3", iso(-90), iso(-60), iso(-90)]
         for i in relleno]
    pedidos = [
        ["P-DOS", "o2", "dos@ejemplo.cl", "Clienta Dos", "fulfilled", "captured", "fulfilled",
         "a-overdue", "overdue", "synced"],
        ["P-TRES", "o3", "tres@ejemplo.cl", "Clienta Tres", "fulfilled", "captured", "fulfilled",
         "a-recibido", "active", "synced"],
        ["P-QUINCE", "o4", "quince@ejemplo.cl", "Clienta Quince", "fulfilled", "captured",
         "fulfilled", "a-atrasado", "active", "synced"],
        ["P-SEIS", "o5", "seis@ejemplo.cl", "Clienta Seis", "fulfilled", "captured", "fulfilled",
         "a-al-dia", "active", "synced"],
        ["P-CONFLICTO", "o6", "uno@ejemplo.cl", "Clienta Uno", "cancelled", "cancelled",
         "not_fulfilled", "a-r1", "returned", "conflict"],
    ] + [[f"P-R{i}", f"or{i}", "", f"Relleno {i}", "fulfilled", "captured", "fulfilled",
          f"a-r{i}", "returned", "synced"] for i in relleno]
    devoluciones = [["d1", "a-recibido", "tres@ejemplo.cl", "received", "3", iso(-1)],
                    ["d2", "a-overdue", "dos@ejemplo.cl", "pending", "3", iso(-2)]]
    escribir(carpeta, "subscriptions", SUBS, subs if filas_subs is None else subs[:filas_subs])
    escribir(carpeta, "payments", PAGOS, pagos)
    escribir(carpeta, "mp_preapproval", MP, mp)
    escribir(carpeta, "customers", CLIENTES, clientes)
    escribir(carpeta, "rentals", ARRIENDOS, arriendos)
    escribir(carpeta, "orders", PEDIDOS, pedidos)
    escribir(carpeta, "return-orders", DEVOLUCIONES, devoluciones)


class FakeOdoo:
    """Lo justo de la API de Odoo que usa sincronizar()."""

    def __init__(self):
        self.ids = 100
        self.equipos, self.etapas, self.etiquetas, self.tickets = {}, {}, {}, {}
        self.notas, self.actividades = [], []

    def nuevo(self):
        self.ids += 1
        return self.ids

    def __call__(self, model, method, *args, **kw):
        if model == "res.users" and method == "read":
            return [{"company_id": [2, "Compañía"]}]
        if model == "helpdesk.team":
            if method == "search_read":
                nombre = args[0][0][2]
                return [dict(id=i, active=e["active"]) for i, e in self.equipos.items()
                        if e["name"] == nombre]
            if method == "create":
                i = self.nuevo()
                self.equipos[i] = dict(args[0], active=True, alias_name=False)
                return i
            if method == "read":
                return [{"alias_name": self.equipos[args[0][0]]["alias_name"]}]
            if method == "write":
                self.equipos[args[0][0]].update(args[1])
                return True
        if model == "helpdesk.stage":
            if method == "create":
                i = self.nuevo()
                self.etapas[i] = args[0]
                return i
            if method == "search_read":
                return [dict(id=i, name=e["name"], fold=e["fold"], sequence=e["sequence"])
                        for i, e in sorted(self.etapas.items(), key=lambda x: x[1]["sequence"])]
        if model == "helpdesk.tag":
            if method == "search":
                return [i for i, n in self.etiquetas.items() if n == args[0][0][2]]
            if method == "create":
                i = self.nuevo()
                self.etiquetas[i] = args[0]["name"]
                return i
        if model == "helpdesk.ticket":
            if method == "search_read":
                return [dict(id=i, description=t["description"], active=t["active"],
                             stage_id=[t["stage_id"], "x"],
                             fold=self.etapas[t["stage_id"]]["fold"])
                        for i, t in self.tickets.items()]
            if method == "create":
                i = self.nuevo()
                primera = min(self.etapas, key=lambda e: self.etapas[e]["sequence"])
                self.tickets[i] = dict(args[0], stage_id=primera, active=True)
                return i
            if method == "write":
                self.tickets[args[0][0]].update(args[1])
                return True
            if method == "message_post":
                self.notas.append(args[0][0])
                return [1]
            if method in ("activity_schedule", "activity_feedback"):
                self.actividades.append((method, args[0][0]))
                return [1]
        raise AssertionError(f"llamada no esperada: {model}.{method}")

    def etapa(self, nombre):
        return next(i for i, e in self.etapas.items() if e["name"] == nombre)


class TestAlertas(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        A.EXPORT_DIR = self.tmp.name
        datos_de_prueba(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def tipos(self):
        alertas, _, _ = A.calcular(AHORA)
        return {a.clave: a for a in alertas}

    def test_suscripciones(self):
        t = self.tipos()
        self.assertIn("sub-activa-mp-no-cobra:clienta-dos", t)
        self.assertIn("sub-inactiva-mp-cobra:clienta-tres", t)
        self.assertIn("sub-activa-sin-mp:clienta-cuatro", t)
        self.assertIn("mp-duplicada:clienta-siete", t)
        self.assertIn("sub-ciclo-vencido:clienta-ocho", t)
        for limpia in ("clienta-uno", "clienta-cinco", "clienta-seis", "clienta-demo"):
            self.assertFalse([c for c in t if c.startswith("sub-") and c.endswith(limpia)], limpia)

    def test_cobros(self):
        t = self.tipos()
        self.assertTrue(t["pago-rechazado:clienta-nueve"].crear)
        self.assertFalse(t["pago-rechazado:clienta-diez"].crear)  # muy antiguo: sin ticket nuevo
        self.assertNotIn("pago-rechazado:clienta-once", t)  # pagó después
        self.assertNotIn("pago-rechazado:clienta-doce", t)  # cobro de prueba

    def test_arriendos(self):
        t = self.tipos()
        self.assertIn("arriendo-sin-pedido:a-sin-pedido", t)
        self.assertIn("arriendo-vencido:a-overdue", t)
        self.assertIn("devolucion-sin-cerrar:a-recibido", t)
        self.assertIn("arriendo-vencido:a-atrasado", t)
        self.assertIn("Clienta Quince", t["arriendo-vencido:a-atrasado"].titulo)
        self.assertIn("vinculo-conflicto:p-conflicto", t)
        self.assertFalse([c for c in t if c.endswith("a-al-dia")])

    def test_export_incompleto(self):
        datos_de_prueba(self.tmp.name, filas_subs=5)
        alertas, evaluados, sin_datos = A.calcular(AHORA)
        self.assertEqual(sin_datos, ["Suscripciones"])
        self.assertFalse(set(A.GRUPOS["Suscripciones"]) & evaluados)
        self.assertFalse([a for a in alertas if a.tipo.startswith("sub-")])

    def test_tickets(self):
        odoo = FakeOdoo()
        alertas, evaluados, _ = A.calcular(AHORA)
        a_crear = [a for a in alertas if a.crear]
        A.sincronizar(odoo, 2, alertas, evaluados, "21-12-2026 17:00")
        self.assertEqual(len(odoo.equipos), 1)
        self.assertEqual(len(odoo.etapas), len(A.ETAPAS))
        self.assertEqual(len(odoo.tickets), len(a_crear))
        self.assertTrue(all("partner_id" not in t for t in odoo.tickets.values()))

        A.sincronizar(odoo, 2, alertas, evaluados, "21-12-2026 18:00")  # misma foto: nada nuevo
        self.assertEqual(len(odoo.tickets), len(a_crear))

        claves = {A.CLAVE_RE.search(t["description"]).group(1): i for i, t in odoo.tickets.items()}
        descartado = claves["sub-activa-sin-mp:clienta-cuatro"]
        odoo.tickets[descartado]["stage_id"] = odoo.etapa(A.ETAPA_DESCARTADA)
        sin_conflicto = [a for a in alertas if not a.clave.startswith("vinculo-conflicto")]
        A.sincronizar(odoo, 2, sin_conflicto, evaluados, "22-12-2026 08:00")
        resuelto = claves["vinculo-conflicto:p-conflicto"]
        self.assertEqual(odoo.tickets[resuelto]["stage_id"], odoo.etapa(A.ETAPA_RESUELTA))
        self.assertEqual(odoo.notas, [resuelto])
        self.assertEqual(odoo.tickets[descartado]["stage_id"], odoo.etapa(A.ETAPA_DESCARTADA))
        self.assertEqual(len(odoo.tickets), len(a_crear))  # el descartado no se reabre

        # Sin datos de arriendos en la corrida: sus tickets no se resuelven solos.
        solo_subs = {t for t in evaluados if not t.startswith(("arriendo", "devolucion"))}
        A.sincronizar(odoo, 2, [], solo_subs - set(A.GRUPOS["Cobros"]), "22-12-2026 13:00")
        abierto = claves["arriendo-sin-pedido:a-sin-pedido"]
        self.assertNotEqual(odoo.tickets[abierto]["stage_id"], odoo.etapa(A.ETAPA_RESUELTA))

    def contratos(self):
        """Contratos de Odoo como los devuelve leer_contratos() (datos ficticios)."""
        def dia(dias):
            return (AHORA + timedelta(days=dias)).strftime("%Y-%m-%d")

        def contrato(i, nombre, estado, cliente, prox, sub=False, email="", fin=False, cierre=45):
            return {"id": i, "name": nombre, "subscription_state": estado, "cliente": cliente,
                    "email": email, "x_bo_subscription_id": sub, "next_invoice_date": dia(prox),
                    "end_date": dia(fin) if fin is not False else False, "cierre_dias": cierre}
        return [
            # cancelada en BO, MP sigue autorizado, contrato vigente (cruce por ID de BO)
            contrato(1, "OULAPLAN-202601-00003", "3_progress", "Clienta Tres Pérez", 5, "s-tres"),
            # activa en BO y MP, pero su único contrato está cerrado
            contrato(2, "OULAPLAN-202601-00001", "6_churn", "Clienta Uno", -40, "s-uno"),
            # activa en BO con contrato vigente (cruce por correo): sin alerta
            contrato(3, "OULAPLAN-202601-00007", "3_progress", "Otra Forma De Nombre", 8,
                     email="siete@ejemplo.cl"),
            # cancelada en BO sin MP vinculado, contrato pausado (cruce por nombre)
            contrato(4, "OULAPLAN-202601-00101", "4_paused", "Relleno 1", -30),
            # renovación atrasada 10 días; Odoo la cierra en 5: prioridad alta
            contrato(5, "OULAPLAN-202601-00005", "3_progress", "Clienta Cinco", -10, cierre=15),
            # atrasada solo 3 días: todavía no
            contrato(6, "OULAPLAN-202601-00006", "3_progress", "Clienta Seis", -3),
            # su fecha de término es antes de la próxima factura: termina, no se renueva
            contrato(7, "OULAPLAN-202601-00008", "3_progress", "Clienta Ocho", -20, fin=-25),
            # contrato de prueba
            contrato(8, "OULAPLAN-202601-00009", "3_progress", "Clienta Demo", -20),
            # pausado con la próxima factura antigua: no es una renovación atrasada
            contrato(9, "OULAPLAN-202601-00010", "4_paused", "Clienta Diez", -60),
            # cancelada en BO, pero el contrato ya tiene fecha de término: sin alerta
            contrato(10, "OULAPLAN-202601-00102", "4_paused", "Relleno 2", 10, fin=25),
        ]

    def test_contratos(self):
        alertas, evaluados, _ = A.calcular(AHORA, self.contratos())
        t = {a.clave: a for a in alertas}
        contratos = {c: a for c, a in t.items() if a.tipo.startswith("contrato-")}
        self.assertEqual(set(contratos), {
            "contrato-baja-pendiente:oulaplan-202601-00003",
            "contrato-baja-pendiente:oulaplan-202601-00101",
            "contrato-sin-vigente:clienta-uno",
            "contrato-renovacion-atrasada:oulaplan-202601-00005",
        })
        baja = t["contrato-baja-pendiente:oulaplan-202601-00003"]
        self.assertIn("sigue autorizado", baja.que_hacer)
        self.assertEqual(baja.datos[0], ("Contrato en Odoo", baja.datos[0][1]))
        self.assertIn("vigente", baja.datos[0][1])
        self.assertIn("Si la baja es real",
                      t["contrato-baja-pendiente:oulaplan-202601-00101"].que_hacer)
        atrasada = t["contrato-renovacion-atrasada:oulaplan-202601-00005"]
        self.assertEqual(atrasada.prioridad, "2")
        self.assertIn("26-12-2026", atrasada.que_pasa)  # 11-12 + 15 días de cierre automático
        self.assertTrue(set(A.GRUPOS["Contratos"]) <= evaluados)
        # Sin contratos (p. ej. ALERTAS_DRY_RUN) no se evalúan ni se resuelven.
        _, evaluados, _ = A.calcular(AHORA)
        self.assertFalse(set(A.GRUPOS["Contratos"]) & evaluados)

    def test_contratos_sin_export_completo(self):
        datos_de_prueba(self.tmp.name, filas_subs=5)
        alertas, evaluados, _ = A.calcular(AHORA, self.contratos())
        self.assertEqual({a.tipo for a in alertas if a.tipo.startswith("contrato-")},
                         {"contrato-renovacion-atrasada"})
        self.assertIn("contrato-renovacion-atrasada", evaluados)
        self.assertNotIn("contrato-baja-pendiente", evaluados)

    def test_leer_contratos(self):
        llamadas = []

        def call(model, method, *args, **kw):
            llamadas.append((model, method))
            if model == "sale.order":
                self.assertIn(("is_subscription", "=", True), args[0])
                return [{"id": 1, "name": "OULAPLAN-202601-00001", "partner_id": [7, "X"],
                         "plan_id": [3, "Mensual"], "subscription_state": "3_progress",
                         "next_invoice_date": "2026-12-01", "end_date": False,
                         "x_bo_subscription_id": "s-uno"}]
            if model == "res.partner":
                return [{"id": 7, "name": "Clienta Uno", "email": " Uno@Ejemplo.cl "}]
            if model == "sale.subscription.plan":
                return [{"id": 3, "auto_close_limit": 15}]
            raise AssertionError(f"llamada no esperada: {model}.{method}")

        c = A.leer_contratos(call)[0]
        self.assertEqual((c["cliente"], c["email"], c["cierre_dias"]),
                         ("Clienta Uno", "uno@ejemplo.cl", 15))
        self.assertTrue(all(m in ("search_read", "read") for _, m in llamadas))

    def test_tickets_de_contratos(self):
        odoo = FakeOdoo()
        alertas, evaluados, _ = A.calcular(AHORA, self.contratos())
        A.sincronizar(odoo, 2, alertas, evaluados, "21-12-2026 17:00")
        self.assertIn("Alerta · Contrato", odoo.etiquetas.values())
        etiqueta = next(i for i, n in odoo.etiquetas.items() if n == "Alerta · Contrato")
        de_contratos = [t for t in odoo.tickets.values() if t["tag_ids"] == [(6, 0, [etiqueta])]]
        self.assertEqual(len(de_contratos), 4)

    def test_equipo_archivado(self):
        odoo = FakeOdoo()
        odoo.equipos[1] = {"name": A.EQUIPO, "active": False, "alias_name": False}
        alertas, evaluados, _ = A.calcular(AHORA)
        A.sincronizar(odoo, 2, alertas, evaluados, "21-12-2026 17:00")
        self.assertEqual(odoo.tickets, {})


if __name__ == "__main__":
    unittest.main()
