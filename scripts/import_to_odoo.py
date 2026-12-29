#!/usr/bin/env python3
"""Importa automaticamente los CSVs del dia a Odoo via RPC.

Pensado para correr como un paso del workflow `bo_daily_export`, justo despues de
generar `bo_exports/*.csv`. Sube los CSVs como adjuntos, corre el asistente de
sincronizacion diaria (oulalab.bo.daily.sync.wizard) en modo revision -- que ya
respeta el orden de prioridad (mp_preapproval antes que subscriptions, etc.) -- y,
segun ODOO_SYNC_APPLY, aplica los lotes.

Variables de entorno (GitHub Secrets):
  ODOO_URL        URL de la instancia, p.ej. https://oulalab.odoo.com
  ODOO_DB         Nombre de la base
  ODOO_LOGIN      Usuario (email) con permisos de sincronizacion BO
  ODOO_API_KEY    API key de ese usuario (Preferencias > Seguridad de la cuenta)
  ODOO_UID        (opcional) id del usuario dueno de la key. Se usa si
                  authenticate() rechaza la API key (ver resolve_uid).
  ODOO_SYNC_APPLY Modo de aplicacion (default: safe):
                    all  -> aprobar y aplicar TODOS los lotes validos
                    safe -> aplicar las entidades de bajo riesgo; de
                            suscripciones, pagos, pedidos, arriendos y
                            reservas Book The Look solo las actualizaciones
                            limpias (las altas y los cambios de plan quedan
                            en revision); inventario, clientes y leads quedan
                            en revision manual
                    none -> solo crear los lotes en la bandeja de revision
  ODOO_SYNC_SUPERSEDE  (default: 1) Cada lote nuevo trae la foto completa del
                  dia para su tipo, asi que los lotes ANTERIORES del mismo tipo
                  que siguen abiertos quedan obsoletos: se descartan sus lineas
                  no aplicadas (las aplicadas no se tocan) y, si el lote no tenia
                  nada aplicado, el lote completo. 0 para desactivarlo.
  ODOO_CARGA_CATALOGO  (default: 0) Con 1, tambien entran a este sync los CSV del
                  catalogo de BO (garments-, categories-, brands-, collections-,
                  colors-, occasions- y plans-). Por defecto quedan fuera: la
                  corrida completa los exporta para la plataforma interna, y en
                  Odoo el de prendas reescribe la categoria y la marca.
  BO_EXPORT_DIR   Carpeta de los CSVs (default: bo_exports)

Nota: usa XML-RPC (/xmlrpc/2), soportado en Odoo 19 (deprecado; migrar al API
json-2 antes de Odoo 22). La API key va como password en execute_kw.
"""
import base64
import glob
import os
import re
import socket
import sys
import time
import xmlrpc.client

# .strip() en todas: evita que un espacio o salto de linea pegado por error en
# el secret de GitHub rompa la autenticacion (la key/login quedarian "sucios").
URL = os.environ["ODOO_URL"].strip().rstrip("/")
DB = os.environ["ODOO_DB"].strip()
LOGIN = os.environ["ODOO_LOGIN"].strip()
API_KEY = os.environ["ODOO_API_KEY"].strip()
APPLY = os.environ.get("ODOO_SYNC_APPLY", "safe").strip().lower()
EXPORT_DIR = os.environ.get("BO_EXPORT_DIR", "bo_exports")
UID_FALLBACK = os.environ.get("ODOO_UID", "").strip()
SUPERSEDE = os.environ.get("ODOO_SYNC_SUPERSEDE", "1").strip().lower() not in ("0", "false", "no")
# Estados de lote que todavia esperan revision (los 'applied' y 'discarded' no se tocan).
OPEN_STATES = ["pending_review", "partially_applied"]

