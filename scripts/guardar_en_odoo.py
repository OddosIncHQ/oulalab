#!/usr/bin/env python3
"""Guarda en Odoo, en la app Documentos, las copias de los archivos del sync diario.

Antes quedaban como artefactos de GitHub. El repo es público, así que cualquier persona con
cuenta de GitHub podía bajarlos durante 7 días. Ahora van a una carpeta privada de Odoo:

- sync-bo-<fecha>.zip: los CSV operativos de BackOffice (corrida completa).
- contabilidad-<fecha>.zip: settlement y cartola de Mercado Pago y RCV del SII (completa).
  Es el ZIP que se sube a mano en la Carga Diaria Contable.
- capturas-<fecha>.zip: capturas de error de los robots de BO y SII (cualquier corrida, si hay).

La carpeta 'Sync diario' queda en la unidad del dueño de la API key, sin acceso para el resto
de usuarios internos ni por enlace. Los archivos de más de 7 días van a la papelera de
Documentos, que Odoo vacía sola. El script solo imprime nombres y tamaños, nunca contenido.
Un error no frena el sync.
"""
import base64
import datetime
import fnmatch
import io
import os
import pathlib
import socket
import sys
import time
import xmlrpc.client
import zipfile
from zoneinfo import ZoneInfo

CARPETA = os.environ.get("ODOO_CARPETA_SYNC", "Sync diario")
DIAS = int(os.environ.get("ODOO_DIAS_SYNC", "7"))
MODO = os.environ.get("MODO", "completa").strip().lower()
EXPORTS = pathlib.Path(os.environ.get("BO_EXPORT_DIR", "bo_exports"))
CONTABILIDAD = pathlib.Path("contabilidad")
CAPTURAS = pathlib.Path("bo_debug")
PREFIJOS = ("sync-bo-", "contabilidad-", "capturas-")
# Los CSV contables no van en el ZIP de BO (los mismos que excluía el artefacto).
FUERA_DE_BO = ("settlement*", "release*", "rcv_*", "*sii_*", "*mp_tax*")

sys.stdout.reconfigure(line_buffering=True)


def log(msg):
    print(f"[Odoo Documentos] {msg}")


def conectar():
    """call(modelo, metodo, *args, **kw) y uid, o (None, None) si no se puede."""
    url = os.environ.get("ODOO_URL", "").strip().rstrip("/")
    db = os.environ.get("ODOO_DB", "").strip()
    login = os.environ.get("ODOO_LOGIN", "").strip()
    key = os.environ.get("ODOO_API_KEY", "").strip()
    respaldo = os.environ.get("ODOO_UID", "").strip()
    if not all((url, db, login, key)):
        log("Sin credenciales de Odoo: no guardo copias.")
        return None, None
    common = xmlrpc.client.ServerProxy(f"{url}/xmlrpc/2/common")
    models = xmlrpc.client.ServerProxy(f"{url}/xmlrpc/2/object")
    for intento in range(1, 9):  # Odoo.sh se reinicia unos minutos con cada merge
        try:
            common.version()
            break
        except (xmlrpc.client.ProtocolError, ConnectionError, socket.timeout, OSError) as exc:
            log(f"Odoo no responde ({type(exc).__name__}); reintento {intento}/8 en 45 s...")
            time.sleep(45)
    else:
        log("Odoo no respondió: no guardo copias.")
        return None, None
    try:
        uid = common.authenticate(db, login, key, {})
    except Exception:  # noqa: BLE001
        uid = False
    if not uid and respaldo.isdigit():
        # Igual que import_to_odoo.py: authenticate() rechaza la API key aunque execute_kw la
        # acepta con el uid de su dueño; se verifica que ese uid sea ODOO_LOGIN.
        try:
            rec = models.execute_kw(db, int(respaldo), key, "res.users", "read",
                                    [[int(respaldo)]], {"fields": ["login"]})
            if rec and (rec[0].get("login") or "").strip().lower() == login.lower():
                uid = int(respaldo)
        except Exception:  # noqa: BLE001
            uid = False
    if not uid:
        log("Odoo rechazó la autenticación: no guardo copias.")
        return None, None

    def call(model, method, *args, **kw):
        return models.execute_kw(db, uid, key, model, method, list(args), kw)

    return call, uid


