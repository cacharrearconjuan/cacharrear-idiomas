"""Peticiones HTTP con la librería estándar (sin dependencias).

`pedir()` devuelve siempre un `Resp`; nunca lanza excepciones de red (status 0 =
no hubo respuesta). En las pruebas se sustituye `FALSO` por una función
(url, cabeceras, datos, metodo) -> Resp.
"""
import gzip
import io
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass, field

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
MAX_BYTES = 25 * 1024 * 1024
FALSO = None          # pruebas: función(url, cabeceras, datos, metodo) -> Resp


class _SinRedirecciones(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _SinClavesFuera(urllib.request.HTTPRedirectHandler):
    """Sigue las redirecciones, pero a otro servidor (o de https a http) no le manda las claves de las cabeceras."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        nueva = super().redirect_request(req, fp, code, msg, headers, newurl)
        if nueva is not None and _origen(nueva.full_url) != _origen(req.full_url):
            for donde in (nueva.headers, nueva.unredirected_hdrs):
                for k in [k for k in donde if CON_CLAVE.search(k)]:
                    del donde[k]
        return nueva


CON_CLAVE = re.compile(r"authorization|cookie|token|key|secret", re.I)


_TIEMPO = r"(?:(\d+)h)?(?:(\d+)m(?!s))?(?:(\d+(?:\.\d+)?)(ms|s))?"


def _duracion_texto(t):
    """Segundos de «45», «45s», «12m34.5s», «1h2m3s» o «450ms»; None si no es eso."""
    t = str(t or "").strip().lower()
    if re.fullmatch(r"\d{1,9}(?:\.\d+)?", t):
        return float(t)
    m = re.fullmatch(_TIEMPO, t)
    if not t or not m:
        return None
    h, mi, s, u = m.groups()
    return int(h or 0) * 3600 + int(mi or 0) * 60 + float(s or 0) / (1000 if u == "ms" else 1)


def segundos_espera(r):
    """Lo que pide esperar un 429: lo mayor entre la cabecera Retry-After y lo que diga el mensaje («try again in
    12m34.5s» de Groq, «retryDelay: 37s» de Google). None si no dice nada que se entienda. Un día, como mucho."""
    m = re.search(r'(?:retryDelay"?\s*:\s*"?|try again in\s+)([0-9][0-9hms.]*)', r.texto or "", re.I)
    vistos = [_duracion_texto(r.cabecera("retry-after")), _duracion_texto(m.group(1).rstrip(".")) if m else None]
    vistos = [x for x in vistos if x is not None]
    return min(86400.0, max(vistos)) if vistos else None


def _origen(url):
    u = urllib.parse.urlsplit(url)
    return u.scheme, u.hostname, u.port or {"http": 80, "https": 443}.get(u.scheme)


def _leer_con_tope(stream, max_bytes):
    datos = stream.read(max_bytes + 1)
    if len(datos) > max_bytes:
        return b"", True
    return datos, False


def _descomprimir_gzip(datos, max_bytes):
    if not datos:
        return b"", ""
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(datos)) as gz:
            out = gz.read(max_bytes + 1)
    except (OSError, EOFError, zlib.error) as e:
        return b"", f"gzip inválido ({type(e).__name__})"
    if len(out) > max_bytes:
        return b"", "respuesta demasiado grande"
    return out, ""


def _es_gzip(headers):
    if not headers:
        return False
    for k, v in headers.items():
        if k.lower() == "content-encoding" and "gzip" in str(v).lower():
            return True
    return False


@dataclass
class Resp:
    status: int = 0
    cuerpo: bytes = b""
    url: str = ""
    error: str = ""
    cabeceras: dict = field(default_factory=dict)

    @property
    def texto(self):
        return self.cuerpo.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.cuerpo.decode("utf-8", "replace"))

    @property
    def ok(self):
        return 200 <= self.status < 300

    def cabecera(self, nombre):
        nombre = nombre.lower()
        for k, v in self.cabeceras.items():
            if k.lower() == nombre:
                return v
        return ""


def pedir(url, timeout=30, cabeceras=None, datos=None, metodo=None, form=None,
          max_bytes=MAX_BYTES, seguir_redirecciones=True):
    """`datos`: dict (se manda como JSON) o bytes. `form`: dict para x-www-form-urlencoded."""
    c = {"User-Agent": UA, "Accept-Encoding": "gzip"}
    if cabeceras:
        c.update(cabeceras)
    cuerpo = None
    if form is not None:
        cuerpo = urllib.parse.urlencode(form).encode()
        c.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif datos is not None:
        cuerpo = datos if isinstance(datos, (bytes, bytearray)) else json.dumps(datos).encode()
        c.setdefault("Content-Type", "application/json")
    if FALSO is not None:
        return FALSO(url, c, cuerpo, metodo or ("POST" if cuerpo is not None else "GET"))
    try:
        req = urllib.request.Request(url, data=cuerpo, headers=c, method=metodo)
        abrir = urllib.request.build_opener(_SinClavesFuera() if seguir_redirecciones else _SinRedirecciones()).open
        with abrir(req, timeout=timeout) as f:
            b, grande = _leer_con_tope(f, max_bytes)
            if grande:
                return Resp(0, b"", url, "respuesta demasiado grande")
            if b and _es_gzip(f.headers):   # (un 204 llega vacío)
                b, err_gz = _descomprimir_gzip(b, max_bytes)
                if err_gz:
                    return Resp(0, b"", url, err_gz)
            return Resp(f.status, b, f.geturl(), cabeceras=dict(f.headers))
    except urllib.error.HTTPError as e:
        b = b""
        try:
            b, grande = _leer_con_tope(e, max_bytes)
            if grande:
                b = b""
            elif b and _es_gzip(e.headers):
                b, err_gz = _descomprimir_gzip(b, max_bytes)
                if err_gz:
                    b = b""
        except Exception:
            b = b""
        return Resp(e.code, b, url, f"HTTP {e.code}", dict(e.headers or {}))
    except urllib.error.URLError as e:          # no llegó a conectar
        return Resp(0, b"", url, f"URLError: {type(e.reason).__name__}")
    except Exception as e:  # tiempo agotado leyendo, conexión cortada, URL mal formada...
        return Resp(0, b"", url, f"{type(e).__name__}")


# Lo único del entorno que ven yt-dlp, ffmpeg y ffprobe (nunca las claves de YouTube, Telegram, Gemini ni Groq). El
# proxy y los PO tokens van como argumentos, no por aquí; LD_LIBRARY_PATH y pythonLocation los pone setup-python
ENTORNO = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TEMP", "TMP", "TZ", "LD_LIBRARY_PATH",
           "pythonLocation", "VIRTUAL_ENV", "SSL_CERT_FILE", "SSL_CERT_DIR", "XDG_CACHE_HOME", "SYSTEMROOT")


def entorno_minimo():
    """El `env=` de los programas externos: solo lo de ENTORNO."""
    return {k: os.environ[k] for k in ENTORNO if k in os.environ}


def sin_urls(texto):
    """Quita de un mensaje de error las direcciones enteras (las de googlevideo llevan la IP de casa y
    firmas): deja solo el nombre del servidor. Para Telegram, el estado y los registros públicos."""
    t = re.sub(r"https?://([^/\s)\]]+)[^\s)\]]*", r"\1/…", str(texto))
    t = re.sub(r"/bot\d+:[A-Za-z0-9_-]+", "/bot<token>", t)
    t = re.sub(r"([?&](?:key|api_key|access_token)=)[^&\s\"'<>]+", r"\1<key>", t, flags=re.I)
    t = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "x.x.x.x", t)
    def tapar(m):
        s = m.group(0)
        if _es_ipv6(s):
            return "x:x::x"
        if s.startswith(":") and not s.startswith("::") and _es_ipv6(s[1:]):   # («addr:2001:db8:…»)
            return ":x:x::x"
        return s
    return IPV6.sub(tapar, t)


# IPv6 (la de casa también puede salir así): candidatos de cifras hex y «:», que luego mira _es_ipv6
IPV6 = re.compile(r"(?<![0-9A-Za-z.])[0-9A-Fa-f:]{2,40}(?![0-9A-Za-z:])")


def _es_ipv6(t):
    """¿Una IPv6 de verdad? Grupos de 1-4 cifras hex, con «::» o al menos 4 grupos. Nunca una hora o un tiempo de
    capítulo («00:00:00», «01:23:45») ni «archivo.py:123:»."""
    if t.count(":") < 2 or ":::" in t:
        return False
    grupos = t.split(":")
    if any(len(g) > 4 for g in grupos):
        return False
    if "::" in t:
        return t.count("::") == 1 and sum(1 for g in grupos if g) >= 1
    if not all(grupos) or len(grupos) < 4:
        return False
    return not re.fullmatch(r"\d{1,2}(?::\d{2}){1,3}", t)