# Entidades de bajo riesgo: en modo 'safe' se auto-aplican. El resto
# (inventory, subscriptions, payments, orders, rentals) queda en revision.
#
# customers y leads quedan TAMBIEN en revision (15-dic-2026): al actualizar un
# contacto, upsert_from_bo_customer pisa su email y direccion, y _find_bo_partner
# cae a coincidencias difusas (campo BO guardado, telefono, nombre). En el lote
# 263 eso iba a escribir datos de cuentas de prueba/internas de BO sobre la
# empresa "Oulalab Latam", sobre "Rw Creative Labs Spa" y sobre contactos de
# usuarios internos. Volver a agregarlas aqui cuando el cruce sea solo por email
# exacto y no toque empresas ni usuarios internos.
SAFE_ENTITIES = {
    "mp_preapproval",
    "appointments",
    "inventory_reservations",
    "return_orders",
}
# Entidades financieras: en modo 'safe' se aplican solas SOLO sus actualizaciones limpias
# de registros que ya existen en Odoo. Quedan en revision las altas (contratos nuevos,
# leads de pagos sin contrato, ordenes o arriendos nuevos), las lineas con alertas y,
# en suscripciones, los cambios de plan (cambian el precio del contrato).
# Requiere oulalab_bo_sync >= 19.0.16.16.18: pagos y suscripciones ya no repiten notas
# ni dejan en "Ultimo pago" el pago mas antiguo al aplicarse todos los dias (15-dic-2026).
# btl_bookings (16-dic-2026): reservas Book The Look. Desde el 24-dic-2026, las reservas
# creadas en BO desde el 01-12-2026 se registran solas en Odoo (ALTAS_SOLAS): la validacion
# solo aprueba las altas limpias; las que traen alertas (dudas de prueba o ajuste, contacto
# nuevo, prenda sin unidad libre, salida o devolucion por registrar) esperan aprobacion.
UPDATE_ONLY_ENTITIES = {
    "subscriptions",
    "payments",
    "orders",
    "rentals",
    "btl_bookings",
}
# Entidades de UPDATE_ONLY_ENTITIES cuyas altas limpias tambien se aplican solas.
ALTAS_SOLAS = {"btl_bookings"}
# CSVs que NO van por este sync (contabilidad: se importan en oulalab_buk_sii_import).
SKIP_TOKENS = ("settlement", "release", "rcv_", "mp_tax", "sii_")
# De esos, la cartola y el settlement de Mercado Pago SI se cargan en cada corrida con la
# Carga Diaria Contable de Odoo (account.daily.import.wizard), igual que al subir el ZIP a
# mano: el saldo de la cuenta de Mercado Pago queda al dia sin pasos manuales. El RCV del SII
# sigue por la carga manual. ODOO_CARGA_MP=0 lo desactiva.
MP_TOKENS = ("settlement", "release")
CARGA_MP = os.environ.get("ODOO_CARGA_MP", "1").strip().lower() not in ("0", "false", "no")
# Centralizacion Contable de BUK que bajo el robot (scripts/export_buk_centralizacion.py). Va
# fuera de bo_exports/ para no entrar en ningun artefacto (el repo es publico) y se carga en
# borrador. El log publico solo dice el mes y cuantos asientos: el detalle queda en Odoo, en
# el diario de Remuneraciones. ODOO_CARGA_BUK=0 lo desactiva.
BUK_DIR = os.environ.get("BUK_DIR", "buk_privado")
CARGA_BUK = os.environ.get("ODOO_CARGA_BUK", "1").strip().lower() not in ("0", "false", "no")
# Catalogo de BO (prendas, categorias, marcas, colecciones, colores, ocasiones, guias de tallas y
# planes). La corrida completa lo exporta para la plataforma interna (INCLUDE_CATALOG=true), pero
# NO entra a este sync: dejaria varios lotes mas en la bandeja cada dia y, al aplicarse, el de
# prendas reescribe la categoria y la marca de cada prenda en Odoo (upsert_from_bo_garment). El
# catalogo se sigue cargando a mano desde Odoo cuando haga falta. ODOO_CARGA_CATALOGO=1 lo vuelve a
# incluir aqui. Los atributos (colores, ocasiones, guias de tallas) solo alimentan la plataforma;
# el wizard de Odoo no los carga, por eso tambien quedan fuera.
CATALOG_TOKENS = ("garment", "categor", "brand", "collection", "color", "occasion", "size-guide", "size_guide")
CARGA_CATALOGO = os.environ.get("ODOO_CARGA_CATALOGO", "0").strip().lower() in ("1", "true", "si", "yes")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def es_catalogo(nombre):
    """True si el CSV es del catalogo de BO (garments-, categories-, brands-, collections-,
    colors-, occasions-, size-guides- o plans-<fecha>.csv), que este sync no carga."""
    bajo = os.path.basename(nombre).lower()
    return bajo.startswith(("plans-", "plans_", "plan-", "plan_")) or any(tok in bajo for tok in CATALOG_TOKENS)


