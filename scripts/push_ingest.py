#!/usr/bin/env python3
"""Envía a la plataforma interna los CSV que ya bajó el sync diario.

Pensado para correr como un paso más del workflow `bo_daily_export.yml`, DESPUÉS de los
exports: lee `bo_exports/*.csv` y los envía a `POST /api/ingest`. No entra al BackOffice ni a
ningún otro sistema: solo reenvía archivos que ya están en disco, y solo los que reconoce por
su nombre. Cualquier otro CSV se omite (no se adivina de qué sistema es).

Qué reconoce (origen/conjunto <- nombre del archivo):

  backoffice/<sección>     customers-, leads-, appointments-, subscriptions-, payments-,
                           rentals-, orders- e inventory-<fecha>.csv
  mercadopago/preapproval  mp_preapproval-<fecha>.csv
  mercadopago/settlement   settlement*.csv
  mercadopago/release      release*.csv
  sii/rcv_compra|rcv_venta RCV_COMPRA|VENTA[_BOLETAS|_DIFERIDA]_<rut>_<AAAAMM>.csv
  sii/f29                  F29_[<rut>_]<AAAAMM>.csv, con columnas periodo, codigo, valor
  buk/remuneraciones       buk_remuneraciones_<AAAA-MM>.csv: resumen del mes, sin nombres
  bancochile/cartola       bancochile_cartola*.csv: fecha, cargo y abono (o monto), documento

Hoy el sync deja los de BackOffice, Mercado Pago y el RCV del SII. Ningún paso deja todavía un
CSV de F29, de Buk ni del Banco de Chile: sus reglas quedan listas para cuando exista.
De Buk y del banco solo salen de aquí las columnas de la lista SOLO_COLUMNAS: nombres, RUT y
glosas se quedan en el archivo.

Variables de entorno:
  INGEST_URL       dirección completa del endpoint (https://…/api/ingest)        (obligatoria)
  INGEST_API_KEY   la misma clave configurada en la plataforma                    (obligatoria)
  BO_EXPORT_DIR    carpeta de los CSV (por defecto: bo_exports)
  INGEST_LOTE      filas por envío (por defecto 5000, el máximo del endpoint)
  INGEST_ESTRICTO  "1" = termina con error si algún archivo no se pudo enviar

Solo usa la biblioteca estándar de Python. El log muestra conteos, nunca datos (los logs del
repositorio son públicos).
"""

import csv
import glob
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import uuid

# Secciones del BackOffice que la plataforma sabe normalizar. Las demás (reservas de
# inventario, devoluciones, reservas Book The Look, catálogo) no se envían: quedarían
# guardadas sin uso. Para sumar una, agregarla aquí cuando la plataforma la lea.
BO_SECCIONES = ("customers", "leads", "appointments", "subscriptions", "payments", "rentals", "orders", "inventory")

# Conjuntos de los que solo sale un grupo fijo de columnas (comparadas sin tildes ni mayúsculas).
SOLO_COLUMNAS = {
    ("bancochile", "cartola"): (
        "fecha", "date", "fecha movimiento", "fecha contable",
        "cargo", "cargos", "cargos clp", "debit", "debito",
        "abono", "abonos", "abonos clp", "credit", "credito",
        "monto", "amount", "importe",
        "documento", "n documento", "numero documento", "nro documento",
        "saldo", "balance",
    ),
    ("buk", "remuneraciones"): (
        "periodo", "mes", "fecha", "dotacion",
        "liquido", "sueldo liquido", "liquido a pagar", "total liquido", "alcance liquido",
        "imposiciones", "leyes sociales", "cotizaciones", "total cotizaciones",
        "impuesto unico", "impuesto",
        "haberes", "total haberes", "bruto", "sueldo bruto",
    ),
}

FECHA_FINAL = re.compile(r"[-_]\d{4}-\d{2}-\d{2}$")
PERIODO_FINAL = re.compile(r"(?:^|[-_])(\d{4})-?(\d{2})$")
MAX_BYTES_POR_ENVIO = 4_000_000  # el endpoint admite 8 MB por lote
ESPERA_ENTRE_INTENTOS = 3  # segundos
TIEMPO_MAXIMO = 30  # segundos por envío


class SinPlataforma(Exception):
    """La plataforma no responde o rechaza la clave: no tiene sentido seguir con más archivos."""


