"""El paquete de un vídeo, cifrado, para pasarlo del trabajo que lo prepara al que lo publica.

Son dos máquinas distintas a propósito: la que baja, transcribe y dobla (yt-dlp, edge-tts, numpy…) nunca ve la clave
que edita en YouTube, y la que tiene esa clave no instala nada. Entre las dos solo viaja este archivo, como artefacto
de Actions; en un repo público los artefactos los puede bajar cualquiera, así que va cifrado y rellenado (el tamaño
solo dice, de 4 en 4 MB, cuánto ocupa).

Solo biblioteca estándar (el trabajo que publica corre con python -S). Subclaves por HMAC-SHA256 de YT_CLIENT_SECRET;
flujo SHAKE-256(clave + nonce + n.º de bloque) y, sobre todo lo cifrado, HMAC-SHA256 (se comprueba antes de
descifrar). Va atado a la ejecución de Actions y al vídeo: el paquete de otra no vale."""
import base64
import hashlib
import hmac
import json
import os
import re
import shutil
import struct
import zlib

MAGIA = b"IDPQ1\n"
BLOQUE = RELLENO = 4 * 1024 * 1024
TOPE = 1024 * 1024 * 1024
# Los textos sellados (`sellar`): otra cabecera y otras subclaves; el largo solo se ve de 32 en 32 KB (o de `relleno`)
MAGIA_SELLO, RELLENO_SELLO, TOPE_SELLO = b"IDSL1\n", 32 * 1024, 8 * 1024 * 1024
# Lo único que puede llevar dentro (al abrirlo no se crea ningún otro archivo, ni en otra carpeta)
NOMBRES = re.compile(r"publicar\.json|titulos_y_descripciones\.json|LEEME_SUBIR\.txt|"
                     r"subtitulos_[A-Za-z]{2,3}(?:-[A-Za-z]{2,4})?\.srt|audio_[A-Za-z]{2,3}(?:-[A-Za-z]{2,4})?\.m4a")


class FalloPaquete(Exception):
    pass


def _clave(uso):
    raiz = os.environ.get("YT_CLIENT_SECRET", "").encode("utf-8")
    if not raiz:
        raise FalloPaquete("falta YT_CLIENT_SECRET para el paquete cifrado")
    return hmac.new(raiz, b"idiomas-paquete-v1:" + uso, hashlib.sha256).digest()


def _flujo(clave, nonce, datos):
    out = bytearray()
    for n, k in enumerate(range(0, len(datos), BLOQUE)):
        trozo = bytes(datos[k:k + BLOQUE])
        flujo = hashlib.shake_256(clave + nonce + struct.pack(">Q", n)).digest(len(trozo))
        out += (int.from_bytes(trozo, "big") ^ int.from_bytes(flujo, "big")).to_bytes(len(trozo), "big")
    return bytes(out)


def _firma(nonce, cifrado, contexto):
    c = f"{os.environ.get('GITHUB_RUN_ID', '')}|{contexto}".encode("utf-8")
    m = hmac.new(_clave(b"mac"), MAGIA + struct.pack(">I", len(c)) + c + nonce, hashlib.sha256)
    m.update(cifrado)
    return m.digest()


def _firma_sello(nonce, cifrado, contexto):
    c = str(contexto).encode("utf-8")
    m = hmac.new(_clave(b"sello-mac"), MAGIA_SELLO + struct.pack(">I", len(c)) + c + nonce, hashlib.sha256)
    m.update(cifrado)
    return m.digest()


def sellar(datos, contexto, relleno=RELLENO_SELLO):
    """`datos` (JSON) → texto cifrado que se puede dejar a la vista (estado.json, salidas de Actions). Mismo cifrado que
    el paquete, pero sin atarlo a la ejecución: lo tiene que poder abrir la ronda siguiente. `contexto`: para qué es (el
    sello de otra cosa no vale)."""
    z = zlib.compress(json.dumps(datos, ensure_ascii=False).encode("utf-8"), 9)
    claro = struct.pack(">I", len(z)) + z
    claro += bytes(-len(claro) % relleno)
    nonce = os.urandom(16)
    cifrado = _flujo(_clave(b"sello-cifrado"), nonce, claro)
    return base64.b64encode(MAGIA_SELLO + nonce + _firma_sello(nonce, cifrado, contexto) + cifrado).decode("ascii")


