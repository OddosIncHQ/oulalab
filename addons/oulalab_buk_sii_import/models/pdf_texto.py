"""Texto de un PDF con fuentes compuestas (Type0, Identity-H) y su mapa /ToUnicode.

La boleta que muestra el portal de Mercado Pago es un PDF hecho desde HTML con fuentes Arial
incrustadas como Type0/Identity-H: el texto va como números de glifo (<0032003800...>) y solo
el mapa /ToUnicode de cada fuente dice qué letra es cada uno. La versión antigua de la librería
de PDF que Odoo puede usar (PyPDF2 1.26, en Python 3.10) no lee esos mapas y devuelve el texto
vacío. Este módulo arma el texto con los objetos que esa misma librería ya leyó: el contenido
de cada página y los mapas de sus fuentes. Funciona con PyPDF2 1.x y 2.x y con pypdf.
"""
import re

HEX = rb'<([0-9A-Fa-f\s]+)>'
DELIMITADORES = b'()<>[]{}/%'
ESPACIOS = b' \t\r\n\x0c\x00'
ESCAPES = {b'n': b'\n', b'r': b'\r', b't': b'\t', b'b': b'\b', b'f': b'\f'}


def _objeto(valor):
    """El objeto de una referencia indirecta (o el mismo valor)."""
    for nombre in ('get_object', 'getObject'):
        resolver = getattr(valor, nombre, None)
        if resolver:
            return resolver()
    return valor


def _datos(flujo):
    """Bytes ya descomprimidos de un stream del PDF."""
    flujo = _objeto(flujo)
    for nombre in ('get_data', 'getData'):
        leer = getattr(flujo, nombre, None)
        if leer:
            return leer()
    return b''


def _hex(texto):
    limpio = re.sub(rb'\s', b'', texto)
    if len(limpio) % 2:
        limpio += b'0'
    return bytes.fromhex(limpio.decode('ascii'))


def _unicode(destino):
    return _hex(destino).decode('utf-16-be', 'ignore')


def leer_cmap(datos):
    """{código: texto} de un mapa /ToUnicode (bfchar y bfrange)."""
    mapa = {}
    for bloque in re.finditer(rb'beginbfchar(.*?)endbfchar', datos, re.S):
        for origen, destino in re.findall(HEX + rb'\s*' + HEX, bloque.group(1)):
            mapa[int.from_bytes(_hex(origen), 'big')] = _unicode(destino)
    rango = re.compile(HEX + rb'\s*' + HEX + rb'\s*(?:' + HEX + rb'|\[(.*?)\])', re.S)
    for bloque in re.finditer(rb'beginbfrange(.*?)endbfrange', datos, re.S):
        for hallado in rango.finditer(bloque.group(1)):
            inicio = int.from_bytes(_hex(hallado.group(1)), 'big')
            fin = int.from_bytes(_hex(hallado.group(2)), 'big')
            if fin < inicio or fin - inicio > 0xFFFF:
                continue
            if hallado.group(3) is not None:
                base = _hex(hallado.group(3))
                valor = int.from_bytes(base, 'big')
                for paso, codigo in enumerate(range(inicio, fin + 1)):
                    mapa[codigo] = (valor + paso).to_bytes(len(base), 'big').decode(
                        'utf-16-be', 'ignore')
            else:
                destinos = re.findall(HEX, hallado.group(4))
                for codigo, destino in zip(range(inicio, fin + 1), destinos):
                    mapa[codigo] = _unicode(destino)
    return mapa


def _cadena(datos, i):
    """Cadena literal (...) desde datos[i] == '(': (bytes, posición siguiente)."""
    profundidad, j, buf = 1, i + 1, bytearray()
    while j < len(datos):
        letra = datos[j:j + 1]
        if letra == b'\\':
            siguiente = datos[j + 1:j + 2]
            if siguiente in ESCAPES:
                buf += ESCAPES[siguiente]
                j += 2
            elif siguiente.isdigit():
                octal = re.match(rb'[0-7]{1,3}', datos[j + 1:j + 4]).group(0)
                buf.append(int(octal, 8) & 0xFF)
                j += 1 + len(octal)
            elif siguiente in (b'\r', b'\n'):
                j += 2
            else:
                buf += siguiente
                j += 2
            continue
        if letra == b'(':
            profundidad += 1
        elif letra == b')':
            profundidad -= 1
            if not profundidad:
                return bytes(buf), j + 1
        buf += letra
        j += 1
    return bytes(buf), j


