#!/usr/bin/env python3
"""Alertas del sync: cruza los CSV del dia (BO + Mercado Pago) y deja un ticket por hallazgo
en Odoo, en el equipo de Helpdesk «Alertas sync».

Solo LEE los archivos que la corrida ya bajo en bo_exports/ (export de BO y preapproval de
Mercado Pago) y, en Odoo, los contratos del plan: no consulta ni modifica el BO ni los
contratos. Reemplaza, con datos, los avisos que BO manda por correo a operador@ o a Mailpit
(donde nadie los ve).

Hallazgos (un ticket por cada uno, identificado por su clave):
  Suscripciones (subscriptions + payments + mp_preapproval [+ customers]). Se cruza por
  clienta: BO crea un ciclo por mes y un ciclo «cancelled» no prueba la baja.
    sub-inactiva-mp-cobra   cancelada o pausada en BO, pero MP sigue autorizado a cobrar
    sub-activa-mp-no-cobra  activa en BO, pero en MP la suscripcion esta cancelada o pausada
    sub-activa-sin-mp       activa en BO, pagada por MP, sin suscripcion de MP vinculada
    mp-duplicada            dos o mas suscripciones autorizadas en MP para la misma clienta
    sub-ciclo-vencido       activa en BO con el ciclo vencido hace 7+ dias
  Cobros (payments):
    pago-rechazado          cobro fallido sin un pago exitoso posterior
  Arriendos (rentals + orders [+ return-orders]):
    arriendo-sin-pedido     arriendo activo que ningun pedido tiene como «Arriendo vinculado»
                            (el chequeo de integridad de BO que hoy llega a Mailpit)
    vinculo-conflicto       pedido con el vinculo pedido-arriendo en «conflict»
    arriendo-vencido        devolucion estimada hace 7+ dias (u «overdue» en BO), sin recibir
    devolucion-sin-cerrar   devolucion recibida, pero el arriendo sigue abierto en BO
  Contratos (contratos OULAPLAN de Odoo, cruzados con subscriptions + payments +
  mp_preapproval). El sync no cierra, no pausa ni reabre contratos: estos tickets lo avisan.
    contrato-baja-pendiente cancelada o pausada en BO, y su contrato sigue vigente en Odoo
                            (sin fecha de termino)
    contrato-sin-vigente    activa en BO y con cobro autorizado en MP, sin contrato vigente
                            en Odoo (Odoo no genera sus boletas)
    contrato-renovacion-atrasada  contrato vigente con la proxima factura vencida hace 7+
                            dias: Odoo lo cierra solo al cumplir el «Cierre automatico» del plan

Tickets: equipo privado «Alertas sync» (lo crea la primera corrida), sin alias, sin contacto
y con etapas sin plantilla de correo: a una clienta nunca le llega nada. Si un hallazgo ya
tiene ticket abierto no se repite; si deja de aparecer, el ticket pasa solo a «Resuelta».
Un ticket en «Descartada» (o archivado) no se vuelve a abrir por el mismo hallazgo: es para
lo que no es un problema (p. ej. una clienta con acuerdo especial). Archivar el equipo
apaga las alertas sin tocar el codigo.

El log de GitHub es publico: solo imprime conteos por tipo, nunca nombres, correos ni IDs.

Variables: ODOO_URL, ODOO_DB, ODOO_LOGIN, ODOO_API_KEY, ODOO_UID (las mismas del sync).
  ALERTAS_DRY_RUN=1      solo calcula y muestra los conteos (no se conecta a Odoo, asi
                         que no revisa los contratos).
  ALERTAS_ACTIVIDADES=0  no agenda una actividad «Revisar alerta» por ticket nuevo.
  BO_EXPORT_DIR          carpeta de los CSV (default: bo_exports).
"""
import csv
import glob
import html
import os
import re
import socket
import sys
import time
import unicodedata
import xmlrpc.client
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("America/Santiago")
except Exception:  # noqa: BLE001  (sin tzdata: hora de verano de Chile)
    TZ = timezone(timedelta(hours=-3))

sys.stdout.reconfigure(line_buffering=True)

EXPORT_DIR = os.environ.get("BO_EXPORT_DIR", "bo_exports")
SI = ("1", "true", "si", "sí", "yes")
DRY_RUN = os.environ.get("ALERTAS_DRY_RUN", "").strip().lower() in SI
ACTIVIDADES = os.environ.get("ALERTAS_ACTIVIDADES", "1").strip().lower() in SI

EQUIPO = "Alertas sync"
ETAPA_RESUELTA = "Resuelta"
ETAPA_DESCARTADA = "Descartada"
ETAPAS = [  # (nombre, secuencia, plegada, descripcion)
    ("Abierta", 1, False, "Hallazgo nuevo del sync."),
    ("En revisión", 2, False, "Alguien lo está revisando."),
    (ETAPA_RESUELTA, 10, True,
     "Arreglado. El sync también deja aquí los que dejan de aparecer. Si vuelve a pasar, "
     "abre un ticket nuevo."),
    (ETAPA_DESCARTADA, 11, True,
     "No es un problema: el sync no vuelve a avisar por el mismo hallazgo."),
]

PAGO_VENTANA_DIAS = 35     # cobros fallidos mas antiguos no abren ticket nuevo
GRACIA_DIAS = 7            # devolucion o ciclo vencido hace al menos esto
CALCE_DIAS = 2             # suscripcion de MP creada a +-2 dias del pago por checkout
MIN_FILAS = 20             # un export con menos filas se trata como incompleto
MAX_NUEVAS = 40            # mas tickets nuevos que esto en una corrida = datos raros

GRUPOS = {
    "Suscripciones": ("sub-inactiva-mp-cobra", "sub-activa-mp-no-cobra", "sub-activa-sin-mp",
                      "mp-duplicada", "sub-ciclo-vencido"),
    "Cobros": ("pago-rechazado",),
    "Arriendos": ("arriendo-sin-pedido", "vinculo-conflicto", "arriendo-vencido",
                  "devolucion-sin-cerrar"),
    "Contratos": ("contrato-baja-pendiente", "contrato-sin-vigente",
                  "contrato-renovacion-atrasada"),
}
ETIQUETAS = {
    "Suscripciones": "Alerta · Suscripción",
    "Cobros": "Alerta · Cobro",
    "Arriendos": "Alerta · Arriendo",
    "Contratos": "Alerta · Contrato",
}
GRUPO_DE = {tipo: grupo for grupo, tipos in GRUPOS.items() for tipo in tipos}