def sin_datos(texto):
    """Quita correos, RUTs y telefonos de un texto que va al log de GitHub (es publico)."""
    texto = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "[correo]", texto or "")
    texto = re.sub(r"\b\d{1,2}\.?\d{3}\.?\d{3}-[\dkK]\b", "[rut]", texto)
    return re.sub(r"\+?56\s?9\s?\d{4}\s?\d{4}", "[telefono]", texto)


# Odoo.sh se reinicia unos minutos con cada merge a main y responde 502/503/504. El sync
# espera a que vuelva en vez de fallar (el 21-dic-2026 un reinicio hizo perder la carga
# del dia y el error se informo como "API key no valida").
ODOO_ESPERA_INTENTOS = int(os.environ.get("ODOO_ESPERA_INTENTOS", "12"))
ODOO_ESPERA_SEGUNDOS = int(os.environ.get("ODOO_ESPERA_SEGUNDOS", "45"))
NO_DISPONIBLE = (502, 503, 504)


def odoo_no_disponible(exc):
    """True si el error es de Odoo caido o reiniciandose (no de credenciales)."""
    if isinstance(exc, xmlrpc.client.ProtocolError):
        return exc.errcode in NO_DISPONIBLE
    return isinstance(exc, (ConnectionError, socket.timeout, TimeoutError, OSError))


def esperar_odoo(common):
    """Espera a que Odoo responda (version() no pide credenciales). True si respondio."""
    for intento in range(1, ODOO_ESPERA_INTENTOS + 1):
        try:
            common.version()
            if intento > 1:
                print(f"Odoo volvio a responder (intento {intento}).")
            return True
        except Exception as exc:  # noqa: BLE001
            if not odoo_no_disponible(exc):
                print(f"Odoo respondio con un error inesperado: {type(exc).__name__}: {str(exc)[:200]}")
                return True  # que lo diga la autenticacion
            print(f"Odoo no disponible ({type(exc).__name__}: {str(exc)[:120]}); "
                  f"reintento {intento}/{ODOO_ESPERA_INTENTOS} en {ODOO_ESPERA_SEGUNDOS} s...")
            time.sleep(ODOO_ESPERA_SEGUNDOS)
    return False


def cargar_mercado_pago(call):
    """Sube el settlement y el Reporte de Liberaciones de Mercado Pago y corre la Carga
    Diaria Contable con ellos (solo crea lo que falta: no duplica). Un error no frena el sync."""
    archivos = sorted(
        f for f in glob.glob(os.path.join(EXPORT_DIR, "*.csv"))
        if any(tok in os.path.basename(f).lower() for tok in MP_TOKENS)
    )
    if not archivos:
        print("Mercado Pago: esta corrida no trae settlement ni cartola (nada que cargar).")
        return
    try:
        adjuntos = []
        for f in archivos:
            with open(f, "rb") as fh:
                adjuntos.append(call("ir.attachment", "create", {
                    "name": os.path.basename(f),
                    "datas": base64.b64encode(fh.read()).decode(),
                    "mimetype": "text/csv",
                }))
        wiz = call("account.daily.import.wizard", "create", {
            "attachment_ids": [(6, 0, adjuntos)],
            "auto_post": False,
        })
        call("account.daily.import.wizard", "action_run", [wiz])
        log = call("account.daily.import.wizard", "read", [wiz], fields=["result_log"])
        texto = (log[0].get("result_log") if log else "") or "(sin detalle)"
        print(f"Mercado Pago cargado en Odoo ({', '.join(os.path.basename(f) for f in archivos)}):")
        print(sin_datos(texto))
    except Exception as exc:  # noqa: BLE001
        print(f"Aviso: no se pudo cargar Mercado Pago en Odoo: {type(exc).__name__}: {str(exc)[:300]}")


