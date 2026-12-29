"""Pruebas de push_ingest.py con datos ficticios y un servidor local de mentira (sin red).

    python test_push_ingest.py        (desde la carpeta donde están los dos archivos, o con su ruta)
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import push_ingest as P  # noqa: E402

P.ESPERA_ENTRE_INTENTOS = 0  # las pruebas no esperan entre intentos

CLAVE = "clave-de-prueba"


class Plataforma(BaseHTTPRequestHandler):
    """Hace de POST /api/ingest: guarda lo que recibe y responde según el plan de la prueba."""

    recibidos = []
    plan = []  # códigos HTTP para los próximos pedidos; después, 200

    def do_POST(self):  # noqa: N802
        cuerpo = self.rfile.read(int(self.headers.get("content-length", 0)))
        estado = Plataforma.plan.pop(0) if Plataforma.plan else 200
        if self.headers.get("x-api-key") != CLAVE:
            estado = 401
        lote = json.loads(cuerpo)
        Plataforma.recibidos.append({"estado": estado, "ruta": self.path, **lote})
        respuesta = json.dumps({"ok": True, "inserted": len(lote["rows"])} if estado == 200 else {"error": "x"}).encode()
        self.send_response(estado)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(respuesta)))
        self.end_headers()
        self.wfile.write(respuesta)

    def log_message(self, *_):  # sin ruido en la salida de las pruebas
        pass


class Clasificar(unittest.TestCase):
    def test_backoffice_solo_las_secciones_que_la_plataforma_lee(self):
        for seccion in ("customers", "leads", "appointments", "subscriptions", "payments", "rentals", "orders", "inventory"):
            self.assertEqual(P.clasificar(f"{seccion}-2027-01-20.csv"), ("backoffice", seccion, None))

    def test_reservas_devoluciones_y_book_the_look(self):
        self.assertEqual(P.clasificar("inventory-reservations-2027-01-20.csv"), ("backoffice", "inventory_reservations", None))
        self.assertEqual(P.clasificar("return-orders-2027-01-20.csv"), ("backoffice", "return_orders", None))
        self.assertEqual(P.clasificar("btl-bookings-2027-01-20.csv"), ("backoffice", "btl_bookings", None))
        # El stock sigue siendo su propio conjunto: no se confunde con las reservas.
        self.assertEqual(P.clasificar("inventory-2027-01-20.csv"), ("backoffice", "inventory", None))

    def test_catalogo(self):
        for seccion in ("garments", "categories", "brands", "colors", "occasions"):
            self.assertEqual(P.clasificar(f"{seccion}-2027-01-20.csv"), ("backoffice", seccion, None))
        # Los atributos de producto pueden traer el prefijo de su ruta en el BackOffice.
        self.assertEqual(P.clasificar("product-attributes-colors-2027-01-20.csv"), ("backoffice", "colors", None))
        self.assertEqual(P.clasificar("product-attributes-occasions-2027-01-20.csv"), ("backoffice", "occasions", None))
        self.assertEqual(P.clasificar("attributes-colors-2027-01-20.csv"), ("backoffice", "colors", None))
        # Planes, colecciones y guías de tallas no los usa la plataforma.
        self.assertIsNone(P.clasificar("plans-2027-01-20.csv"))
        self.assertIsNone(P.clasificar("collections-2027-01-20.csv"))
        self.assertIsNone(P.clasificar("size-guides-2027-01-20.csv"))
        self.assertIn("size_guides", P.BO_SIN_USO)

    def test_todo_conjunto_nuevo_de_backoffice_tiene_su_lista_de_columnas(self):
        completos = {"customers", "leads", "appointments", "subscriptions", "payments", "rentals", "orders", "inventory"}
        for seccion in P.BO_SECCIONES:
            if seccion not in completos:
                self.assertIn(("backoffice", seccion), P.SOLO_COLUMNAS, seccion)
                self.assertIn(("backoffice", seccion), P.SIN_ENLACES, seccion)

    def test_lo_que_no_se_reconoce_no_se_envia(self):
        for nombre in (
            "btl-prices-2027-01-20.csv", "notas.csv", "mp_tax_2027.csv", "sii_resumen.csv", "cartola-2027-01.csv",
            "Centralizacion_Contable_BUK_2027-01.csv", "f290.csv", "bukremuneraciones.csv", "-2027-01-20.csv",
            "colors-backup-2027-01-20.csv", "product-2027-01-20.csv",
        ):
            self.assertIsNone(P.clasificar(nombre), nombre)

    def test_mercado_pago(self):
        self.assertEqual(P.clasificar("mp_preapproval-2027-01-20.csv"), ("mercadopago", "preapproval", None))
        self.assertEqual(P.clasificar("settlement_v2-123456789-manual-2027-01-20-134817.csv"), ("mercadopago", "settlement", None))
        self.assertEqual(P.clasificar("release-report-123456789-2027-01-20.csv"), ("mercadopago", "release", None))

    def test_rcv_del_sii(self):
        self.assertEqual(P.clasificar("RCV_COMPRA_76000000-0_202612.csv"), ("sii", "rcv_compra", "202612"))
        self.assertEqual(P.clasificar("RCV_VENTA_76000000-K_202701.csv"), ("sii", "rcv_venta", "202701"))
        self.assertEqual(P.clasificar("RCV_VENTA_BOLETAS_76000000-0_202612.csv"), ("sii", "rcv_venta_boletas", "202612"))
        self.assertEqual(P.clasificar("RCV_COMPRA_DIFERIDA_76000000-0_202611.csv"), ("sii", "rcv_compra_diferida", "202611"))

    def test_f29(self):
        self.assertEqual(P.clasificar("F29_76000000-0_202611.csv"), ("sii", "f29", "202611"))
        self.assertEqual(P.clasificar("f29_2026-11.csv"), ("sii", "f29", "202611"))
        self.assertEqual(P.clasificar("f29-202701.csv"), ("sii", "f29", "202701"))
        # Sin mes en el nombre (o con uno imposible), el periodo va en cada fila.
        self.assertEqual(P.clasificar("f29.csv"), ("sii", "f29", None))
        self.assertEqual(P.clasificar("f29_202613.csv"), ("sii", "f29", None))
        self.assertEqual(P.clasificar("f29_2027-01-20.csv"), ("sii", "f29", None))

    def test_buk(self):
        self.assertEqual(P.clasificar("buk_remuneraciones_2026-11.csv"), ("buk", "remuneraciones", "202611"))
        self.assertEqual(P.clasificar("BUK-Remuneraciones-202612.csv"), ("buk", "remuneraciones", "202612"))
        self.assertEqual(P.clasificar("buk_remuneraciones.csv"), ("buk", "remuneraciones", None))

    def test_banco_de_chile(self):
        for nombre in ("bancochile_cartola-2027-01-20.csv", "cartola_bancochile_2027-01.csv", "bch_cartola.csv", "banco_chile_cartola_2027.csv", "BancoChile-Cartola.csv"):
            self.assertEqual(P.clasificar(nombre), ("bancochile", "cartola", None), nombre)


class Columnas(unittest.TestCase):
    def test_del_banco_solo_salen_fecha_montos_documento_y_saldo(self):
        fila = {"Fecha": "18/01/2027", "Descripción": "TRANSFERENCIA DE PERSONA INVENTADA", "Canal o Sucursal": "Internet",
                "Cargos (CLP)": "", "Abonos (CLP)": "149.000", "N° Documento": "000123", "Saldo": "1.149.000", "Cuenta": "00-000-00000-00"}
        self.assertEqual(P.solo_columnas("bancochile", "cartola", [fila]),
                         [{"Fecha": "18/01/2027", "Cargos (CLP)": "", "Abonos (CLP)": "149.000", "N° Documento": "000123", "Saldo": "1.149.000"}])

    def test_de_buk_solo_sale_el_resumen(self):
        fila = {"RUT": "11.111.111-1", "Nombres": "Persona", "Apellidos": "Inventada", "Periodo": "2026-11", "Dotación": "3",
                "Líquido a pagar": "1.000.000", "Leyes sociales": "250.000", "Impuesto único": "20.000", "Total haberes": "1.300.000"}
        self.assertEqual(P.solo_columnas("buk", "remuneraciones", [fila]),
                         [{"Periodo": "2026-11", "Dotación": "3", "Líquido a pagar": "1.000.000", "Leyes sociales": "250.000", "Impuesto único": "20.000", "Total haberes": "1.300.000"}])

    def test_de_las_reservas_de_inventario_no_salen_la_clienta_ni_la_nota(self):
        fila = {"Código de reserva": "r-1", "SKU": "PV27-AAA-TOP-UNO-M", "Ubicación": "Bodega", "Cantidad": "1", "Fecha": "2027-01-18",
                "Prenda": "Top Inventado", "Variante / talla": "M", "Origen de la reserva": "order_line", "Código del pedido": "OL-1001",
                "ID del pedido": "p-1", "ID línea de pedido": "l-1", "Arriendo asociado": "a-1", "Estado del arriendo": "active",
                "ID ítem de arriendo": "i-1", "Código de devolución": "", "Estado de devolución": "", "Email asociado": "persona@ejemplo.cl",
                "Nombre del cliente": "Clienta Inventada", "Descripción / nota": "Llamar a Clienta Inventada", "ID de variante": "v-1",
                "ID de prenda": "g-1", "ID de ubicación": "u-1", "ID de origen (trazabilidad)": "o-1"}
        (salida,) = P.solo_columnas("backoffice", "inventory_reservations", [fila])
        self.assertEqual(set(fila) - set(salida), {"Email asociado", "Nombre del cliente", "Descripción / nota", "ID de ubicación", "ID de origen (trazabilidad)"})
        self.assertEqual(salida["Variante / talla"], "M")
        self.assertEqual(salida["Código del pedido"], "OL-1001")

    def test_de_las_devoluciones_no_sale_el_correo(self):
        fila = {"ID": "d-1", "Arriendo": "a-1", "Email": "persona@ejemplo.cl", "Activo": "received", "Prendas": "3", "Fecha de alta": "2027-01-19"}
        self.assertEqual(P.solo_columnas("backoffice", "return_orders", [fila]),
                         [{"ID": "d-1", "Arriendo": "a-1", "Activo": "received", "Prendas": "3", "Fecha de alta": "2027-01-19"}])

    def test_de_book_the_look_no_salen_la_clienta_ni_el_monto(self):
        fila = {"ID reserva BTL": "b-1", "Estado": "confirmed", "Canal": "web", "Email": "persona@ejemplo.cl", "Nombre del cliente": "Clienta Inventada",
                "ID perfil": "perfil-1", "SKU": "PV27-AAA-DRS-UNO-M", "Prenda": "Vestido Inventado", "Talla": "M", "ID de variante": "v-1", "Stock BO": "1",
                "SKU clutch": "", "Clutch": "", "ID de variante clutch": "", "Fecha de entrega": "2027-01-22", "Fin de uso": "2027-01-25",
                "Fecha de devolución": "2027-01-26", "Buffer hasta": "2027-01-28", "Tarifa": "4d", "Monto (CLP)": "39990", "Moneda": "CLP",
                "ID pedido BO": "p-9", "Código pedido BO": "OL-1009", "ID pago BO": "pago-1", "ID hold": "h-1",
                "Fecha de creación": "2027-01-15T12:00:00.000Z", "Última actualización": "2027-01-15T12:05:00.000Z"}
        (salida,) = P.solo_columnas("backoffice", "btl_bookings", [fila])
        self.assertEqual(set(fila) - set(salida),
                         {"Email", "Nombre del cliente", "ID perfil", "Stock BO", "ID de variante clutch", "Tarifa", "Monto (CLP)", "Moneda", "ID pago BO", "ID hold"})
        self.assertEqual(salida["Fecha de devolución"], "2027-01-26")

    def test_del_catalogo_no_salen_fotos_logos_ni_precios(self):
        prenda = {"ID": "g-1", "Nombre": "Vestido Inventado", "SKU": "PV27-AAA-DRS-UNO", "Marca": "Marca Inventada", "Categorías": "c-1,c-2",
                  "Colores": "Azul", "Ocasiones": "Fiesta", "Descripción": "Texto largo", "Precio": "99990", "Slug": "vestido-inventado",
                  "foto_1": "https://fotos.ejemplo.cl/privado/1.jpg", "foto_2": "https://fotos.ejemplo.cl/privado/2.jpg"}
        self.assertEqual(P.solo_columnas("backoffice", "garments", [prenda]),
                         [{"ID": "g-1", "Nombre": "Vestido Inventado", "SKU": "PV27-AAA-DRS-UNO", "Marca": "Marca Inventada", "Categorías": "c-1,c-2",
                           "Colores": "Azul", "Ocasiones": "Fiesta"}])
        marca = {"ID": "m-1", "Nombre": "Marca Inventada", "Slug": "marca-inventada", "URL del logo": "https://fotos.ejemplo.cl/privado/logo.png", "Activo": "true"}
        self.assertEqual(P.solo_columnas("backoffice", "brands", [marca]), [{"ID": "m-1", "Nombre": "Marca Inventada", "Activo": "true"}])
        color = {"Nombre": "Azul", "Hex": "#1F3A93", "Color padre": "", "Imagen": "https://fotos.ejemplo.cl/privado/azul.png"}
        self.assertEqual(P.solo_columnas("backoffice", "colors", [color]), [{"Nombre": "Azul", "Hex": "#1F3A93", "Color padre": ""}])
        ocasion = {"Nombre": "Fiesta", "Descripción": "Texto", "Orden": "2", "Activo": "true"}
        self.assertEqual(P.solo_columnas("backoffice", "occasions", [ocasion]), [{"Nombre": "Fiesta", "Orden": "2", "Activo": "true"}])
        categoria = {"ID": "c-1", "Nombre": "Vestidos", "Fecha de alta": "2026-11-01", "Imagen": "https://fotos.ejemplo.cl/privado/c.png"}
        self.assertEqual(P.solo_columnas("backoffice", "categories", [categoria]), [{"ID": "c-1", "Nombre": "Vestidos", "Fecha de alta": "2026-11-01"}])

    def test_ningun_valor_con_enlace_o_correo_sale_de_los_conjuntos_nuevos(self):
        filas = [{"Nombre": "Vestido Inventado", "Marca": "https://fotos.ejemplo.cl/privado/1.jpg", "SKU": "PV27-AAA-DRS-UNO", "Colores": "persona@ejemplo.cl"},
                 {"Nombre": "garments/ab12/foto.JPG", "Marca": "www.ejemplo.cl", "SKU": "PV27-AAA-DRS-DOS", "Colores": "#1F3A93"}]
        limpias, vaciados = P.sin_enlaces("backoffice", "garments", filas)
        self.assertEqual(vaciados, 4)
        self.assertEqual(limpias, [{"Nombre": "Vestido Inventado", "Marca": "", "SKU": "PV27-AAA-DRS-UNO", "Colores": ""},
                                   {"Nombre": "", "Marca": "", "SKU": "PV27-AAA-DRS-DOS", "Colores": "#1F3A93"}])
        # Lo que no es enlace ni correo queda igual: fechas con hora, códigos, tallas y nombres.
        normal = [{"Fecha": "2027-01-20T10:00:00.000Z", "SKU": "PV27-AAA-TOP-UNO-M-00001", "Prenda": "Top Sophie + Lucie", "Talla": "N/A"}]
        self.assertEqual(P.sin_enlaces("backoffice", "inventory_reservations", normal), (normal, 0))
        # Los conjuntos que ya viajaban completos no cambian.
        lead = [{"Nombre": "Clienta Inventada", "Email": "persona@ejemplo.cl"}]
        self.assertEqual(P.sin_enlaces("backoffice", "leads", lead), (lead, 0))

    def test_columnas_omitidas_y_como_se_nombran_en_el_log(self):
        prenda = {"ID": "g-1", "Nombre": "Vestido Inventado", "foto_1": "x", "URL del logo": "y", "Descripción": "z"}
        self.assertEqual(P.columnas_omitidas("backoffice", "garments", [prenda]), ["foto_1", "URL del logo", "Descripción"])
        self.assertEqual(P.columnas_omitidas("backoffice", "leads", [prenda]), [])
        self.assertEqual(P.columnas_omitidas("backoffice", "garments", []), [])
        self.assertEqual(P.encabezados_para_log(["foto_1", "URL del logo", "Descripción"]), "foto_1, URL del logo, Descripción")
        # Un "encabezado" que parece dato (enlace, correo, número largo o texto largo) solo se cuenta.
        self.assertEqual(P.encabezados_para_log(["foto_1", "https://fotos.ejemplo.cl/1.jpg", "persona@ejemplo.cl", "123456789", "x" * 40]), "foto_1 y 4 más")
        self.assertEqual(P.encabezados_para_log(["persona@ejemplo.cl"]), "1 columna(s)")
        self.assertEqual(P.encabezados_para_log([f"col_{i}" for i in range(40)]).count(","), P.MAX_ENCABEZADOS_EN_LOG - 1)

    def test_los_demas_conjuntos_van_completos(self):
        fila = {"Nombre": "Clienta Inventada", "Estado": "new"}
        self.assertEqual(P.solo_columnas("backoffice", "leads", [fila]), [fila])
        self.assertEqual(P.solo_columnas("sii", "f29", [{"periodo": "2026-11", "codigo": "538", "valor": "100"}]), [{"periodo": "2026-11", "codigo": "538", "valor": "100"}])

    def test_plano(self):
        self.assertEqual(P.plano("N° Documento"), "n documento")
        self.assertEqual(P.plano("  Líquido a pagar "), "liquido a pagar")
        self.assertEqual(P.plano("Cargos (CLP)"), "cargos clp")


class Lotes(unittest.TestCase):
    def test_parte_por_cantidad(self):
        filas = [{"n": i} for i in range(7)]
        self.assertEqual([len(lote) for lote in P.en_lotes(filas, 3)], [3, 3, 1])
        self.assertEqual([len(lote) for lote in P.en_lotes(filas, 5000)], [7])
        self.assertEqual(list(P.en_lotes([], 3)), [])

    def test_parte_por_peso(self):
        filas = [{"texto": "x" * 1_500_000} for _ in range(5)]
        self.assertEqual([len(lote) for lote in P.en_lotes(filas, 5000)], [2, 2, 1])


class Envio(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.servidor = ThreadingHTTPServer(("127.0.0.1", 0), Plataforma)
        threading.Thread(target=cls.servidor.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.servidor.server_address[1]}/api/ingest"

    @classmethod
    def tearDownClass(cls):
        cls.servidor.shutdown()
        cls.servidor.server_close()

    def setUp(self):
        Plataforma.recibidos = []
        Plataforma.plan = []
        self.carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(self.carpeta.cleanup)
        self.entorno = {"INGEST_URL": self.url, "INGEST_API_KEY": CLAVE, "BO_EXPORT_DIR": self.carpeta.name}

    def archivo(self, nombre, texto):
        with open(os.path.join(self.carpeta.name, nombre), "w", encoding="utf-8", newline="") as fh:
            fh.write(texto)

    def correr(self, **extra):
        entorno = {**self.entorno, **extra}
        previo = {k: os.environ.get(k) for k in ("INGEST_URL", "INGEST_API_KEY", "BO_EXPORT_DIR", "INGEST_LOTE", "INGEST_ESTRICTO")}
        for k in previo:
            os.environ.pop(k, None)
        os.environ.update({k: v for k, v in entorno.items() if v is not None})
        salida = io.StringIO()
        try:
            with contextlib.redirect_stdout(salida):
                codigo = P.main()
        finally:
            for k, v in previo.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v
        return codigo, salida.getvalue()

    def exitosos(self):
        return [r for r in Plataforma.recibidos if r["estado"] == 200]

    def test_envia_lo_reconocido_y_omite_el_resto(self):
        self.archivo("leads-2027-01-20.csv", "Nombre,Origen,Estado,Fecha de alta\nClienta Inventada 9,Instagram,new,2027-01-18\nClienta Inventada 8,Evento,new,2027-01-19\n")
        self.archivo("RCV_VENTA_76000000-0_202612.csv", "Nro;Tipo Doc;Rut cliente;Folio;Fecha Docto;Monto Neto;Monto IVA;Monto total\n")
        self.archivo("plans-2027-01-20.csv", "ID,Nombre,Precio/mes\n1,Plan Inventado,49990\n")
        self.archivo("informe_123456789.csv", "a,b\n1,2\n")
        self.archivo("notas.txt", "no es un CSV")
        codigo, salida = self.correr()
        self.assertEqual(codigo, 0)
        self.assertEqual(sorted((r["source"], r["dataset"]) for r in Plataforma.recibidos), [("backoffice", "leads"), ("sii", "rcv_venta")])
        leads = next(r for r in Plataforma.recibidos if r["dataset"] == "leads")
        self.assertEqual(leads["ruta"], "/api/ingest")
        self.assertEqual([f["_fila"] for f in leads["rows"]], [1, 2])
        self.assertEqual({f["_archivo"] for f in leads["rows"]}, {"leads-2027-01-20.csv"})
        self.assertEqual(len({f["_envio"] for f in leads["rows"]}), 1)
        self.assertEqual(leads["rows"][0]["Nombre"], "Clienta Inventada 9")
        # El export vacío va como una sola fila marcadora, con el mes del nombre del archivo.
        rcv = next(r for r in Plataforma.recibidos if r["dataset"] == "rcv_venta")
        self.assertEqual(len(rcv["rows"]), 1)
        self.assertEqual({k: v for k, v in rcv["rows"][0].items() if k != "_envio"}, {"_vacio": "1", "_archivo": "RCV_VENTA_76000000-0_202612.csv", "_periodo": "202612"})
        # El log solo trae conteos y nombres de archivos omitidos, sin números largos.
        self.assertIn("backoffice/leads: 2 filas", salida)
        self.assertIn("sii/rcv_venta: export sin filas (informado)", salida)
        self.assertIn("omitido (la plataforma no lo usa): plans-2027-01-20.csv", salida)
        self.assertIn("omitido (nombre no reconocido): informe_….csv", salida)
        self.assertIn("2 filas enviadas, 0 archivo(s) sin enviar, 2 omitido(s)", salida)
        for dato in ("Clienta", "Instagram", "Plan Inventado", "49990", "123456789", CLAVE):
            self.assertNotIn(dato, salida)

    def test_reservas_devoluciones_book_the_look_y_catalogo_sin_clientas_ni_enlaces(self):
        self.archivo("inventory-reservations-2027-01-20.csv",
                     "Código de reserva,SKU,Prenda,Variante / talla,Cantidad,Fecha,Origen de la reserva,Código del pedido,Arriendo asociado,Estado del arriendo,"
                     "Email asociado,Nombre del cliente,Descripción / nota\n"
                     "r-1,PV27-AAA-TOP-UNO-M,Top Inventado,M,1,2027-01-18,order_line,OL-1001,a-1,active,persona@ejemplo.cl,Clienta Inventada,Llamar a Clienta Inventada\n"
                     "r-2,PV27-AAA-DRS-UNO-S,Vestido Inventado,S,1,2027-01-19,manual,,,,,,Sesión de fotos\n")
        self.archivo("return-orders-2027-01-20.csv", "ID,Arriendo,Email,Activo,Prendas,Fecha de alta\nd-1,a-1,persona@ejemplo.cl,received,3,2027-01-19\n")
        self.archivo("btl-bookings-2027-01-20.csv",
                     "ID reserva BTL,Estado,Canal,Email,Nombre del cliente,ID perfil,SKU,Prenda,Talla,Fecha de entrega,Fin de uso,Fecha de devolución,Monto (CLP),Código pedido BO\n"
                     "b-1,confirmed,web,persona@ejemplo.cl,Clienta Inventada,perfil-1,PV27-AAA-DRS-UNO-M,Vestido Inventado,M,2027-01-22,2027-01-25,2027-01-26,39990,OL-1009\n")
        self.archivo("garments-2027-01-20.csv",
                     "ID,Nombre,SKU,Marca,Categorías,Colores,Descripción,foto_1,foto_2\n"
                     "g-1,Vestido Inventado,PV27-AAA-DRS-UNO,Marca Inventada,\"c-1,c-2\",Azul,Texto,https://fotos.ejemplo.cl/privado/1.jpg,https://fotos.ejemplo.cl/privado/2.jpg\n"
                     "g-2,Top Inventado,PV27-AAA-TOP-UNO,https://fotos.ejemplo.cl/privado/marca.png,c-3,,Texto,,\n")
        self.archivo("brands-2027-01-20.csv", "ID,Nombre,Slug,URL del logo\nm-1,Marca Inventada,marca-inventada,https://fotos.ejemplo.cl/privado/logo.png\n")
        self.archivo("product-attributes-colors-2027-01-20.csv", "Nombre,Hex,Color padre\nAzul,#1F3A93,\n")
        self.archivo("collections-2027-01-20.csv", "ID,Nombre,Imagen\n1,Colección Inventada,https://fotos.ejemplo.cl/privado/c.png\n")
        codigo, salida = self.correr(INGEST_ESTRICTO="1")
        self.assertEqual(codigo, 0)
        por_conjunto = {r["dataset"]: r["rows"] for r in Plataforma.recibidos}
        self.assertEqual(sorted(por_conjunto), ["brands", "btl_bookings", "colors", "garments", "inventory_reservations", "return_orders"])
        self.assertTrue(all(r["source"] == "backoffice" for r in Plataforma.recibidos))
        # Nada de lo enviado trae a la clienta, una nota, un monto, una foto o un logo.
        todo = json.dumps(Plataforma.recibidos, ensure_ascii=False)
        for dato in ("persona@ejemplo.cl", "Clienta Inventada", "Llamar", "Sesión de fotos", "perfil-1", "39990", "fotos.ejemplo.cl", "https://",
                     "Email", "Nombre del cliente", "Descripci", "ID perfil", "Monto", "foto_", "URL del logo", "Slug", "marca-inventada", "Colección"):
            self.assertNotIn(dato, todo, dato)
        campos = lambda fila: {k: v for k, v in fila.items() if not k.startswith("_")}  # noqa: E731
        self.assertEqual(campos(por_conjunto["inventory_reservations"][0]),
                         {"Código de reserva": "r-1", "SKU": "PV27-AAA-TOP-UNO-M", "Prenda": "Top Inventado", "Variante / talla": "M", "Cantidad": "1",
                          "Fecha": "2027-01-18", "Origen de la reserva": "order_line", "Código del pedido": "OL-1001", "Arriendo asociado": "a-1",
                          "Estado del arriendo": "active"})
        self.assertEqual(campos(por_conjunto["return_orders"][0]), {"ID": "d-1", "Arriendo": "a-1", "Activo": "received", "Prendas": "3", "Fecha de alta": "2027-01-19"})
        self.assertEqual(campos(por_conjunto["btl_bookings"][0]),
                         {"ID reserva BTL": "b-1", "Estado": "confirmed", "Canal": "web", "SKU": "PV27-AAA-DRS-UNO-M", "Prenda": "Vestido Inventado", "Talla": "M",
                          "Fecha de entrega": "2027-01-22", "Fin de uso": "2027-01-25", "Fecha de devolución": "2027-01-26", "Código pedido BO": "OL-1009"})
        self.assertEqual([campos(f) for f in por_conjunto["garments"]],
                         [{"ID": "g-1", "Nombre": "Vestido Inventado", "SKU": "PV27-AAA-DRS-UNO", "Marca": "Marca Inventada", "Categorías": "c-1,c-2", "Colores": "Azul"},
                          {"ID": "g-2", "Nombre": "Top Inventado", "SKU": "PV27-AAA-TOP-UNO", "Marca": "", "Categorías": "c-3", "Colores": ""}])
        self.assertEqual(campos(por_conjunto["brands"][0]), {"ID": "m-1", "Nombre": "Marca Inventada"})
        self.assertEqual(campos(por_conjunto["colors"][0]), {"Nombre": "Azul", "Hex": "#1F3A93", "Color padre": ""})
        # El log cuenta; del catálogo nombra además las columnas que no se enviaron (encabezados).
        self.assertIn("backoffice/inventory_reservations: 2 filas; 3 columna(s) sin enviar\n", salida)
        self.assertIn("backoffice/return_orders: 1 filas; 1 columna(s) sin enviar\n", salida)
        self.assertIn("backoffice/btl_bookings: 1 filas; 4 columna(s) sin enviar\n", salida)
        self.assertIn("backoffice/garments: 2 filas; 3 columna(s) sin enviar: Descripción, foto_1, foto_2; 1 valor(es) con enlace o correo sin enviar\n", salida)
        self.assertIn("backoffice/brands: 1 filas; 2 columna(s) sin enviar: Slug, URL del logo\n", salida)
        self.assertIn("backoffice/colors: 1 filas\n", salida)
        self.assertIn("omitido (la plataforma no lo usa): collections-2027-01-20.csv", salida)
        for dato in ("persona@ejemplo.cl", "Clienta", "Vestido", "Marca Inventada", "fotos.ejemplo.cl", "39990", "Email", CLAVE):
            self.assertNotIn(dato, salida, dato)

    def test_cartola_del_banco_sin_glosa_y_resumen_de_buk_sin_nombres(self):
        self.archivo("bancochile_cartola-2027-01-20.csv", "Fecha;Descripción;Cargos (CLP);Abonos (CLP);N° Documento;Saldo\n18/01/2027;TRANSFERENCIA DE PERSONA INVENTADA;;149.000;000123;1.149.000\n")
        self.archivo("buk_remuneraciones_2026-12.csv", "RUT,Nombres,Dotación,Líquido a pagar,Leyes sociales,Impuesto único,Total haberes\n11.111.111-1,Persona Inventada,3,1000000,250000,20000,1300000\n")
        self.archivo("F29_76000000-0_202612.csv", "codigo,valor\n538,190000\n91,45000\n")
        codigo, _ = self.correr()
        self.assertEqual(codigo, 0)
        por_conjunto = {(r["source"], r["dataset"]): r["rows"] for r in Plataforma.recibidos}
        self.assertEqual(sorted(por_conjunto), [("bancochile", "cartola"), ("buk", "remuneraciones"), ("sii", "f29")])
        todo = json.dumps(Plataforma.recibidos, ensure_ascii=False)
        for dato in ("PERSONA INVENTADA", "Persona Inventada", "11.111.111-1", "Descripci", "Nombres", "RUT"):
            self.assertNotIn(dato, todo)
        banco = por_conjunto[("bancochile", "cartola")][0]
        self.assertEqual({k: v for k, v in banco.items() if not k.startswith("_")}, {"Fecha": "18/01/2027", "Cargos (CLP)": "", "Abonos (CLP)": "149.000", "N° Documento": "000123", "Saldo": "1.149.000"})
        buk = por_conjunto[("buk", "remuneraciones")][0]
        self.assertEqual(buk["_periodo"], "202612")
        self.assertEqual(buk["Líquido a pagar"], "1000000")
        self.assertEqual([(f["codigo"], f["valor"], f["_periodo"]) for f in por_conjunto[("sii", "f29")]], [("538", "190000", "202612"), ("91", "45000", "202612")])

    def test_un_archivo_del_banco_sin_las_columnas_esperadas_no_se_envia(self):
        self.archivo("bancochile_cartola.csv", "Glosa;Titular\nALGO;PERSONA INVENTADA\n")
        codigo, salida = self.correr(INGEST_ESTRICTO="1")
        self.assertEqual(codigo, 1)
        self.assertEqual(Plataforma.recibidos, [])
        self.assertIn("bancochile/cartola: el archivo no trae las columnas esperadas; no se envió.", salida)

    def test_cada_archivo_va_en_un_solo_envio_salvo_que_se_pida_partirlo(self):
        self.archivo("customers-2027-01-20.csv", "Nombre,Apellido\n" + "".join(f"Clienta,Inventada {i}\n" for i in range(1, 8)))
        self.correr()
        self.assertEqual([len(r["rows"]) for r in Plataforma.recibidos], [7])
        Plataforma.recibidos = []
        self.correr(INGEST_LOTE="3")
        self.assertEqual([len(r["rows"]) for r in Plataforma.recibidos], [3, 3, 1])
        self.assertEqual(len({f["_envio"] for r in Plataforma.recibidos for f in r["rows"]}), 1)
        self.assertEqual([f["_fila"] for r in Plataforma.recibidos for f in r["rows"]], [1, 2, 3, 4, 5, 6, 7])

    def test_sin_configuracion_no_envia(self):
        self.archivo("leads-2027-01-20.csv", "Nombre\nClienta Inventada\n")
        codigo, salida = self.correr(INGEST_API_KEY=None)
        self.assertEqual((codigo, Plataforma.recibidos), (0, []))
        self.assertIn("faltan INGEST_URL o INGEST_API_KEY", salida)
        self.assertEqual(self.correr(INGEST_URL=None, INGEST_ESTRICTO="1")[0], 1)

    def test_no_envia_la_clave_sin_https(self):
        self.archivo("leads-2027-01-20.csv", "Nombre\nClienta Inventada\n")
        codigo, salida = self.correr(INGEST_URL="http://plataforma.ejemplo.cl/api/ingest")
        self.assertEqual((codigo, Plataforma.recibidos), (1, []))
        self.assertIn("debe ser https://", salida)

    def test_si_la_plataforma_rechaza_la_clave_no_insiste(self):
        for nombre in ("customers-2027-01-20.csv", "leads-2027-01-20.csv", "orders-2027-01-20.csv"):
            self.archivo(nombre, "Nombre\nClienta Inventada\n")
        codigo, salida = self.correr(INGEST_API_KEY="otra-clave")
        self.assertEqual(codigo, 0)
        self.assertEqual(len(Plataforma.recibidos), 1)
        self.assertIn("la plataforma rechazó la clave (HTTP 401)", salida)
        self.assertIn("0 filas enviadas, 3 archivo(s) sin enviar", salida)
        self.assertNotIn("otra-clave", salida)
        self.assertEqual(self.correr(INGEST_API_KEY="otra-clave", INGEST_ESTRICTO="1")[0], 1)

    def test_si_la_plataforma_no_responde_no_insiste(self):
        for nombre in ("customers-2027-01-20.csv", "leads-2027-01-20.csv"):
            self.archivo(nombre, "Nombre\nClienta Inventada\n")
        codigo, salida = self.correr(INGEST_URL="http://127.0.0.1:9/api/ingest")  # puerto cerrado
        self.assertEqual((codigo, Plataforma.recibidos), (0, []))
        self.assertIn("la plataforma no respondió", salida)
        self.assertIn("No se intentó con los archivos que faltaban.", salida)
        self.assertIn("2 archivo(s) sin enviar", salida)

    def test_un_error_pasajero_se_reintenta_como_un_envio_nuevo(self):
        self.archivo("leads-2027-01-20.csv", "Nombre\nClienta Inventada\n")
        Plataforma.plan = [500]
        codigo, salida = self.correr()
        self.assertEqual(codigo, 0)
        self.assertEqual([r["estado"] for r in Plataforma.recibidos], [500, 200])
        primero, segundo = (r["rows"][0]["_envio"] for r in Plataforma.recibidos)
        self.assertNotEqual(primero, segundo)
        self.assertIn("backoffice/leads: 1 filas", salida)

    def test_un_archivo_rechazado_no_frena_a_los_demas(self):
        for nombre in ("customers-2027-01-20.csv", "leads-2027-01-20.csv"):
            self.archivo(nombre, "Nombre\nClienta Inventada\n")
        Plataforma.plan = [400]
        codigo, salida = self.correr()
        self.assertEqual(codigo, 0)
        self.assertEqual([(r["dataset"], r["estado"]) for r in Plataforma.recibidos], [("customers", 400), ("leads", 200)])
        self.assertIn("backoffice/customers: el servidor respondió 400; no se envió.", salida)
        self.assertIn("1 filas enviadas, 1 archivo(s) sin enviar", salida)

    def test_si_la_plataforma_sigue_caida_tras_el_reintento_se_detiene(self):
        for nombre in ("customers-2027-01-20.csv", "leads-2027-01-20.csv"):
            self.archivo(nombre, "Nombre\nClienta Inventada\n")
        Plataforma.plan = [502, 502]
        _, salida = self.correr()
        self.assertEqual([r["estado"] for r in Plataforma.recibidos], [502, 502])
        self.assertIn("la plataforma no está respondiendo (HTTP 502)", salida)


if __name__ == "__main__":
    unittest.main()
