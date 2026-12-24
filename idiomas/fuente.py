"""El vídeo original: su audio (por el proxy de casa, nunca sin él) y lo que se dice (Whisper).

- Toda llamada a YouTube con yt-dlp pasa por YT_PROXY (omv-yt-proxy por Tailscale). Sin él, falla cerrado.
- Lo que se dice sale de Whisper (Groq, whisper-large-v3-turbo, gratis) sobre ese audio: frases limpias, con
  puntuación y tiempos, mejor base para traducir y doblar que los subtítulos automáticos de YouTube, que van en
  trozos de 2 s que se repiten. La pista lleva el glosario del canal para que escriba bien los términos.
"""
import contextlib
import glob
import json
import os
import re
import shutil
import subprocess
import threading
import time

from . import red

GROQ_AUDIO = "https://api.groq.com/openai/v1/audio/transcriptions"
INVENTADAS = re.compile(r"amara\.org|subt[ií]tulos (?:realizados|hechos|por) |subtitulado por|^\W*$", re.I)


# Whisper gratis en Groq: 1800 s de audio por hora y 7200 por día (y 25 MB por archivo). En trozos de 10 min caben tres
# por hora, y lo que ya salió no se vuelve a pedir
TROZO_S = 600
CUPO_HORA_S = 1800
ESPERA_CORTA_S = 15 * 60                            # hasta aquí se espera en el mismo trabajo (si cabe)
SIN_DATO_S = (60, 180)                              # si Groq no dice cuánto esperar


class FalloFuente(Exception):
    pass


class CupoWhisper(FalloFuente):
    """Groq pide esperar más de lo que cabe en este trabajo. `progreso`: lo ya transcrito, para seguir otro día u otra
    ronda (transcribir(…, previo=progreso)); `espera`: segundos hasta que merezca la pena seguir."""
    def __init__(self, texto, progreso, espera):
        super().__init__(texto)
        self.progreso, self.espera = progreso, espera


def proxy():
    return os.environ.get("YT_PROXY", "").strip()


def pot_url():
    """El servidor de PO tokens (bgutil-ytdlp-pot-provider) junto al proxy de casa, si respondió."""
    return os.environ.get("YT_POT_URL", "").strip()