def cargar_buk(call, uid):
    """Carga en borrador la Centralizacion Contable de BUK que bajo el robot, por la Carga
    Diaria Contable (que no duplica un mes ya cargado). El Excel queda adjunto al diario de
    Remuneraciones y el resultado completo, como nota en ese diario: el log publico solo
    dice el mes y cuantos asientos. Un error no frena el sync."""
    archivos = sorted(glob.glob(os.path.join(BUK_DIR, "*.xlsx")))
    if not archivos:
        return
    try:
        compania = call("res.users", "read", [uid], fields=["company_id"])[0]["company_id"][0]
        diario = call("res.company", "read", [compania],
                      fields=["buk_salary_journal_id"])[0].get("buk_salary_journal_id")
    except Exception:  # noqa: BLE001
        diario = False
    for f in archivos:
        nombre = os.path.basename(f)
        try:
            with open(f, "rb") as fh:
                vals = {"name": nombre, "datas": base64.b64encode(fh.read()).decode(),
                        "mimetype": XLSX}
            if diario:
                vals.update(res_model="account.journal", res_id=diario[0])
            adjunto = call("ir.attachment", "create", vals)
            wiz = call("account.daily.import.wizard", "create", {
                "attachment_ids": [(6, 0, [adjunto])],
                "auto_post": False,
            })
            call("account.daily.import.wizard", "action_run", [wiz])
            leido = call("account.daily.import.wizard", "read", [wiz], fields=["result_log"])
            texto = (leido[0].get("result_log") if leido else "") or ""
        except Exception as exc:  # noqa: BLE001
            # Sin el texto del error: podria traer nombres o RUTs de trabajadores.
            print(f"Aviso: no se pudo cargar la centralizacion de BUK en Odoo ({type(exc).__name__}).")
            continue
        cargado = re.search(r"BUK (Remuneracion \S+) \((\d+) asiento", texto)
        if cargado and "IMPORTADOS" in texto:
            print(f"BUK: {cargado.group(1)} cargada en borrador ({cargado.group(2)} asiento(s)). "
                  "Revisala en Odoo antes de publicarla.")
        elif "ya está importada" in texto:
            print("BUK: ese mes ya estaba en Odoo; no se duplico.")
        else:
            print("BUK: Odoo no cargo la centralizacion; el detalle quedo en el diario de "
                  "Remuneraciones.")
        if diario:
            try:
                lineas = " · ".join(x.strip() for x in texto.splitlines() if x.strip())
                call("account.journal", "message_post", [diario[0]],
                     body=f"Carga automatica de BUK ({nombre}): {lineas or 'sin detalle'}",
                     message_type="comment", subtype_xmlid="mail.mt_note")
            except Exception:  # noqa: BLE001
                pass


def resolve_uid(common, models):
    """Devuelve (uid, metodo) o (None, motivo).

    1. authenticate(): el flujo normal de XML-RPC.
    2. Si lo rechaza, ODOO_UID + la API key directo en execute_kw. En este Odoo 19
       authenticate() rechaza la key aunque execute_kw la acepta con el uid de su
       dueno (comprobado con el workflow odoo_auth_check, 14-dic-2026). execute_kw
       valida que la key pertenezca a ESE uid, asi que no da mas acceso que la key
       misma; ademas se verifica que el login de ese uid sea ODOO_LOGIN.
    """
    try:
        uid = common.authenticate(DB, LOGIN, API_KEY, {})
    except Exception as exc:  # noqa: BLE001
        print(f"authenticate() fallo: {type(exc).__name__}: {str(exc)[:200]}")
        uid = False
    if uid:
        return uid, "authenticate"
    if not UID_FALLBACK.isdigit():
        return None, "authenticate() rechazo la key y no hay ODOO_UID para el respaldo"
    uid = int(UID_FALLBACK)
    try:
        rec = models.execute_kw(
            DB, uid, API_KEY, "res.users", "read", [[uid]], {"fields": ["login"]}
        )
    except Exception as exc:  # noqa: BLE001
        if odoo_no_disponible(exc):
            return None, f"Odoo no esta disponible ({type(exc).__name__}: {str(exc)[:120]})"
        return None, f"la API key no es valida para el uid {uid} ({type(exc).__name__})"
    if not rec or (rec[0].get("login") or "").strip().lower() != LOGIN.lower():
        return None, f"el uid {uid} no corresponde a ODOO_LOGIN"
    return uid, f"API key + uid {uid} (authenticate() la rechazo)"


