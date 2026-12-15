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
                    safe -> aplicar solo entidades de bajo riesgo; las
                            financieras (inventario, suscripciones, pagos,
                            pedidos, arriendos) quedan en revision manual
                    none -> solo crear los lotes en la bandeja de revision
  BO_EXPORT_DIR   Carpeta de los CSVs (default: bo_exports)

Nota: usa XML-RPC (/xmlrpc/2), soportado en Odoo 19 (deprecado; migrar al API
json-2 antes de Odoo 22). La API key va como password en execute_kw.
"""
import base64
import glob
import os
import sys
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
# CSVs que NO van por este sync (contabilidad: se importan en oulalab_buk_sii_import).
SKIP_TOKENS = ("settlement", "rcv_", "mp_tax", "sii_")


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
        return None, f"la API key no es valida para el uid {uid} ({type(exc).__name__})"
    if not rec or (rec[0].get("login") or "").strip().lower() != LOGIN.lower():
        return None, f"el uid {uid} no corresponde a ODOO_LOGIN"
    return uid, f"API key + uid {uid} (authenticate() la rechazo)"


def main():
    common = xmlrpc.client.ServerProxy(f"{URL}/xmlrpc/2/common")
    models = xmlrpc.client.ServerProxy(f"{URL}/xmlrpc/2/object")
    uid, how = resolve_uid(common, models)
    if not uid:
        print(f"ERROR: autenticacion con Odoo fallida: {how}.")
        sys.exit(1)
    print(f"Autenticado en Odoo via {how}.")

    def call(model, method, *args, **kw):
        return models.execute_kw(DB, uid, API_KEY, model, method, list(args), kw)

    # 1. Juntar los CSVs del dia (excluyendo los contables) y subirlos como adjuntos.
    files = sorted(glob.glob(os.path.join(EXPORT_DIR, "*.csv")))
    files = [
        f for f in files
        if not any(tok in os.path.basename(f).lower() for tok in SKIP_TOKENS)
    ]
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

    if APPLY == "none" or not batch_ids:
        print("Modo 'none' (o sin lotes): quedan en la bandeja de revision. Listo.")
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
    applied, held = [], []
    for b in batches:
        ent = b["entity_type"]
        if APPLY == "safe" and ent not in SAFE_ENTITIES:
            held.append(f"{ent}({b['id']})")
            continue
        # Solo las lineas limpias (sin alertas): lo que tiene alerta queda en revision.
        call("oulalab.bo.staging.batch", "action_approve_only_clean_ok", [b["id"]])
        call("oulalab.bo.staging.batch", "action_apply_approved_lines", [b["id"]])
        applied.append(f"{ent}({b['id']})")
    print(f"Aplicados: {', '.join(applied) or '(ninguno)'}")
    if held:
        print(f"En revision manual: {', '.join(held)}")
    print("Listo.")


if __name__ == "__main__":
    main()