@contextlib.contextmanager
def _puente_pot(destino, stats=None):
    """Puente HTTP en 127.0.0.1 hacia el servidor de PO tokens, solo mientras corre yt-dlp. Quita del cuerpo de cada
    POST el campo «proxy» que el plugin le añade siempre (el --proxy de yt-dlp): en el OMV esa dirección no se alcanza
    desde el contenedor y el tinyproxy solo deja pasar a YouTube; el servidor sale directo por la conexión de casa.
    Hacia el OMV va directo por Tailscale (sin proxy). Nunca registra el token ni la dirección. Da "" si no hay
    `destino`; si no, la URL local que hay que pasarle a yt-dlp. `stats` (dict): pings, pedidos, proxy_quitado,
    tokens_ok."""
    if not destino:
        yield ""
        return
    import http.server
    import urllib.error
    import urllib.request
    if stats is None:
        stats = {}
    for k in ("pings", "pedidos", "proxy_quitado", "tokens_ok"):
        stats.setdefault(k, 0)
    base = destino.rstrip("/")
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    candado = threading.Lock()

    class Puente(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):                  # (nada a stderr: ni rutas ni direcciones)
            pass

        def _reenviar(self, cuerpo=None):
            es_pot = self.path.startswith("/get_pot")
            if es_pot:
                with candado:
                    stats["pedidos"] += 1
            cab = {"Content-Type": self.headers.get("Content-Type") or "application/json"} if cuerpo is not None else {}
            pet = urllib.request.Request(base + self.path, data=cuerpo, headers=cab, method=self.command)
            try:
                with op.open(pet, timeout=45) as r:
                    codigo, datos, tipo = r.status, r.read(), r.headers.get("Content-Type")
            except urllib.error.HTTPError as ex:
                codigo, datos, tipo = ex.code, ex.read() or b"{}", ex.headers.get("Content-Type") if ex.headers else None
            except Exception:  # noqa: BLE001  (OMV inalcanzable: yt-dlp sigue sin PO token)
                codigo, datos, tipo = 502, b"{}", "application/json"
            if es_pot and codigo == 200:
                try:
                    token = (json.loads(datos) or {}).get("poToken")
                except (ValueError, AttributeError):
                    token = None
                if isinstance(token, str) and token.strip():
                    with candado:
                        stats["tokens_ok"] += 1
            self.send_response(codigo)
            self.send_header("Content-Type", tipo or "application/json")
            self.send_header("Content-Length", str(len(datos)))
            self.end_headers()
            self.wfile.write(datos)

        def _ruta_valida(self):
            if self.path.split("?")[0] in ("/ping", "/get_pot"):
                return True
            self.send_response(404)                 # (solo lo que usa el plugin)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False

        def do_GET(self):
            if not self._ruta_valida():
                return
            if self.path.startswith("/ping"):           # (el plugin cargó y llegó al puente)
                with candado:
                    stats["pings"] += 1
            self._reenviar()

        def do_POST(self):
            if not self._ruta_valida():
                return
            try:
                largo = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                largo = -1
            if not 0 <= largo <= 1024 * 1024:       # (como mucho 1 MB)
                self.close_connection = True
                self.send_response(413)
                self.send_header("Connection", "close")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            cuerpo = self.rfile.read(largo)
            try:
                datos = json.loads(cuerpo or b"null")
            except ValueError:
                datos = None
            if isinstance(datos, dict) and "proxy" in datos:
                datos.pop("proxy")
                with candado:
                    stats["proxy_quitado"] += 1
                cuerpo = json.dumps(datos).encode("utf-8")
            self._reenviar(cuerpo)

    class Servidor(http.server.ThreadingHTTPServer):
        daemon_threads = True

    srv = Servidor(("127.0.0.1", 0), Puente)
    hilo = threading.Thread(target=srv.serve_forever, daemon=True)
    hilo.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()


def lineas_pot(texto, maximo=6):
    """De la salida de `yt-dlp -v`, solo las líneas de PO tokens, sin direcciones ni nada con pinta de token."""
    out = []
    for linea in (texto or "").splitlines():
        if "PO Token Providers:" in linea or "[pot" in linea:
            linea = re.sub(r"[A-Za-z0-9_-]{32,}", "<token>", red.sin_urls(linea.strip()))
            out.append(linea[:200])
            if len(out) >= maximo:
                break
    return out


def _ytdlp(args, timeout=1800, stats_pot=None):
    """Lanza yt-dlp (siempre por el proxy de casa) y devuelve el proceso terminado; FalloFuente si falla."""
    if not shutil.which("yt-dlp"):
        raise FalloFuente("no hay yt-dlp")
    if not proxy():                                 # nunca a YouTube desde GitHub sin pasar por casa
        raise FalloFuente("falta el proxy de casa (YT_PROXY): no llamo a YouTube sin él")
    # (pocos reintentos y con calma: cada uno sale por la conexión de casa, y YouTube pide «no soy un robot»
    #  si ve muchas peticiones seguidas)
    cmd = ["yt-dlp", "--proxy", proxy(), "--js-runtimes", "node", "--no-warnings", "--no-progress",
           "--retries", "2", "--fragment-retries", "5", "--extractor-retries", "1", "--sleep-requests", "2"]
    try:
        # (PO tokens por el puente local, que quita el «proxy» del cuerpo; yt-dlp sigue con --proxy para YouTube)
        with _puente_pot(pot_url(), stats_pot) as pot_local:
            if pot_local:
                cmd += ["--extractor-args", f"youtubepot-bgutilhttp:base_url={pot_local}"]
            args = list(args)
            if args and args[-1].startswith("https://"):   # (la dirección, tras «--»: nunca se lee como opción)
                args = args[:-1] + ["--", args[-1]]
            p = subprocess.run(cmd + args, capture_output=True, text=True, timeout=timeout,
                               env=red.entorno_minimo())
    except subprocess.TimeoutExpired:            # (sin el comando: lleva el proxy, el PO token y el vídeo)
        raise FalloFuente("tiempo agotado en yt-dlp") from None
    if p.returncode:
        lineas = ((p.stderr or "") + "\n" + (p.stdout or "")).splitlines()
        errores = [x for x in lineas if "ERROR" in x[:20]]
        raise FalloFuente(red.sin_urls(" | ".join(errores[-2:])[:400] or f"yt-dlp terminó con código {p.returncode}"))
    return p