def cambia_plan(resumen):
    """True si la linea de suscripcion cambia el plan del contrato (y su precio)."""
    m = re.search(r"Plan actual='([^']*)' -> Nuevo='([^']*)'", resumen or "")
    return bool(m) and m.group(1) != m.group(2)


# Pedidos BO de suscripcion: su linea solo guarda la referencia del pedido (codigo y prendas)
# para que el importador de arriendos arme y calce las ordenes; no crea ni cambia ordenes de
# alquiler. Se aplican siempre, tambien los pedidos nuevos y los que traen alertas de stock o
# del plan (las alertas quedan a la vista en el lote). Los pedidos BTL, que si crean ordenes,
# siguen la regla general (16-dic-2026).
MARCA_REFERENCIA_PEDIDO = "guardado como referencia"


def es_referencia_pedido(entidad, linea):
    """True si la linea del lote de pedidos solo guarda la referencia del pedido BO."""
    return entidad == "orders" and MARCA_REFERENCIA_PEDIDO in (linea.get("changes_summary") or "")


def aprobar_referencias_pedidos(call, batch_id):
    """Aprueba las referencias de pedidos que la validacion dejo pendientes por alertas.
    Las lineas con error no se tocan. Devuelve cuantas aprobo."""
    pendientes = call("oulalab.bo.staging.line", "search_read",
                      [["batch_id", "=", batch_id], ["review_decision", "=", "pending"]],
                      fields=["id", "projected_action", "changes_summary", "validation_status"])
    ids = [l["id"] for l in pendientes
           if es_referencia_pedido("orders", l) and l.get("validation_status") != "error"]
    if ids:
        call("oulalab.bo.staging.line", "write", ids, {"review_decision": "approved"})
    return len(ids)


def aplicar_solo_actualizaciones(call, batch_id, entidad):
    """Aplica las actualizaciones limpias del lote; deja en revision las altas.

    La validacion del lote ya aprueba las lineas limpias (sin alertas). Aqui se
    devuelven a 'pendiente' las que crearian registros nuevos (salvo en ALTAS_SOLAS) y, en
    suscripciones, las que cambian el plan; el resto (actualizaciones y omisiones sin
    alerta) se aplica. En pedidos, las referencias (codigo y prendas del pedido BO) se
    aplican siempre. Devuelve (aplicadas, retenidas).
    """
    if entidad == "orders":
        aprobar_referencias_pedidos(call, batch_id)
    lineas = call("oulalab.bo.staging.line", "search_read",
                  [["batch_id", "=", batch_id], ["review_decision", "=", "approved"]],
                  fields=["id", "projected_action", "changes_summary"])
    retener = [
        l["id"] for l in lineas
        if (l["projected_action"] == "created" and entidad not in ALTAS_SOLAS
            and not es_referencia_pedido(entidad, l))
        or (entidad == "subscriptions" and cambia_plan(l.get("changes_summary")))
    ]
    if retener:
        call("oulalab.bo.staging.line", "write", retener, {"review_decision": "pending"})
    aplicar = len(lineas) - len(retener)
    if aplicar:
        call("oulalab.bo.staging.batch", "action_apply_approved_lines", [batch_id])
    return aplicar, len(retener)