def abrir_sello(texto, contexto):
    """Lo que se selló, o FalloPaquete si lo han tocado, es de otra cosa o cambió la clave."""
    try:
        todo = base64.b64decode(str(texto or ""), validate=True)
    except ValueError:
        raise FalloPaquete("el texto sellado no se entiende") from None
    m = len(MAGIA_SELLO)
    nonce, firma, cifrado = todo[m:m + 16], todo[m + 16:m + 48], todo[m + 48:]
    if (todo[:m] != MAGIA_SELLO or len(firma) != 32
            or not hmac.compare_digest(firma, _firma_sello(nonce, cifrado, contexto))):
        raise FalloPaquete("el texto sellado no vale o está dañado")
    claro = _flujo(_clave(b"sello-cifrado"), nonce, cifrado)
    try:
        d = zlib.decompressobj()
        z = d.decompress(claro[4:4 + struct.unpack(">I", claro[:4])[0]], TOPE_SELLO)
        return json.loads(z)
    except (struct.error, zlib.error, ValueError):
        raise FalloPaquete("el texto sellado no se entiende") from None


def cerrar(carpeta, archivo, contexto):
    """Mete los archivos de `carpeta` en `archivo`, cifrado. `contexto`: el vídeo («_oculto» o su id)."""
    nombres = sorted(n for n in os.listdir(carpeta) if NOMBRES.fullmatch(n))
    if "publicar.json" not in nombres:
        raise FalloPaquete("no hay nada que publicar en la carpeta")
    indice, cuerpo = [], bytearray()
    for n in nombres:
        with open(os.path.join(carpeta, n), "rb") as f:
            d = f.read()
        indice.append([n, len(d)])
        cuerpo += d
    cab = json.dumps(indice).encode("utf-8")
    claro = struct.pack(">I", len(cab)) + cab + bytes(cuerpo)
    claro += bytes(-len(claro) % RELLENO)
    nonce = os.urandom(16)
    cifrado = _flujo(_clave(b"cifrado"), nonce, claro)
    os.makedirs(os.path.dirname(os.path.abspath(archivo)), exist_ok=True)
    with open(archivo, "wb") as f:
        f.write(MAGIA + nonce + _firma(nonce, cifrado, contexto) + cifrado)


def abrir(archivo, carpeta, contexto):
    """Comprueba y descifra `archivo` en `carpeta` (vaciada antes). FalloPaquete si no es el de esta ejecución y este
    vídeo, si lo han tocado o si lleva algo que no es del paquete."""
    try:
        if os.path.getsize(archivo) > TOPE:
            raise FalloPaquete("el paquete es demasiado grande")
        with open(archivo, "rb") as f:
            todo = f.read()
    except OSError as ex:
        raise FalloPaquete(f"no se pudo leer el paquete ({type(ex).__name__})") from None
    m = len(MAGIA)
    nonce, firma, cifrado = todo[m:m + 16], todo[m + 16:m + 48], todo[m + 48:]
    if todo[:m] != MAGIA or len(firma) != 32 or not hmac.compare_digest(firma, _firma(nonce, cifrado, contexto)):
        raise FalloPaquete("el paquete no es de esta ejecución o está dañado")
    claro = _flujo(_clave(b"cifrado"), nonce, cifrado)
    try:
        n = struct.unpack(">I", claro[:4])[0]
        indice = [(str(a), int(b)) for a, b in json.loads(claro[4:4 + n])]
    except (struct.error, ValueError, TypeError):
        raise FalloPaquete("el paquete no se entiende") from None
    pos, vistos = 4 + n, set()
    for nombre, tam in indice:
        if not NOMBRES.fullmatch(nombre) or nombre in vistos or tam < 0 or pos + tam > len(claro):
            raise FalloPaquete("el paquete lleva algo que no debe")
        vistos.add(nombre)
        pos += tam
    shutil.rmtree(carpeta, ignore_errors=True)
    os.makedirs(carpeta)
    pos = 4 + n
    for nombre, tam in indice:
        with open(os.path.join(carpeta, nombre), "wb") as f:
            f.write(claro[pos:pos + tam])
        pos += tam