def _piezas(datos):
    """Piezas del contenido de una página: ('cadena', bytes), ('nombre', b'F1'),
    ('numero', b'10'), ('[', None), (']', None) u ('op', b'Tj')."""
    i, total = 0, len(datos)
    while i < total:
        letra = datos[i:i + 1]
        if letra in ESPACIOS:
            i += 1
        elif letra == b'%':
            fin = re.search(rb'[\r\n]', datos[i:])
            i = i + fin.end() if fin else total
        elif letra == b'(':
            cadena, i = _cadena(datos, i)
            yield 'cadena', cadena
        elif datos[i:i + 2] in (b'<<', b'>>'):
            yield 'op', datos[i:i + 2]
            i += 2
        elif letra == b'<':
            fin = datos.find(b'>', i)
            fin = total if fin < 0 else fin
            yield 'cadena', _hex(datos[i + 1:fin])
            i = fin + 1
        elif letra in (b'[', b']'):
            yield letra.decode(), None
            i += 1
        elif letra in b'>{})':
            i += 1
        else:
            j = i + 1
            while j < total and datos[j:j + 1] not in ESPACIOS + DELIMITADORES:
                j += 1
            pieza = datos[i:j] if letra != b'/' else datos[i + 1:j]
            i = j if letra != b'/' or j > i + 1 else i + 1
            if letra == b'/':
                yield 'nombre', pieza
            elif re.fullmatch(rb'[+-]?(\d+\.?\d*|\.\d+)', pieza):
                yield 'numero', pieza
            else:
                yield 'op', pieza
                if pieza == b'ID':  # imagen en línea: sus bytes no son contenido
                    fin = re.search(rb'\sEI(\s|$)', datos[i:])
                    i = i + fin.end() if fin else total


def _fuentes(pagina):
    """{nombre: (mapa ToUnicode, bytes por código)} de las fuentes de la página."""
    fuentes = {}
    try:
        recursos = _objeto(_objeto(pagina)['/Resources'])
        lista = _objeto(recursos['/Font'])
    except (KeyError, TypeError):
        return fuentes
    for nombre, referencia in lista.items():
        fuente = _objeto(referencia)
        mapa = {}
        if '/ToUnicode' in fuente:
            try:
                mapa = leer_cmap(_datos(fuente['/ToUnicode']))
            except Exception:  # noqa: BLE001 - un mapa dañado no impide leer el resto
                mapa = {}
        ancho = 2 if fuente.get('/Subtype') == '/Type0' else 1
        fuentes[str(nombre).lstrip('/')] = (mapa, ancho)
    return fuentes


def _decodificar(cadena, fuente):
    mapa, ancho = fuente
    letras = []
    for i in range(0, len(cadena) - ancho + 1, ancho):
        codigo = int.from_bytes(cadena[i:i + ancho], 'big')
        if codigo in mapa:
            letras.append(mapa[codigo])
        elif ancho == 1:
            letras.append(cadena[i:i + 1].decode('latin-1'))
    return ''.join(letras)


def texto_pagina(pagina):
    """Texto de una página: cada bloque de texto (BT, Td, Tm, T*) en su propia línea."""
    pagina = _objeto(pagina)
    fuentes = _fuentes(pagina)
    contenido = pagina.get('/Contents')
    flujos = _objeto(contenido) if contenido is not None else []
    if not isinstance(flujos, list):
        flujos = [flujos]
    datos = b'\n'.join(_datos(flujo) for flujo in flujos)
    partes, operandos, arreglo = [], [], None
    actual = (dict(), 1)
    for tipo, valor in _piezas(datos):
        if tipo == '[':
            arreglo = []
        elif tipo == ']':
            operandos.append(('arreglo', arreglo or []))
            arreglo = None
        elif tipo != 'op':
            (arreglo if arreglo is not None else operandos).append((tipo, valor))
        else:
            if valor == b'Tf':
                nombres = [v for t, v in operandos if t == 'nombre']
                if nombres:
                    actual = fuentes.get(nombres[-1].decode('latin-1'), (dict(), 1))
            elif valor in (b'Tj', b"'", b'"'):
                if valor != b'Tj':
                    partes.append('\n')
                cadenas = [v for t, v in operandos if t == 'cadena']
                if cadenas:
                    partes.append(_decodificar(cadenas[-1], actual))
            elif valor == b'TJ':
                for t, v in operandos:
                    if t == 'arreglo':
                        partes.extend(_decodificar(c, actual) for tc, c in v if tc == 'cadena')
            elif valor in (b'BT', b'ET', b'Td', b'TD', b'T*', b'Tm'):
                partes.append('\n')
            operandos = []
    return re.sub(r'\n\s*\n+', '\n', ''.join(partes)).strip()