def plano(texto):
    """'N° Documento' -> 'n documento' (igual que compara la plataforma)."""
    sin_tildes = "".join(c for c in unicodedata.normalize("NFD", str(texto)) if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", sin_tildes.lower()).strip()


def periodo_del_nombre(bajo):
    """'…_202611' o '…_2026-11' -> '202611'; None si el nombre no termina en un mes."""
    m = PERIODO_FINAL.search(bajo)
    return f"{m.group(1)}{m.group(2)}" if m and 1 <= int(m.group(2)) <= 12 else None


def clasificar(nombre):
    """(source, dataset, periodo) según el nombre del archivo; None si no se reconoce."""
    bajo = os.path.splitext(os.path.basename(nombre))[0].lower()
    rcv = re.match(r"rcv_(compra|venta)(_boletas|_diferida)?_[0-9k-]+_(\d{6})$", bajo)
    if rcv:
        return "sii", f"rcv_{rcv.group(1)}{rcv.group(2) or ''}", rcv.group(3)
    if re.match(r"f29(?:[-_]|$)", bajo):
        return "sii", "f29", periodo_del_nombre(bajo)
    if bajo.startswith("mp_preapproval"):
        return "mercadopago", "preapproval", None
    if bajo.startswith("settlement"):
        return "mercadopago", "settlement", None
    if bajo.startswith("release"):
        return "mercadopago", "release", None
    if re.match(r"buk[-_]remuneraciones(?:[-_]|$)", bajo):
        return "buk", "remuneraciones", periodo_del_nombre(bajo)
    if re.match(r"(?:bancochile|banco[-_]chile|bch)[-_]cartola(?:[-_]|$)|cartola[-_](?:bancochile|banco[-_]chile|bch)(?:[-_]|$)", bajo):
        return "bancochile", "cartola", None
    seccion = re.sub(r"[^a-z0-9_]+", "_", FECHA_FINAL.sub("", bajo)).strip("_")
    if seccion in BO_SECCIONES:
        return "backoffice", seccion, None
    return None


def leer_filas(ruta):
    def leer(codificacion):
        with open(ruta, encoding=codificacion, newline="") as fh:
            muestra = fh.read(4096)
            fh.seek(0)
            separador = ";" if muestra.count(";") > muestra.count(",") else ","
            # Las celdas que sobran en una fila (sin encabezado) no se envían.
            return [{k: v for k, v in fila.items() if k is not None} for fila in csv.DictReader(fh, delimiter=separador)]

    try:
        return leer("utf-8-sig")
    except UnicodeDecodeError:
        return leer("latin-1")


def solo_columnas(source, dataset, filas):
    """Deja en cada fila solo las columnas permitidas para ese conjunto (si tiene lista)."""
    permitidas = SOLO_COLUMNAS.get((source, dataset))
    if permitidas is None:
        return filas
    return [{k: v for k, v in fila.items() if plano(k) in permitidas} for fila in filas]


def en_lotes(filas, maximo):
    """Parte las filas en envíos de hasta `maximo` filas y MAX_BYTES_POR_ENVIO bytes."""
    lote, peso = [], 0
    for fila in filas:
        p = len(json.dumps(fila)) + 1
        if lote and (len(lote) >= maximo or peso + p > MAX_BYTES_POR_ENVIO):
            yield lote
            lote, peso = [], 0
        lote.append(fila)
        peso += p
    if lote:
        yield lote


def enviar(url, clave, source, dataset, filas):
    cuerpo = json.dumps({"source": source, "dataset": dataset, "rows": filas}).encode("utf-8")
    pedido = urllib.request.Request(
        url,
        data=cuerpo,
        method="POST",
        headers={"content-type": "application/json", "x-api-key": clave},
    )
    with urllib.request.urlopen(pedido, timeout=TIEMPO_MAXIMO) as respuesta:
        return json.loads(respuesta.read().decode("utf-8"))


def enviar_archivo(url, clave, maximo, nombre, source, dataset, periodo, filas):
    """Envía un archivo completo con su propia marca de envío. Devuelve las filas enviadas
    (0 si el export venía vacío: en ese caso va una sola fila marcadora)."""
    # Cada envío de un archivo lleva su marca: si el mismo archivo se vuelve a enviar (reintento,
    # corrida manual), la plataforma se queda solo con el último envío.
    envio = uuid.uuid4().hex
    if not filas:
        # Un export sin filas también se informa (p. ej. un mes del RCV sin documentos):
        # va una sola fila marcadora, que la plataforma no cuenta como dato.
        marca = {"_vacio": "1", "_archivo": nombre, "_envio": envio}
        if periodo:
            marca["_periodo"] = periodo
        enviar(url, clave, source, dataset, [marca])
        return 0
    marcadas = []
    for numero, fila in enumerate(filas, start=1):
        marcada = dict(fila, _archivo=nombre, _envio=envio, _fila=numero)
        if periodo:
            marcada["_periodo"] = periodo
        marcadas.append(marcada)
    enviadas = 0
    for lote in en_lotes(marcadas, maximo):
        enviadas += int(enviar(url, clave, source, dataset, lote).get("inserted", 0))
    return enviadas


def con_reintento(accion):
    """Corre `accion` y, si falla por la red o por un error pasajero del servidor, la repite una
    vez (cada intento es un envío nuevo y completo del archivo). Lanza SinPlataforma cuando no
    tiene sentido seguir con los demás archivos."""
    for intento in (1, 2):
        try:
            return accion()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise SinPlataforma(f"la plataforma rechazó la clave (HTTP {e.code}); revisar INGEST_API_KEY") from None
            if e.code == 503:
                raise SinPlataforma("la plataforma no tiene la ingesta disponible (HTTP 503)") from None
            if e.code not in (429, 500, 502, 504):
                raise  # 400 o 413: el problema es de este archivo; los demás se intentan
            if intento == 2:
                if e.code in (502, 504):
                    raise SinPlataforma(f"la plataforma no está respondiendo (HTTP {e.code})") from None
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if intento == 2:
                motivo = type(getattr(e, "reason", None) or e).__name__
                raise SinPlataforma(f"la plataforma no respondió ({motivo})") from None
        time.sleep(ESPERA_ENTRE_INTENTOS)
    return None


def nombre_para_log(nombre):
    """El nombre de un archivo omitido, sin números largos (un RUT, un id de cuenta)."""
    return re.sub(r"\d{6,}", "…", nombre)


def main():
    carpeta = os.environ.get("BO_EXPORT_DIR", "bo_exports")
    url = os.environ.get("INGEST_URL", "").strip()
    clave = os.environ.get("INGEST_API_KEY", "").strip()
    estricto = os.environ.get("INGEST_ESTRICTO", "") == "1"
    try:
        maximo = max(1, min(5000, int(os.environ.get("INGEST_LOTE", "5000"))))
    except ValueError:
        maximo = 5000

    if not url or not clave:
        print("push_ingest: faltan INGEST_URL o INGEST_API_KEY; no se envía nada.")
        return 1 if estricto else 0
    if not url.startswith("https://") and not re.match(r"http://(127\.0\.0\.1|localhost)[:/]", url):
        print("push_ingest: INGEST_URL debe ser https:// (la clave viaja en el encabezado).")
        return 1

    archivos = sorted(glob.glob(os.path.join(carpeta, "*.csv")))
    if not archivos:
        print(f"push_ingest: no hay CSV en {carpeta}/.")
        return 0

    reconocidos = []
    omitidos = 0
    for ruta in archivos:
        nombre = os.path.basename(ruta)
        destino = clasificar(nombre)
        if destino is None:
            omitidos += 1
            print(f"  omitido (nombre no reconocido): {nombre_para_log(nombre)}")
        else:
            reconocidos.append((ruta, nombre, destino))

    fallidos = 0
    total = 0
    for indice, (ruta, nombre, (source, dataset, periodo)) in enumerate(reconocidos):
        try:
            filas = solo_columnas(source, dataset, leer_filas(ruta))
            if (source, dataset) in SOLO_COLUMNAS and filas and not filas[0]:
                # El archivo no trae ninguna de las columnas permitidas: no se envían filas vacías.
                fallidos += 1
                print(f"  {source}/{dataset}: el archivo no trae las columnas esperadas; no se envió.")
                continue
            enviadas = con_reintento(lambda: enviar_archivo(url, clave, maximo, nombre, source, dataset, periodo, filas))
            total += enviadas
            print(f"  {source}/{dataset}: export sin filas (informado)" if not filas else f"  {source}/{dataset}: {enviadas} filas")
        except SinPlataforma as e:
            # Sin plataforma no se insiste con los demás: el sync diario no debe esperar por esto.
            fallidos += len(reconocidos) - indice
            print(f"  {source}/{dataset}: {e}. No se intentó con los archivos que faltaban.")
            break
        except urllib.error.HTTPError as e:
            fallidos += 1
            print(f"  {source}/{dataset}: el servidor respondió {e.code}; no se envió.")
        except Exception as e:  # CSV ilegible, etc.: se informa el tipo, no el contenido
            fallidos += 1
            print(f"  {source}/{dataset}: no se pudo enviar ({type(e).__name__}).")

    print(f"push_ingest: {total} filas enviadas, {fallidos} archivo(s) sin enviar, {omitidos} omitido(s).")
    return 1 if (fallidos and estricto) else 0


if __name__ == "__main__":
    sys.exit(main())