def descartar_lotes_reemplazados(call, nuevos):
    """Descarta los lotes abiertos anteriores de cada tipo que trae un lote nuevo.

    El export de BO es una foto completa del dia, asi que el lote nuevo de un tipo
    reemplaza a los anteriores del mismo tipo que nadie aplico. De cada lote viejo
    se descartan las lineas pendientes; las aplicadas no se tocan y las aprobadas a
    mano que aun no se aplican se conservan (16-dic-2026: con cargas varias veces al
    dia, alguien puede estar revisando el lote anterior; aplicarlas despues no
    duplica nada, porque cada importador busca el registro por su ID de BO). El
    lote queda 'discarded' solo si no tenia lineas aplicadas ni aprobadas; si
    tenia, conserva su estado.

    Se usan write/search por RPC (devuelven valores transmisibles) en vez de
    action_discard_batch, que devuelve None y por XML-RPC fallaria con
    "cannot marshal None".
    Devuelve la lista 'tipo(id)' de los lotes tocados.
    """
    ultimo = {}
    for b in nuevos:
        ultimo[b["entity_type"]] = max(ultimo.get(b["entity_type"], 0), b["id"])
    if not ultimo:
        return []
    viejos = call("oulalab.bo.staging.batch", "search_read",
                  [["entity_type", "in", sorted(ultimo)], ["state", "in", OPEN_STATES]],
                  fields=["id", "entity_type", "state"])
    hechos = []
    for b in sorted(viejos, key=lambda x: x["id"]):
        if b["id"] >= ultimo[b["entity_type"]]:
            continue  # es el lote nuevo (o uno posterior): no se toca
        abiertas = call("oulalab.bo.staging.line", "search",
                        [["batch_id", "=", b["id"]], ["review_decision", "=", "pending"]])
        if abiertas:
            call("oulalab.bo.staging.line", "write", abiertas, {"review_decision": "discarded"})
        conservadas = call("oulalab.bo.staging.line", "search_count",
                           [["batch_id", "=", b["id"]], ["review_decision", "in", ["applied", "approved"]]])
        if not conservadas:
            call("oulalab.bo.staging.batch", "write", [b["id"]], {"state": "discarded"})
        hechos.append(f"{b['entity_type']}({b['id']})")
    return hechos