def comprimir(archivos):
    """ZIP en memoria con los archivos (cada uno por su nombre)."""
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as zf:
        for archivo in archivos:
            zf.write(archivo, arcname=archivo.name)
    return salida.getvalue()


def paquetes(sello):
    """[(nombre, bytes)] de lo que hay que guardar en esta corrida."""
    out = []
    if MODO == "completa":
        bo = sorted(
            f for f in list(EXPORTS.glob("*.csv")) + list(EXPORTS.glob("*.csv.gz"))
            if not any(fnmatch.fnmatch(f.name.lower(), p) for p in FUERA_DE_BO))
        if bo:
            out.append((f"sync-bo-{sello}.zip", comprimir(bo)))
        conta = sorted(f for f in CONTABILIDAD.glob("*") if f.is_file()) if CONTABILIDAD.is_dir() else []
        if conta:
            out.append((f"contabilidad-{sello}.zip", comprimir(conta)))
    capturas = sorted(CAPTURAS.glob("*.png")) if CAPTURAS.is_dir() else []
    if capturas:
        out.append((f"capturas-{sello}.zip", comprimir(capturas)))
    return out


def carpeta(call, uid):
    """Id de la carpeta privada del sync en la unidad del dueño de la API key."""
    dominio = [("type", "=", "folder"), ("name", "=", CARPETA), ("owner_id", "=", uid),
               ("folder_id", "=", False)]
    hallada = call("documents.document", "search", dominio, limit=1)
    if hallada:
        return hallada[0]
    log(f"Creo la carpeta privada «{CARPETA}».")
    return call("documents.document", "create", {
        "name": CARPETA, "type": "folder", "owner_id": uid, "folder_id": False,
        "access_internal": "none", "access_via_link": "none",
    })


def a_la_papelera(call, carpeta_id):
    """Manda a la papelera de Documentos las copias del sync de más de DIAS días."""
    limite = (datetime.datetime.now(datetime.timezone.utc)
              - datetime.timedelta(days=DIAS)).strftime("%Y-%m-%d %H:%M:%S")
    viejos = call("documents.document", "search_read",
                  [("folder_id", "=", carpeta_id), ("type", "=", "binary"),
                   ("create_date", "<", limite)], fields=["name"])
    ids = [d["id"] for d in viejos if str(d.get("name") or "").startswith(PREFIJOS)]
    if ids:
        call("documents.document", "write", ids, {"active": False})
        log(f"{len(ids)} copia(s) de más de {DIAS} días a la papelera de Documentos.")


def main():
    sello = datetime.datetime.now(ZoneInfo("America/Santiago")).strftime("%Y-%m-%d-%H%M")
    run = os.environ.get("GITHUB_RUN_ID", "").strip()
    if run:
        sello += f"-r{run}"
    lista = paquetes(sello)
    if not lista:
        log("No hay archivos que guardar en esta corrida.")
        return
    call, uid = conectar()
    if not call:
        return
    try:
        carpeta_id = carpeta(call, uid)
        for nombre, datos in lista:
            call("documents.document", "create", {
                "name": nombre, "datas": base64.b64encode(datos).decode(), "folder_id": carpeta_id,
                "owner_id": uid, "access_internal": "none", "access_via_link": "none",
            })
            log(f"Guardado {nombre} ({len(datos) // 1024 + 1} KB) en «{CARPETA}».")
        a_la_papelera(call, carpeta_id)
    except Exception as exc:  # noqa: BLE001
        # Sin el texto del error: podría traer datos. El sync sigue.
        log(f"No pude guardar las copias en Documentos ({type(exc).__name__}).")


if __name__ == "__main__":
    main()