RANGO_BO = {"active": 4, "trial": 3, "paused": 2, "cancelled": 1}
ESTADO_BO = {"active": "activa", "trial": "en prueba", "paused": "pausada",
             "cancelled": "cancelada"}
ESTADO_MP = {"authorized": "autorizada", "paused": "pausada", "cancelled": "cancelada",
             "pending": "pendiente"}
ESTADO_ODOO = {"3_progress": "vigente", "4_paused": "pausado", "5_renewed": "renovado",
               "6_churn": "cerrado"}
CLAVE_RE = re.compile(r"Clave de alerta:\s*([A-Za-z0-9][A-Za-z0-9:_.\-]*)")


@dataclass
class Alerta:
    tipo: str
    clave: str
    titulo: str
    que_pasa: str
    que_hacer: str
    datos: list = field(default_factory=list)  # [(etiqueta, valor)]
    prioridad: str = "1"   # 0 baja, 1 media, 2 alta, 3 urgente
    crear: bool = True     # False: sigue vigente, pero no amerita un ticket nuevo


# --------------------------------------------------------------------------- utilidades

def norm(texto):
    """Minusculas, sin tildes ni espacios repetidos (para cruzar nombres y columnas)."""
    t = unicodedata.normalize("NFKD", (texto or "").strip().lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return " ".join(t.replace("–", "-").replace("—", "-").split())


def slug(texto):
    return re.sub(r"[^a-z0-9]+", "-", norm(texto)).strip("-")[:60] or "sin-nombre"


def es_prueba(texto):
    return bool(re.search(r"\b(prueba|test|demo)\b", norm(texto)))


def fecha(valor):
    """Fecha ISO de BO o MP -> datetime con zona, o None."""
    v = (valor or "").strip()
    if not v:
        return None
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def dia(d):
    return d.astimezone(TZ).strftime("%d-%m-%Y") if d else "sin fecha"


def monto(valor):
    v = (valor or "").strip()
    try:
        return float(v)
    except ValueError:
        digitos = re.sub(r"[^\d]", "", v)
        return float(digitos) if digitos else 0.0


def pesos(valor):
    return "$" + f"{monto(valor):,.0f}".replace(",", ".")


def leer_csv(prefijo):
    """Filas del CSV mas reciente '<prefijo>-*.csv' (columnas normalizadas), o None."""
    archivos = sorted(glob.glob(os.path.join(EXPORT_DIR, f"{prefijo}-*.csv")))
    if not archivos:
        return None
    with open(archivos[-1], encoding="utf-8-sig", newline="") as fh:
        muestra = fh.read(4096)
        fh.seek(0)
        sep = ";" if muestra.count(";") > muestra.count(",") else ","
        return [
            {norm(k): (v or "").strip() for k, v in fila.items()
             if k is not None and isinstance(v, (str, type(None)))}
            for fila in csv.DictReader(fh, delimiter=sep)
        ]


def completo(filas):
    return filas is not None and len(filas) >= MIN_FILAS


# ----------------------------------------------------------------------- suscripciones

def resumen_mp(preaps):
    estados = {p.get("status") for p in preaps}
    for estado in ("authorized", "paused", "cancelled", "pending"):
        if estado in estados:
            return estado
    return None


def _cobros_checkout(pagos):
    """(fecha, monto) de los pagos exitosos por checkout de una clienta."""
    salida = []
    for p in pagos:
        if p.get("estado") == "paid" and p.get("referencia", "").startswith("checkout:"):
            salida.append((fecha(p.get("fecha de pago")) or fecha(p.get("fecha de alta")),
                           monto(p.get("monto (clp)"))))
    return salida


def estado_bo(rows):
    """Estado de la clienta en BO: el mejor de sus ciclos (activa > en prueba > pausada >
    cancelada). BO crea un ciclo por mes y un ciclo «cancelled» no prueba la baja."""
    return max((r.get("estado", "") for r in rows), key=lambda e: RANGO_BO.get(e, 0))


def vincular_clientas(subs, pagos, preaps, clientes):
    """Ciclos de BO, pagos, correos y suscripciones de Mercado Pago de cada clienta (por su
    nombre normalizado). Devuelve (filas, pagos_de, vinculadas, calzadas, correos)."""
    por_ref, por_correo, por_id = defaultdict(list), defaultdict(list), {}
    for m in preaps:
        if m.get("external_reference"):
            por_ref[m["external_reference"]].append(m)
        if m.get("payer_email"):
            por_correo[m["payer_email"].lower()].append(m)
        if m.get("id"):
            por_id[m["id"]] = m
    correos = defaultdict(set)
    for c in clientes or []:
        if c.get("email"):
            correos[norm(f"{c.get('nombre', '')} {c.get('apellido', '')}")].add(c["email"].lower())
    filas = defaultdict(list)
    for s in subs:
        filas[norm(s.get("cliente"))].append(s)
    pagos_de = defaultdict(list)
    for p in pagos:
        pagos_de[norm(p.get("cliente"))].append(p)

    # 1. Suscripciones de MP de cada clienta: por ID de suscripcion de BO (= referencia
    #    externa en MP), por las referencias de sus pagos (mp-recurring:<ref o id de MP>:...,
    #    checkout:<ref>:...) y por su correo.
    vinculadas = {}
    for cli, rows in filas.items():
        claves = {r.get("id") for r in rows if r.get("id")}
        for p in pagos_de.get(cli, []):
            partes = p.get("referencia", "").split(":")
            if partes[0] in ("mp-recurring", "checkout") and len(partes) > 1 and partes[1]:
                claves.add(partes[1])
        recs = {}
        for k in claves:
            for m in por_ref.get(k, []):
                if m.get("id"):
                    recs[m["id"]] = m
            if k in por_id:
                recs[k] = por_id[k]
        for correo in correos.get(cli, ()):
            for m in por_correo.get(correo, []):
                if m.get("id"):
                    recs[m["id"]] = m
        vinculadas[cli] = recs

    # 2. Una suscripcion autorizada en MP sin vinculo se asigna a la clienta activa cuyo
    #    pago por checkout calza en monto y fecha (+-2 dias): la mas cercana, si le saca 12 h
    #    a la siguiente, y solo si ninguna otra clienta la eligio. Sirve solo para no
    #    avisar «sin MP» de mas.
    usadas = {mid for recs in vinculadas.values() for mid in recs}
    sueltas = {m["id"]: m for m in preaps if m.get("id") and m["id"] not in usadas
               and m.get("status") == "authorized" and not es_prueba(m.get("reason"))}
    elegida = {}
    for cli, rows in filas.items():
        if estado_bo(rows) not in ("active", "trial"):
            continue
        if any(m.get("status") == "authorized" for m in vinculadas[cli].values()):
            continue
        cobros = [(f, v) for f, v in _cobros_checkout(pagos_de.get(cli, [])) if f and v]
        candidatas = []
        for mid, m in sueltas.items():
            creada, valor = fecha(m.get("date_created")), monto(m.get("transaction_amount"))
            difs = [abs((creada - f).total_seconds()) for f, v in cobros
                    if creada and abs(v - valor) < 1]
            if difs and min(difs) <= CALCE_DIAS * 86400:
                candidatas.append((min(difs), mid))
        candidatas.sort()
        if candidatas and (len(candidatas) == 1 or candidatas[0][0] + 43200 < candidatas[1][0]):
            elegida[cli] = candidatas[0][1]
    veces = Counter(elegida.values())
    calzadas = set()
    for cli, mid in elegida.items():
        if veces[mid] == 1:
            vinculadas[cli][mid] = sueltas[mid]
            calzadas.add(cli)
    return filas, pagos_de, vinculadas, calzadas, correos


def ficha_clienta(rows, vinculadas_cli, pagos_cli, calzada):
    """Estado de una clienta en BO y en Mercado Pago, y el detalle para sus tickets."""
    bo = estado_bo(rows)
    vigente = max(rows, key=lambda r: (RANGO_BO.get(r.get("estado"), 0),
                                       r.get("expiracion", ""), r.get("inicio", "")))
    reales = [m for m in vinculadas_cli.values() if not es_prueba(m.get("reason"))]
    mp = resumen_mp(reales)
    autorizadas = [m for m in reales if m.get("status") == "authorized"]
    pagados = sorted(
        (p for p in pagos_cli if p.get("estado") == "paid"),
        key=lambda p: p.get("fecha de pago") or p.get("fecha de alta", ""))
    ultimo = pagados[-1] if pagados else None
    expira = fecha(vigente.get("expiracion"))

    datos = [
        ("BO", f"{ESTADO_BO.get(bo, bo)} · plan {vigente.get('plan de arriendo') or '-'} · "
               f"ciclo {dia(fecha(vigente.get('inicio')))} al {dia(expira)} · "
               f"{len(rows)} ciclo(s) en BO"),
        ("Suscripción BO (ciclo vigente)", vigente.get("id") or "-"),
    ]
    # En detalle: las autorizadas y pausadas, y las 2 ultimas del resto (canceladas y
    # checkouts pendientes, que suelen ser muchas); de las demas, solo cuantas son.
    orden = sorted(reales, key=lambda m: m.get("last_modified") or m.get("date_created", ""))
    vivas = [m for m in orden if m.get("status") in ("authorized", "paused")]
    resto = [m for m in orden if m.get("status") not in ("authorized", "paused")]
    for m in vivas + resto[-2:]:
        datos.append(("Mercado Pago", f"{ESTADO_MP.get(m.get('status'), m.get('status'))} · "
                      f"{m.get('reason') or '-'} · {pesos(m.get('transaction_amount'))} · "
                      f"creada {dia(fecha(m.get('date_created')))} · "
                      f"últ. cambio {dia(fecha(m.get('last_modified')))} · {m.get('id')}"))
    if len(resto) > 2:
        otras = Counter(ESTADO_MP.get(m.get("status"), m.get("status")) for m in resto[:-2])
        datos.append(("Otras en Mercado Pago", ", ".join(
            f"{n} {estado}{'s' if n > 1 else ''}" for estado, n in otras.most_common())))
    if not reales:
        datos.append(("Mercado Pago", "sin suscripción vinculada (por ID de suscripción, "
                                      "referencia de pago ni correo)"))
    if calzada:
        datos.append(("Vínculo con MP", "por monto y fecha del primer pago (sin referencia)"))
    datos.append(("Último pago en BO", (
        f"{dia(fecha(ultimo.get('fecha de pago')) or fecha(ultimo.get('fecha de alta')))} · "
        f"{ultimo.get('metodo') or '-'} · {pesos(ultimo.get('monto (clp)'))}")
        if ultimo else "ninguno registrado"))
    return {"bo": bo, "vigente": vigente, "reales": reales, "mp": mp,
            "autorizadas": autorizadas, "ultimo": ultimo, "expira": expira, "datos": datos}


def chequear_suscripciones(subs, pagos, preaps, clientes, ahora):
    filas, pagos_de, vinculadas, calzadas, _correos = vincular_clientas(subs, pagos, preaps,
                                                                        clientes)
    alertas = []
    for cli, rows in filas.items():
        nombre = " ".join((rows[0].get("cliente") or "").split()) or "(sin nombre)"
        if es_prueba(nombre):
            continue
        ficha = ficha_clienta(rows, vinculadas[cli], pagos_de.get(cli, []), cli in calzadas)
        bo, mp, autorizadas = ficha["bo"], ficha["mp"], ficha["autorizadas"]
        ultimo, expira, datos = ficha["ultimo"], ficha["expira"], ficha["datos"]
        base = f"{slug(nombre)}"

        if len(autorizadas) >= 2 and bo in ("active", "trial"):
            alertas.append(Alerta(
                "mp-duplicada", f"mp-duplicada:{base}",
                f"Mercado Pago tiene {len(autorizadas)} suscripciones autorizadas: {nombre}",
                f"En Mercado Pago hay {len(autorizadas)} suscripciones autorizadas vinculadas a "
                f"esta clienta: puede cobrarle más de una vez al mes.",
                "Dejar autorizada solo la suscripción vigente y cancelar las demás en Mercado Pago.",
                datos, prioridad="2"))

        if bo in ("active", "trial"):
            if mp in ("cancelled", "paused"):
                alertas.append(Alerta(
                    "sub-activa-mp-no-cobra", f"sub-activa-mp-no-cobra:{base}",
                    f"{ESTADO_BO[bo].capitalize()} en BO, pero {ESTADO_MP[mp]} en Mercado Pago: "
                    f"{nombre}",
                    f"En BO la suscripción está {ESTADO_BO[bo]} (ciclo hasta el {dia(expira)}), "
                    f"pero en Mercado Pago no hay una suscripción autorizada (está {ESTADO_MP[mp]}). "
                    "Mercado Pago no le va a cobrar el próximo mes.",
                    "Confirmar con la clienta: si sigue, mandarle un link nuevo de suscripción; si "
                    "no, cancelar la suscripción en BO.",
                    datos, prioridad="2"))
            elif mp in (None, "pending") and bo == "active" and ultimo \
                    and ultimo.get("metodo") in ("mercadopago", "card"):
                alertas.append(Alerta(
                    "sub-activa-sin-mp", f"sub-activa-sin-mp:{base}",
                    f"Activa en BO sin cobro automático en Mercado Pago: {nombre}",
                    f"En BO está activa (ciclo hasta el {dia(expira)}) y su último pago fue por "
                    f"{ultimo.get('metodo')}, pero no hay una suscripción autorizada en Mercado "
                    "Pago" + (" (solo intentos pendientes)" if mp == "pending" else "") +
                    ". Al vencer el ciclo no se le cobrará solo.",
                    "Revisar en Mercado Pago si tiene suscripción. Si paga de otra forma, pasar el "
                    "ticket a «Descartada»; si no, mandarle un link de suscripción antes del "
                    "vencimiento.",
                    datos, prioridad="1"))
            # Con MP al dia, un ciclo vencido hace dias es BO que no abrio el siguiente
            # (los otros casos ya tienen su propia alerta).
            if bo == "active" and mp == "authorized" and expira \
                    and (ahora - expira).days >= GRACIA_DIAS:
                alertas.append(Alerta(
                    "sub-ciclo-vencido", f"sub-ciclo-vencido:{base}",
                    f"Activa en BO con el ciclo vencido el {dia(expira)}: {nombre}",
                    f"BO la tiene activa y Mercado Pago autorizada, pero su ciclo terminó el "
                    f"{dia(expira)} (hace {(ahora - expira).days} días) y BO no abrió uno nuevo.",
                    "Revisar si el cobro de la renovación llegó: si se pagó, abrir el ciclo nuevo "
                    "en BO; si no, gestionar el cobro.",
                    datos, prioridad="1"))
        elif bo in ("paused", "cancelled") and mp == "authorized":
            alertas.append(Alerta(
                "sub-inactiva-mp-cobra", f"sub-inactiva-mp-cobra:{base}",
                f"{ESTADO_BO[bo].capitalize()} en BO, pero Mercado Pago sigue autorizado a "
                f"cobrar: {nombre}",
                f"En BO la suscripción está {ESTADO_BO[bo]} (último ciclo hasta el "
                f"{dia(expira)}), pero en Mercado Pago {len(autorizadas)} suscripción(es) siguen "
                "autorizadas: Mercado Pago puede seguir cobrándole.",
                "Si la clienta se dio de baja, cancelar la suscripción en Mercado Pago. Si sigue, "
                "reactivarla en BO para que tenga su ciclo.",
                datos, prioridad="2"))
    return alertas




# ------------------------------------------------------------------------------ cobros

def chequear_pagos(pagos, ahora):
    """Cobros fallidos sin un pago exitoso posterior, agrupados por clienta."""
    pagados, fallidos = defaultdict(list), defaultdict(list)
    for p in pagos:
        cuando = fecha(p.get("fecha de alta")) or fecha(p.get("fecha de pago"))
        cli = norm(p.get("cliente"))
        if p.get("estado") == "paid":
            pagados[cli].append(fecha(p.get("fecha de pago")) or cuando)
        elif p.get("estado") == "failed" and cuando and not es_prueba(p.get("cliente")) \
                and not es_prueba(p.get("plan de arriendo")):
            fallidos[cli].append((cuando, p))
    alertas = []
    for cli, lista in fallidos.items():
        ultimo_pago = max((f for f in pagados.get(cli, []) if f), default=None)
        pendientes = sorted((x for x in lista if not ultimo_pago or x[0] > ultimo_pago),
                            key=lambda x: x[0])
        if not pendientes:
            continue
        cuando, p = pendientes[-1]
        nombre = " ".join((p.get("cliente") or "").split()) or "(sin nombre)"
        datos = [("Cobro fallido", f"{dia(f)} · {q.get('plan de arriendo') or '-'} · "
                                   f"{pesos(q.get('monto (clp)'))} · {q.get('metodo') or '-'} · "
                                   f"{q.get('id')}") for f, q in pendientes[-5:]]
        datos.append(("Último pago exitoso", dia(ultimo_pago) if ultimo_pago else "ninguno"))
        alertas.append(Alerta(
            "pago-rechazado", f"pago-rechazado:{slug(nombre)}",
            f"Cobro rechazado sin pago posterior: {nombre} ({pesos(p.get('monto (clp)'))})",
            f"BO registró {len(pendientes)} cobro(s) fallido(s), el último el {dia(cuando)}, y "
            "no hay un pago exitoso después.",
            "Contactar a la clienta para actualizar su medio de pago o reintentar el cobro.",
            datos, prioridad="1",
            crear=(ahora - cuando).days <= PAGO_VENTANA_DIAS))
    return alertas


# ---------------------------------------------------------------------------- arriendos

def chequear_arriendos(arriendos, pedidos, devoluciones, clientes, ahora):
    nombre_de = {}  # correo -> nombre (el export de arriendos a veces trae el cliente vacio)
    for c in clientes or []:
        completo_ = " ".join(f"{c.get('nombre', '')} {c.get('apellido', '')}".split())
        if c.get("email") and completo_:
            nombre_de[c["email"].lower()] = completo_
    for o in pedidos:
        completo_ = " ".join((o.get("nombre del cliente") or "").split())
        if o.get("email del cliente") and completo_:
            nombre_de.setdefault(o["email del cliente"].lower(), completo_)
    vinculados = defaultdict(list)
    for o in pedidos:
        if o.get("arriendo vinculado"):
            vinculados[o["arriendo vinculado"]].append(o)
    devs = defaultdict(list)
    for d in devoluciones or []:
        if d.get("arriendo"):
            devs[d["arriendo"]].append(d)

    alertas = []
    for r in arriendos:
        estado = r.get("estado")
        if estado not in ("active", "overdue"):
            continue
        nombre = (" ".join((r.get("cliente") or "").split())
                  or nombre_de.get((r.get("email") or "").lower())
                  or r.get("email") or "(sin nombre)")
        if es_prueba(nombre):
            continue
        rid = r.get("id") or ""
        dev = fecha(r.get("devolucion estimada"))
        atraso = (ahora - dev).days if dev else None
        estados_dev = [d.get("activo") for d in devs.get(rid, [])]
        datos = [
            ("Arriendo BO", f"{estado} · desde {dia(fecha(r.get('fecha del arriendo')))} · "
                            f"devolución estimada {dia(dev)} · {r.get('prendas') or '-'} prenda(s)"),
            ("ID arriendo", rid or "-"),
            ("Correo", r.get("email") or "-"),
            ("Pedido(s) vinculado(s)", ", ".join(o.get("codigo del pedido") or "?"
                                                 for o in vinculados.get(rid, [])) or "ninguno"),
            ("Orden de devolución", ", ".join(e or "?" for e in estados_dev) or "no hay"),
        ]
        if rid and rid not in vinculados:
            alertas.append(Alerta(
                "arriendo-sin-pedido", f"arriendo-sin-pedido:{rid}",
                f"Arriendo activo sin pedido vinculado: {nombre}",
                "En BO el arriendo está activo, pero ningún pedido lo tiene como «Arriendo "
                "vinculado». Es el chequeo de integridad de BO cuyo aviso hoy llega a Mailpit.",
                "Vincular en BO el pedido que corresponde a este arriendo.",
                datos, prioridad="1"))
        if any(e in ("received", "inspected") for e in estados_dev):
            alertas.append(Alerta(
                "devolucion-sin-cerrar", f"devolucion-sin-cerrar:{rid}",
                f"Devolución recibida, pero el arriendo sigue abierto en BO: {nombre}",
                "La orden de devolución ya está recibida o inspeccionada, pero el arriendo sigue "
                f"«{estado}» en BO.",
                "Cerrar el arriendo en BO (marcarlo devuelto).",
                datos, prioridad="1"))
        elif rid and (estado == "overdue" or (atraso is not None and atraso >= GRACIA_DIAS)):
            alertas.append(Alerta(
                "arriendo-vencido", f"arriendo-vencido:{rid}",
                f"Arriendo vencido sin devolución: {nombre} (debía volver el {dia(dev)})",
                f"La devolución estimada era el {dia(dev)}" +
                (f" (hace {atraso} días)" if atraso is not None and atraso > 0 else "") +
                f" y en BO el arriendo sigue «{estado}», sin devolución recibida.",
                "Coordinar el retiro con la clienta o, si las prendas ya volvieron, registrar la "
                "devolución y cerrar el arriendo en BO.",
                datos, prioridad="1"))

    for o in pedidos:
        if o.get("estado vinculo pedido-arriendo") != "conflict":
            continue
        codigo = o.get("codigo del pedido") or o.get("id interno") or ""
        if not codigo or es_prueba(o.get("nombre del cliente")):
            continue
        alertas.append(Alerta(
            "vinculo-conflicto", f"vinculo-conflicto:{slug(codigo)}",
            f"Pedido con vínculo pedido–arriendo en conflicto: {codigo}",
            "BO marca en «conflict» el vínculo entre este pedido y su arriendo.",
            "Revisar en BO cuál es el arriendo correcto del pedido y corregir el vínculo.",
            [("Pedido", f"{codigo} · {o.get('estado') or '-'} · pago {o.get('estado de pago') or '-'}"
                        f" · despacho {o.get('estado de despacho') or '-'}"),
             ("Clienta", f"{o.get('nombre del cliente') or '-'} · {o.get('email del cliente') or '-'}"),
             ("Arriendo vinculado", f"{o.get('arriendo vinculado') or '-'} · "
                                    f"{o.get('estado del arriendo vinculado') or '-'}")],
            prioridad="1"))
    return alertas


# --------------------------------------------------------------------------- contratos

def dia_odoo(valor):
    """Fecha de Odoo ('2026-12-07') -> date, o None."""
    try:
        return datetime.strptime(valor, "%Y-%m-%d").date() if valor else None
    except (TypeError, ValueError):
        return None


def texto_dia(d):
    return d.strftime("%d-%m-%Y") if d else "sin fecha"


def linea_contrato(c):
    estado = c.get("subscription_state")
    texto = (f"{c.get('name')} · {ESTADO_ODOO.get(estado, estado)} · próxima factura "
             f"{texto_dia(dia_odoo(c.get('next_invoice_date')))}")
    if c.get("end_date"):
        texto += f" · término {texto_dia(dia_odoo(c.get('end_date')))}"
    return texto


def indexar_contratos(contratos):
    """Contratos de Odoo por ID de suscripción de BO, por correo y por nombre de la clienta."""
    por_sub, por_correo, por_nombre = defaultdict(list), defaultdict(list), defaultdict(list)
    for c in contratos:
        if c.get("x_bo_subscription_id"):
            por_sub[c["x_bo_subscription_id"]].append(c)
        if c.get("email"):
            por_correo[c["email"]].append(c)
        if c.get("cliente"):
            por_nombre[norm(c["cliente"])].append(c)
    return por_sub, por_correo, por_nombre


def chequear_renovaciones(contratos, ahora):
    """Contratos vigentes cuya próxima factura venció hace GRACIA_DIAS o más: Odoo renueva el
    contrato al publicar la boleta del período, y su revisión semanal de suscripciones lo
    cierra sola al cumplirse el «Cierre automático» del plan."""
    alertas = []
    hoy = ahora.astimezone(TZ).date()
    for c in contratos:
        nombre = " ".join((c.get("cliente") or "").split()) or "(sin nombre)"
        if c.get("subscription_state") != "3_progress" or es_prueba(nombre):
            continue
        prox, fin = dia_odoo(c.get("next_invoice_date")), dia_odoo(c.get("end_date"))
        if not prox or (hoy - prox).days < GRACIA_DIAS or (fin and fin <= prox):
            continue  # al dia, o con fecha de término antes de la próxima factura
        dias = c.get("cierre_dias") or 0
        cierre = prox + timedelta(days=dias) if dias else None
        aviso = (f" Con el «Cierre automático» de su plan ({dias} días), la revisión semanal de "
                 f"suscripciones de Odoo puede cerrarlo sola desde el {texto_dia(cierre)}."
                 if cierre else "")
        alertas.append(Alerta(
            "contrato-renovacion-atrasada", f"contrato-renovacion-atrasada:{slug(c.get('name'))}",
            f"Renovación atrasada desde el {texto_dia(prox)}: {c.get('name')} · {nombre}",
            f"El contrato sigue vigente, pero su próxima factura es del {texto_dia(prox)} (hace "
            f"{(hoy - prox).days} días) y no se ha renovado: Odoo lo renueva al publicar la boleta "
            f"del período.{aviso}",
            "Si la clienta pagó, emitir y publicar la boleta del período (Boletas por emitir). Si no "
            "pagó, gestionar el cobro; si se fue, cerrar el contrato en Odoo con su fecha de "
            "término.",
            [("Contrato en Odoo", linea_contrato(c))],
            prioridad="2" if cierre and (cierre - hoy).days <= 7 else "1"))
    return alertas


def chequear_contratos(contratos, subs, pagos, preaps, clientes):
    """Contratos de Odoo que no calzan con lo que informan BO y Mercado Pago. El sync no
    cierra, no pausa ni reabre contratos: estos tickets avisan para que lo decida una persona."""
    filas, pagos_de, vinculadas, calzadas, correos = vincular_clientas(subs, pagos, preaps,
                                                                       clientes)
    por_sub, por_correo, por_nombre = indexar_contratos(contratos)
    alertas = []
    for cli, rows in filas.items():
        nombre = " ".join((rows[0].get("cliente") or "").split()) or "(sin nombre)"
        if es_prueba(nombre):
            continue
        suyos = {}
        for r in rows:
            for c in por_sub.get(r.get("id"), []):
                suyos[c["id"]] = c
            for c in por_correo.get((r.get("email") or "").lower(), []):
                suyos[c["id"]] = c
        for correo in correos.get(cli, ()):
            for c in por_correo.get(correo, []):
                suyos[c["id"]] = c
        for c in por_nombre.get(cli, []):
            suyos[c["id"]] = c
        if not suyos:
            continue  # sin contrato en Odoo: no hay nada que cerrar ni reabrir
        ficha = ficha_clienta(rows, vinculadas[cli], pagos_de.get(cli, []), cli in calzadas)
        bo, mp, expira = ficha["bo"], ficha["mp"], ficha["expira"]
        en_mp = f"está {ESTADO_MP[mp]}" if mp in ESTADO_MP else "no hay una suscripción vinculada"

        if bo in ("cancelled", "paused"):
            for c in suyos.values():
                estado = c.get("subscription_state")
                if not (estado == "3_progress" or (bo == "cancelled" and estado == "4_paused")):
                    continue
                if c.get("end_date"):
                    continue  # ya tiene fecha de término: alguien decidió cuándo se cierra
                if mp == "authorized":
                    que_hacer = ("Mercado Pago sigue autorizado a cobrarle: confirmar con la clienta. "
                                 "Si se va, cancelar la suscripción en Mercado Pago y cerrar el "
                                 "contrato en Odoo con la fecha de término de su último período "
                                 "pagado; si sigue, reactivarla en BO.")
                elif bo == "paused" and mp == "paused":
                    que_hacer = ("Si la pausa es real, pausar el contrato en Odoo (o cerrarlo con su "
                                 "fecha de término). Si la clienta sigue, reactivarla en BO y en "
                                 "Mercado Pago.")
                else:
                    que_hacer = ("Si la baja es real, cerrar el contrato en Odoo con su motivo y la "
                                 "fecha de término de su último período pagado. Si la clienta sigue, "
                                 "reactivarla en BO.")
                alertas.append(Alerta(
                    "contrato-baja-pendiente", f"contrato-baja-pendiente:{slug(c.get('name'))}",
                    f"{ESTADO_BO[bo].capitalize()} en BO y el contrato sigue "
                    f"{ESTADO_ODOO.get(estado, estado)} en Odoo: {c.get('name')} · {nombre}",
                    f"En BO la suscripción está {ESTADO_BO[bo]} (último ciclo hasta el "
                    f"{dia(expira)}) y en Mercado Pago {en_mp}. El sync no cierra ni pausa "
                    f"contratos: {c.get('name')} sigue {ESTADO_ODOO.get(estado, estado)} en Odoo.",
                    que_hacer,
                    [("Contrato en Odoo", linea_contrato(c))] + ficha["datos"],
                    prioridad="2"))
        elif bo in ("active", "trial") and mp == "authorized" \
                and not any(c.get("subscription_state") == "3_progress" for c in suyos.values()):
            alertas.append(Alerta(
                "contrato-sin-vigente", f"contrato-sin-vigente:{slug(nombre)}",
                f"{ESTADO_BO[bo].capitalize()} en BO y con cobro autorizado en Mercado Pago, sin "
                f"contrato vigente en Odoo: {nombre}",
                f"En BO la suscripción está {ESTADO_BO[bo]} (ciclo hasta el {dia(expira)}) y "
                "Mercado Pago sigue autorizado a cobrarle, pero ningún contrato suyo está vigente "
                "en Odoo, así que Odoo no genera sus boletas. El sync no reabre contratos.",
                "Si la clienta sigue, reactivar su contrato en Odoo (o aprobar su alta en la "
                "revisión del sync) con la fecha de la próxima factura. Si se fue, cancelar la "
                "suscripción en Mercado Pago y en BO.",
                [("Contratos en Odoo", "; ".join(linea_contrato(c) for c in suyos.values()))]
                + ficha["datos"],
                prioridad="2"))
    return alertas


def leer_contratos(call):
    """Contratos del plan (OULAPLAN-) en Odoo, con el nombre y correo de la clienta y el
    «Cierre automático» de su plan. Solo lectura."""
    contratos = call(
        "sale.order", "search_read",
        [("is_subscription", "=", True), ("state", "=", "sale"), ("name", "=like", "OULAPLAN-%"),
         ("subscription_state", "in", list(ESTADO_ODOO))],
        fields=["name", "partner_id", "subscription_state", "next_invoice_date", "end_date",
                "x_bo_subscription_id", "plan_id"])
    socios, planes = {}, {}
    ids = sorted({c["partner_id"][0] for c in contratos if c.get("partner_id")})
    if ids:
        socios = {s["id"]: s for s in call("res.partner", "read", ids, fields=["name", "email"])}
    ids = sorted({c["plan_id"][0] for c in contratos if c.get("plan_id")})
    if ids:
        planes = {p["id"]: p for p in call("sale.subscription.plan", "read", ids,
                                            fields=["auto_close_limit"])}
    for c in contratos:
        socio = socios.get(c["partner_id"][0], {}) if c.get("partner_id") else {}
        plan = planes.get(c["plan_id"][0], {}) if c.get("plan_id") else {}
        c["cliente"] = socio.get("name") or ""
        c["email"] = (socio.get("email") or "").strip().lower()
        c["cierre_dias"] = plan.get("auto_close_limit") or 0
    return contratos


# ------------------------------------------------------------------------------ calculo

def calcular(ahora=None, contratos=None):
    """Devuelve (alertas, tipos evaluados, grupos sin datos completos). contratos: los de
    leer_contratos(); sin ellos (p. ej. en ALERTAS_DRY_RUN) no se revisan los contratos."""
    ahora = ahora or datetime.now(timezone.utc)
    subs, pagos = leer_csv("subscriptions"), leer_csv("payments")
    preaps, clientes = leer_csv("mp_preapproval"), leer_csv("customers")
    arriendos, pedidos = leer_csv("rentals"), leer_csv("orders")
    devoluciones = leer_csv("return-orders")

    alertas, evaluados, sin_datos = [], set(), []
    if completo(subs) and completo(pagos) and completo(preaps):
        alertas += chequear_suscripciones(subs, pagos, preaps, clientes, ahora)
        evaluados.update(GRUPOS["Suscripciones"])
    else:
        sin_datos.append("Suscripciones")
    if completo(pagos):
        alertas += chequear_pagos(pagos, ahora)
        evaluados.update(GRUPOS["Cobros"])
    else:
        sin_datos.append("Cobros")
    if completo(arriendos) and completo(pedidos):
        alertas += chequear_arriendos(arriendos, pedidos, devoluciones, clientes, ahora)
        evaluados.update(GRUPOS["Arriendos"])
    else:
        sin_datos.append("Arriendos")
    if contratos is not None:
        alertas += chequear_renovaciones(contratos, ahora)
        evaluados.add("contrato-renovacion-atrasada")
        if completo(subs) and completo(pagos) and completo(preaps):
            alertas += chequear_contratos(contratos, subs, pagos, preaps, clientes)
            evaluados.update({"contrato-baja-pendiente", "contrato-sin-vigente"})

    unicas = {}
    for a in alertas:
        unicas.setdefault(a.clave, a)
    return list(unicas.values()), evaluados, sin_datos


def descripcion(a, cuando):
    filas = "".join(f"<li><strong>{html.escape(k)}:</strong> {html.escape(str(v))}</li>"
                    for k, v in a.datos)
    return (f"<p><strong>Qué pasa:</strong> {html.escape(a.que_pasa)}</p>"
            f"<p><strong>Qué hacer:</strong> {html.escape(a.que_hacer)}</p>"
            f"<ul>{filas}</ul>"
            f"<p>Detectado por el sync del {html.escape(cuando)}. Clave de alerta: {a.clave}</p>")


# -------------------------------------------------------------------------------- Odoo

NO_DISPONIBLE = (502, 503, 504)


def _no_disponible(exc):
    if isinstance(exc, xmlrpc.client.ProtocolError):
        return exc.errcode in NO_DISPONIBLE
    return isinstance(exc, (ConnectionError, socket.timeout, TimeoutError, OSError))


def conectar():
    """Devuelve call(model, method, *args, **kw) y el uid, o (None, motivo)."""
    url = os.environ["ODOO_URL"].strip().rstrip("/")
    db = os.environ["ODOO_DB"].strip()
    login = os.environ["ODOO_LOGIN"].strip()
    key = os.environ["ODOO_API_KEY"].strip()
    uid_respaldo = os.environ.get("ODOO_UID", "").strip()
    common = xmlrpc.client.ServerProxy(f"{url}/xmlrpc/2/common")
    models = xmlrpc.client.ServerProxy(f"{url}/xmlrpc/2/object")
    for intento in range(1, 9):  # Odoo.sh se reinicia unos minutos con cada merge
        try:
            common.version()
            break
        except Exception as exc:  # noqa: BLE001
            if not _no_disponible(exc) or intento == 8:
                return None, f"Odoo no responde ({type(exc).__name__})"
            time.sleep(45)
    try:
        uid = common.authenticate(db, login, key, {})
    except Exception:  # noqa: BLE001
        uid = False
    if not uid:  # en este Odoo 19 authenticate() rechaza la key; execute_kw la acepta
        if not uid_respaldo.isdigit():
            return None, "authenticate() rechazó la key y no hay ODOO_UID"
        uid = int(uid_respaldo)
        try:
            rec = models.execute_kw(db, uid, key, "res.users", "read", [[uid]],
                                    {"fields": ["login"]})
        except Exception as exc:  # noqa: BLE001
            return None, f"la API key no es válida para el uid {uid} ({type(exc).__name__})"
        if not rec or (rec[0].get("login") or "").strip().lower() != login.lower():
            return None, f"el uid {uid} no corresponde a ODOO_LOGIN"

    def call(model, method, *args, **kw):
        return models.execute_kw(db, uid, key, model, method, list(args), kw)
    return call, uid


def preparar_equipo(call, uid):
    """Equipo «Alertas sync», sus etapas y etiquetas (los crea si no existen).
    Devuelve (equipo, etapas {nombre: (id, plegada)}, etiquetas {grupo: id}) o None si el
    equipo esta archivado (alertas apagadas)."""
    equipos = call("helpdesk.team", "search_read", [("name", "=", EQUIPO)],
                   fields=["id", "active"], limit=1, context={"active_test": False})
    if equipos and not equipos[0]["active"]:
        return None
    if equipos:
        equipo = equipos[0]["id"]
    else:
        compania = call("res.users", "read", [uid], fields=["company_id"])[0]["company_id"][0]
        equipo = call("helpdesk.team", "create", {
            "name": EQUIPO,
            "description": "<p>Hallazgos del sync diario (BO + Mercado Pago). Los tickets los "
                           "crea y resuelve el sync; «Descartada» = no volver a avisar.</p>",
            "use_alias": False,
            "alias_name": False,
            "privacy_visibility": "invited_internal",
            "member_ids": [(6, 0, [uid])],
            "auto_assignment": False,
            "use_rating": False,
            "use_sla": False,
            "use_website_helpdesk_form": False,
            "company_id": compania,
            "stage_ids": [(6, 0, [])],
        })
        alias = call("helpdesk.team", "read", [equipo], fields=["alias_name"])[0]
        if alias.get("alias_name"):
            call("helpdesk.team", "write", [equipo], {"alias_name": False})
        for nombre, secuencia, plegada, texto in ETAPAS:
            call("helpdesk.stage", "create", {
                "name": nombre, "sequence": secuencia, "fold": plegada, "description": texto,
                "team_ids": [(6, 0, [equipo])], "template_id": False,
            })
        print(f"Se creó el equipo de Helpdesk «{EQUIPO}» con sus {len(ETAPAS)} etapas.")
    etapas = {e["name"]: (e["id"], e["fold"]) for e in call(
        "helpdesk.stage", "search_read", [("team_ids", "in", [equipo])],
        fields=["name", "fold", "sequence"], order="sequence, id")}
    etiquetas = {}
    for grupo, nombre in ETIQUETAS.items():
        ids = call("helpdesk.tag", "search", [("name", "=", nombre)], limit=1)
        etiquetas[grupo] = ids[0] if ids else call("helpdesk.tag", "create", {"name": nombre})
    return equipo, etapas, etiquetas


def sincronizar(call, uid, alertas, evaluados, cuando):
    preparado = preparar_equipo(call, uid)
    if preparado is None:
        print(f"El equipo «{EQUIPO}» está archivado: alertas apagadas (no se crea ni resuelve nada).")
        return
    equipo, etapas, etiquetas = preparado
    resuelta = (etapas.get(ETAPA_RESUELTA) or next(
        ((i, p) for i, p in etapas.values() if p), (None, True)))[0]
    descartada = (etapas.get(ETAPA_DESCARTADA) or (None, True))[0]

    abiertos, cerrados_a_mano = {}, set()
    for t in call("helpdesk.ticket", "search_read", [("team_id", "=", equipo)],
                  fields=["id", "stage_id", "description", "active", "fold"],
                  context={"active_test": False}):
        m = CLAVE_RE.search(t.get("description") or "")
        if not m:
            continue
        etapa = t["stage_id"][0] if t.get("stage_id") else None
        if not t.get("active") or (descartada and etapa == descartada):
            cerrados_a_mano.add(m.group(1))
        elif not t.get("fold"):
            abiertos[m.group(1)] = t["id"]

    nuevas = [a for a in alertas
              if a.crear and a.clave not in abiertos and a.clave not in cerrados_a_mano]
    if len(nuevas) > MAX_NUEVAS:
        print(f"AVISO: esta corrida abriría {len(nuevas)} tickets (tope {MAX_NUEVAS}); puede "
              "haber cambiado el formato de los CSV de BO. No se crea ni resuelve nada.")
        return

    creados = Counter()
    hoy = datetime.now(TZ).date().isoformat()
    for a in nuevas:
        tid = call("helpdesk.ticket", "create", {
            "name": a.titulo[:250],
            "team_id": equipo,
            "user_id": uid,
            "priority": a.prioridad,
            "tag_ids": [(6, 0, [etiquetas[GRUPO_DE[a.tipo]]])],
            "description": descripcion(a, cuando),
        })
        if ACTIVIDADES:
            try:
                call("helpdesk.ticket", "activity_schedule", [tid],
                     act_type_xmlid="mail.mail_activity_data_todo",
                     summary="Revisar alerta del sync", user_id=uid, date_deadline=hoy)
            except Exception as exc:  # noqa: BLE001
                print(f"Aviso: no se pudo agendar la actividad de un ticket ({type(exc).__name__}).")
        creados[a.tipo] += 1

    presentes = {a.clave for a in alertas}
    resueltos = Counter()
    for clave, tid in abiertos.items():
        tipo = clave.split(":", 1)[0]
        if tipo not in evaluados or clave in presentes or not resuelta:
            continue
        call("helpdesk.ticket", "write", [tid], {"stage_id": resuelta})
        call("helpdesk.ticket", "message_post", [tid],
             body=f"Resuelta sola: en el sync del {cuando} este hallazgo ya no aparece.",
             message_type="comment", subtype_xmlid="mail.mt_note")
        if ACTIVIDADES:
            try:
                call("helpdesk.ticket", "activity_feedback", [tid],
                     ["mail.mail_activity_data_todo"], feedback="Resuelta sola por el sync.")
            except Exception:  # noqa: BLE001  (ya no tenia actividad)
                pass
        resueltos[tipo] += 1

    siguen = Counter(a.tipo for a in alertas if a.clave in abiertos)
    descartados = Counter(a.tipo for a in alertas if a.clave in cerrados_a_mano)
    print(f"Tickets en «{EQUIPO}»: {sum(creados.values())} nuevo(s), "
          f"{sum(siguen.values())} siguen abiertos, {sum(resueltos.values())} resuelto(s) "
          f"solos, {sum(descartados.values())} descartado(s) que siguen pasando.")
    for tipo in sorted(set(creados) | set(siguen) | set(resueltos) | set(descartados)):
        print(f"  {tipo}: {creados[tipo]} nuevo(s), {siguen[tipo]} abiertos, "
              f"{resueltos[tipo]} resuelto(s), {descartados[tipo]} descartado(s)")


def main():
    ahora = datetime.now(timezone.utc)
    cuando = ahora.astimezone(TZ).strftime("%d-%m-%Y %H:%M")
    variables = all(os.environ.get(v) for v in ("ODOO_URL", "ODOO_DB", "ODOO_LOGIN",
                                                "ODOO_API_KEY"))
    call, uid, contratos = None, None, None
    if not DRY_RUN and variables:
        call, uid = conectar()
        if not call:
            print(f"ERROR: no se pudo conectar a Odoo: {uid}.")
            sys.exit(1)
        try:
            contratos = leer_contratos(call)
        except xmlrpc.client.Fault as exc:
            # Sin el texto del error: podria traer datos de clientas.
            print(f"Aviso: no se pudieron leer los contratos de Odoo (Fault {exc.faultCode}); "
                  "esta corrida no revisa contratos.")
    alertas, evaluados, sin_datos = calcular(ahora, contratos)
    por_grupo = Counter(GRUPO_DE[a.tipo] for a in alertas)
    grupos = [g for g in GRUPOS if g not in sin_datos and (g != "Contratos" or contratos is not None)]
    print(f"Alertas del sync ({cuando}): {len(alertas)} hallazgo(s) — " + ", ".join(
        f"{g.lower()} {por_grupo.get(g, 0)}" for g in grupos) + ".")
    for tipo, n in sorted(Counter(a.tipo for a in alertas).items()):
        print(f"  {tipo}: {n}")
    if sin_datos:
        print(f"Sin datos completos para: {', '.join(sin_datos)} (no se crea ni resuelve nada "
              "de eso en esta corrida).")
    if DRY_RUN:
        print("ALERTAS_DRY_RUN: no se toca Odoo (tampoco se revisan los contratos).")
        return
    if not variables:
        print("Faltan las variables de Odoo: no se crean tickets.")
        return
    try:
        sincronizar(call, uid, alertas, evaluados, cuando)
    except xmlrpc.client.Fault as exc:
        # Sin el texto del error: podria traer datos de clientas.
        print(f"ERROR: Odoo rechazó una operación de las alertas (Fault {exc.faultCode}).")
        sys.exit(1)


if __name__ == "__main__":
    main()