def main():
    common = xmlrpc.client.ServerProxy(f"{URL}/xmlrpc/2/common")
    models = xmlrpc.client.ServerProxy(f"{URL}/xmlrpc/2/object")
    if not esperar_odoo(common):
        minutos = ODOO_ESPERA_INTENTOS * ODOO_ESPERA_SEGUNDOS // 60
        print(f"ERROR: Odoo no respondio en {minutos} min (reinicio o caida). Relanza el sync.")
        sys.exit(1)
    uid, how = resolve_uid(common, models)
    if not uid:
        print(f"ERROR: autenticacion con Odoo fallida: {how}.")
        sys.exit(1)
    print(f"Autenticado en Odoo via {how}.")

    def call(model, method, *args, **kw):
        return models.execute_kw(DB, uid, API_KEY, model, method, list(args), kw)

    try:
        # 1. Juntar los CSVs del dia (excluyendo los contables) y subirlos como adjuntos.
        files = sorted(glob.glob(os.path.join(EXPORT_DIR, "*.csv")))
        files = [
            f for f in files
            if not any(tok in os.path.basename(f).lower() for tok in SKIP_TOKENS)
        ]
        if not CARGA_CATALOGO:
            catalogo = [f for f in files if es_catalogo(f)]
            if catalogo:
                files = [f for f in files if not es_catalogo(f)]
                print(f"Catalogo de BO: {len(catalogo)} archivo(s) que este sync no carga en Odoo "
                      f"(van solo a la plataforma interna).")
        if not files:
            print(f"No hay CSVs para importar en {EXPORT_DIR}/ (nada que hacer).")
            return
        att_ids = []
        for f in files:
            with open(f, "rb") as fh:
                data = base64.b64encode(fh.read()).decode()
            att_ids.append(call("ir.attachment", "create", {
                "name": os.path.basename(f),
                "datas": data,
                "mimetype": "text/csv",
            }))
        print(f"Adjuntos subidos: {len(att_ids)} ({', '.join(os.path.basename(f) for f in files)})")

        # 2. Correr el asistente de sincronizacion diaria (modo revision -> crea lotes).
        wiz = call("oulalab.bo.daily.sync.wizard", "create", {
            "attachment_ids": [(6, 0, att_ids)],
            "execution_mode": "review",
        })
        action = call("oulalab.bo.daily.sync.wizard", "action_run_daily_sync", [wiz])
        batch_ids = []
        if isinstance(action, dict):
            for clause in (action.get("domain") or []):
                if isinstance(clause, (list, tuple)) and len(clause) == 3 \
                        and clause[0] == "id" and clause[1] == "in":
                    batch_ids = list(clause[2])
        print(f"Lotes creados: {batch_ids or '(ninguno)'}")

        if not batch_ids:
            print("Sin lotes nuevos: nada que aplicar. Listo.")
            return

        # 3. Aprobar y aplicar en el MISMO orden de creacion (= orden de prioridad del
        #    asistente: ... customers(9) ... mp_preapproval(12), subscriptions(13),
        #    payments(14) ...). El id creciente preserva ese orden y respeta las
        #    dependencias (partner antes que suscripcion; preapproval antes que subscripcion).
        # 'fields' va como OPCION (kwarg), no como dato posicional: pasado como dict
        # posicional, Odoo 19 lo toma como lista de campos -> "Invalid field 'fields'".
        batches = call("oulalab.bo.staging.batch", "read", batch_ids,
                       fields=["id", "entity_type"])
        batches.sort(key=lambda b: b["id"])
        if APPLY == "none":
            print("Modo 'none': los lotes nuevos quedan en la bandeja de revision.")
        else:
            applied, partial, held, failed = [], [], [], []
            for b in batches:
                ent = b["entity_type"]
                try:
                    if APPLY == "safe" and ent in UPDATE_ONLY_ENTITIES:
                        n_ok, n_held = aplicar_solo_actualizaciones(call, b["id"], ent)
                        partial.append(f"{ent}({b['id']}): {n_ok} "
                                       f"{'lineas' if ent in ALTAS_SOLAS else 'actualizaciones'} aplicadas, "
                                       f"{n_held} altas/cambios de plan en revision")
                        continue
                    if APPLY == "safe" and ent not in SAFE_ENTITIES:
                        held.append(f"{ent}({b['id']})")
                        continue
                    # Solo las lineas limpias (sin alertas): lo que tiene alerta queda en revision.
                    call("oulalab.bo.staging.batch", "action_approve_only_clean_ok", [b["id"]])
                    aprobadas = call("oulalab.bo.staging.line", "search_count",
                                     [["batch_id", "=", b["id"]], ["review_decision", "=", "approved"]])
                    if aprobadas:
                        call("oulalab.bo.staging.batch", "action_apply_approved_lines", [b["id"]])
                    applied.append(f"{ent}({b['id']})")
                except Exception as exc:  # noqa: BLE001  (un lote con error no frena a los demas)
                    failed.append(f"{ent}({b['id']}): {type(exc).__name__}: {str(exc)[:160]}")
            print(f"Aplicados: {', '.join(applied) or '(ninguno)'}")
            for linea in partial:
                print(f"Solo actualizaciones: {linea}")
            if held:
                print(f"En revision manual: {', '.join(held)}")
            for linea in failed:
                print(f"ERROR al aplicar {linea}")

            # 3b. Malla del plan por boletas (gaps y ciclos de las ordenes): corre segun el parametro
            #     oulalab_bo_sync.plan_grid_mode de Odoo ("off" no hace nada). Un error no frena la carga.
            try:
                malla = call("oulalab.bo.plan.grid", "cron_plan_grid")
                print(f"Malla del plan: {malla}")
            except Exception as exc:  # noqa: BLE001
                print(f"Aviso: la malla del plan no corrio: {type(exc).__name__}: {str(exc)[:200]}")

        # 4. Los lotes abiertos de dias anteriores del mismo tipo quedan reemplazados.
        if SUPERSEDE:
            try:
                reemplazados = descartar_lotes_reemplazados(call, batches)
                print(f"Lotes anteriores descartados por reemplazo: {', '.join(reemplazados) or '(ninguno)'}")
            except Exception as exc:  # noqa: BLE001
                print(f"Aviso: no se pudieron descartar los lotes anteriores: "
                      f"{type(exc).__name__}: {str(exc)[:200]}")
    finally:
        # 5. Cartola y settlement de Mercado Pago (despues de BO: el settlement reconoce los
        #    cobros por la referencia de pago que el sync de BO estampa en las boletas).
        if CARGA_MP:
            cargar_mercado_pago(call)
        # 6. Centralizacion de BUK, si el robot bajo un mes nuevo.
        if CARGA_BUK:
            cargar_buk(call, uid)
    print("Listo.")


if __name__ == "__main__":
    main()