_RE_BLOQUEO_YT = re.compile(
    r"not a bot|page needs to be reloaded|Too Many|\b429\b|"
    r"Requested format is not available|Only images are available", re.I)
_RE_NO_REINTENTAR_MWEB = re.compile(
    r"tiempo agotado|timed out|Tunnel connection failed|ProxyError|Connection refused|"
    r"Private video|Video unavailable|members-only|max-filesize|File is larger", re.I)


def bajar_audio(yt_id, carpeta):
    """El audio original del vídeo (solo audio, hasta 128 kbit/s) → ruta del archivo. Si YouTube no da el audio
    aparte (SABR, PO token), el formato 18 o un 360p como mucho, y nunca más de 250 MB: todo sale por la conexión
    de casa. Si falla por bloqueo/extracción y hay PO tokens configurados, reintenta una vez con mweb."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", str(yt_id or "")):
        raise FalloFuente("eso no es un id de vídeo de YouTube")
    args = ["-f", "ba[abr<=128]/ba/18/b[height<=360]", "--max-filesize", "250M", "--no-playlist",
            "-o", os.path.join(carpeta, "original.%(ext)s"), f"https://www.youtube.com/watch?v={yt_id}"]
    try:
        _ytdlp(args)
    except FalloFuente as ex:
        msg = str(ex)
        if not pot_url() or _RE_NO_REINTENTAR_MWEB.search(msg) or not _RE_BLOQUEO_YT.search(msg):
            raise
        for x in glob.glob(os.path.join(carpeta, "original.*")):
            try:
                os.remove(x)
            except OSError:
                pass
        _ytdlp(["--extractor-args", "youtube:player_client=mweb", *args])
    hechos = [x for x in glob.glob(os.path.join(carpeta, "original.*")) if not x.endswith((".part", ".ytdl"))]
    if not hechos:
        raise FalloFuente("yt-dlp no dejó el audio")
    return hechos[0]


def a_wav(entrada, salida, tasa=24000):
    """Audio mono PCM a `tasa` (para mezclar en numpy)."""
    try:
        p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", entrada, "-vn",
                            "-ac", "1", "-ar", str(tasa), "-c:a", "pcm_s16le", salida], capture_output=True,
                           text=True, timeout=1800, env=red.entorno_minimo())
    except subprocess.TimeoutExpired:
        raise FalloFuente("tiempo agotado en ffmpeg (WAV)") from None
    if p.returncode or not os.path.exists(salida):
        raise FalloFuente("ffmpeg no pudo pasar el audio a WAV: " + (p.stderr or "")[-160:])
    return salida


def _multipart(campos, archivo):
    limite = "----idiomas" + os.urandom(12).hex()
    cuerpo = b"".join(f'--{limite}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                      for k, v in campos)
    with open(archivo, "rb") as f:
        cuerpo += (f'--{limite}\r\nContent-Disposition: form-data; name="file"; filename="audio.mp3"\r\n'
                   'Content-Type: audio/mpeg\r\n\r\n').encode() + f.read() + f"\r\n--{limite}--\r\n".encode()
    return cuerpo, "multipart/form-data; boundary=" + limite


def _duracion(archivo):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", archivo],
                       capture_output=True, text=True, timeout=60, env=red.entorno_minimo())
    try:
        return float(p.stdout.strip())
    except ValueError:
        return 0.0


def pista_whisper(glosario):
    """El glosario entero del canal (cabe de sobra en la pista de Whisper)."""
    return ", ".join(glosario) + "."


def _es_la_pista(texto, pista, sin_voz=0.0):
    """¿Es la propia pista repetida por Whisper en un silencio? Solo si casi todo (80 %) son palabras de la pista y
    son 5 o más, o si además Whisper dice que casi no hay voz: «PS5 Jailbreak con GoldHEN» es una frase de verdad."""
    t = set(re.findall(r"\w+", texto.lower()))
    # (de la pista, solo los nombres: «con», «y», «en» no cuentan, o «Payload Manager con GoldHEN y etaHEN», que es
    #  una frase de verdad, parecería la pista repetida)
    p = {w for w in re.findall(r"\w+", pista.lower()) if w not in ("con", "y", "en", "de", "la", "el")}
    if not t or len(t & p) < 0.8 * len(t):
        return False
    return len(t) >= 5 or (sin_voz > 0.5 and len(t) >= 2)


def _previo_vale(previo, reales, trozo_s):
    """¿El progreso guardado es de este mismo audio, partido igual? (se vuelve a bajar, y el vídeo pudo recortarse)"""
    try:
        n, partes = int(previo["trozos"]), [float(x) for x in previo["duraciones"]]
        return (float(previo["trozo_s"]) == trozo_s and 0 < n <= len(reales) == len(partes)
                and all(a and abs(a - b) <= 1.0 for a, b in zip(reales, partes))
                and all(len(f) == 3 for f in previo["frases"]))
    except (KeyError, TypeError, ValueError):
        return False


def transcribir(audio, carpeta, glosario=(), registro=print, previo=None, limite=None, trozo_s=TROZO_S):
    """[(inicio, fin, texto)] de lo que se dice, con Whisper en trozos de `trozo_s`. Lanza FalloFuente si no hay clave o
    falla algún trozo (a medias, el doblaje saldría cojo). Con el cupo de Groq agotado espera lo que pida si es poco y
    acaba antes de `limite` (time.time()); si no, CupoWhisper con lo hecho, que se retoma pasándolo en `previo`."""
    clave = os.environ.get("GROQ_API_KEY", "").strip()
    if not clave:
        raise FalloFuente("falta GROQ_API_KEY (Whisper)")
    for x in glob.glob(os.path.join(carpeta, "voz_*.mp3")):
        os.remove(x)
    try:
        p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", audio, "-vn",
                            "-ac", "1", "-ar", "16000", "-b:a", "32k", "-f", "segment", "-segment_time",
                            str(trozo_s), "-reset_timestamps", "1", os.path.join(carpeta, "voz_%03d.mp3")],
                           capture_output=True, text=True, timeout=1800, env=red.entorno_minimo())
    except subprocess.TimeoutExpired:
        raise FalloFuente("tiempo agotado preparando el audio para la transcripción") from None
    trozos = sorted(glob.glob(os.path.join(carpeta, "voz_*.mp3")))
    if p.returncode or not trozos:
        raise FalloFuente("no se pudo sacar el audio para Whisper")
    pista = pista_whisper(list(glosario))
    frases, desde, hechos = [], 0.0, 0
    reales = [_duracion(x) for x in trozos]
    if previo and previo.get("trozos"):
        if _previo_vale(previo, reales, trozo_s):
            hechos = int(previo["trozos"])
            frases = [(float(a), float(b), str(t)) for a, b, t in previo["frases"]]
            registro(f"[whisper] sigo por el trozo {hechos + 1} de {len(trozos)}")
        else:
            registro("[whisper] lo guardado no cuadra con este audio: empiezo de cero")

    def aplazar(espera):
        falta = sum(d or trozo_s for d in reales[k:])
        # (que en la próxima quepa todo lo que se pueda: menos bajadas por la conexión de casa)
        espera = max(espera, 3600.0 * min(falta, CUPO_HORA_S) / CUPO_HORA_S)
        return CupoWhisper(f"cupo de Whisper (Groq) agotado en el trozo {k + 1} de {len(trozos)}",
                           {"trozos": k, "trozo_s": trozo_s, "duraciones": reales, "frases": frases}, espera)
    for k, archivo in enumerate(trozos):
        if k < hechos:
            desde += reales[k] or trozo_s
            continue
        cuerpo, tipo = _multipart([("model", "whisper-large-v3-turbo"), ("language", "es"), ("temperature", "0"),
                                   ("response_format", "verbose_json"), ("prompt", pista)], archivo)
        cupos = fallos = 0
        while True:
            r = red.pedir(GROQ_AUDIO, timeout=300, datos=cuerpo,
                          cabeceras={"Authorization": "Bearer " + clave, "Content-Type": tipo})
            if r.status == 429:
                pide = red.segundos_espera(r)
                if cupos >= 3 or (pide is None and cupos >= len(SIN_DATO_S)):
                    raise aplazar(pide or 1800.0)   # (dice una cosa y luego otra: en otra ronda)
                espera = max(1.0, pide + 2.0 if pide is not None else float(SIN_DATO_S[cupos]))
                if espera > ESPERA_CORTA_S + 2 or (limite and time.time() + espera > limite):
                    raise aplazar(espera)
                cupos += 1
                registro(f"[whisper] cupo de Groq agotado en el trozo {k + 1}; espero {espera:.0f} s")
                time.sleep(espera)
                continue
            if (r.status >= 500 or r.status == 0) and fallos < 2:
                fallos += 1
                espera = min(90.0, red.segundos_espera(r) or 20.0)
                registro(f"[whisper] HTTP {r.status} en el trozo {k + 1}; reintento en {espera:.0f} s")
                time.sleep(espera)
                continue
            break
        if not r.ok:
            raise FalloFuente(f"Whisper: HTTP {r.status} en el trozo {k + 1} de {len(trozos)}")
        try:
            segmentos = r.json().get("segments") or []
        except ValueError:
            segmentos = []
        for s in segmentos:
            texto = " ".join(str(s.get("text") or "").split())
            nsp = float(s.get("no_speech_prob") or 0)
            if not texto or INVENTADAS.search(texto) or nsp > 0.8 or _es_la_pista(texto, pista, nsp):
                continue
            frases.append((round(desde + float(s.get("start") or 0), 2), round(desde + float(s.get("end") or 0), 2),
                           texto))
        desde += reales[k] or trozo_s              # (lo real, no 10 min justos)
    registro(f"[whisper] {len(frases)} trozos de voz, {sum(len(t.split()) for _, _, t in frases)} palabras")
    return frases


def limpiar(segmentos):
    """En orden, sin trozos de duración cero o invertidos y sin solapes (Whisper a veces repite tiempos)."""
    out = []
    for a, b, t in sorted(segmentos, key=lambda x: (x[0], x[1])):
        if out and a < out[-1][1]:
            a = out[-1][1]
        if b - a > 0.05:
            out.append((round(a, 2), round(b, 2), t))
    return out


def agrupar(segmentos, max_s=8.0, pausa=0.6):
    """Frases naturales de unos 3-8 s: se juntan los trozos seguidos (menos de `pausa` s entre ellos) mientras
    el anterior no acabe en punto y no pase de `max_s`. Así la traducción y la voz no van a saltos."""
    out = []
    for a, b, t in limpiar(segmentos):
        if out:
            pa, pb, pt = out[-1]
            if a - pb < pausa and b - pa <= max_s and not re.search(r"[.?!…]$", pt):
                out[-1] = (pa, b, pt + " " + t)
                continue
        out.append((a, b, t))
    return [{"id": k, "ini": a, "fin": b, "texto": t} for k, (a, b, t) in enumerate(out, 1)]
