"""El vídeo original: su audio (por el proxy de casa, nunca sin él), lo que se dice (Whisper) y la miniatura.

- Toda llamada a YouTube con yt-dlp pasa por YT_PROXY (omv-yt-proxy por Tailscale). Sin él, falla cerrado.
- Lo que se dice sale de Whisper (Groq, whisper-large-v3-turbo, gratis) sobre ese audio: frases limpias, con
  puntuación y tiempos, mejor base para traducir y doblar que los subtítulos automáticos de YouTube, que van en
  trozos de 2 s que se repiten. La pista lleva el glosario del canal para que escriba bien los términos.
"""
import glob
import os
import re
import shutil
import subprocess

from . import red

GROQ_AUDIO = "https://api.groq.com/openai/v1/audio/transcriptions"
MINIATURAS = ("maxresdefault", "sddefault", "hqdefault")
INVENTADAS = re.compile(r"amara\.org|subt[ií]tulos (?:realizados|hechos|por) |subtitulado por|^\W*$", re.I)


class FalloFuente(Exception):
    pass


def proxy():
    return os.environ.get("YT_PROXY", "").strip()


def _ytdlp(args, timeout=1800):
    if not shutil.which("yt-dlp"):
        raise FalloFuente("no hay yt-dlp")
    if not proxy():                                 # nunca a YouTube desde GitHub sin pasar por casa
        raise FalloFuente("falta el proxy de casa (YT_PROXY): no llamo a YouTube sin él")
    cmd = ["yt-dlp", "--proxy", proxy(), "--js-runtimes", "node", "--no-warnings", "--no-progress",
           "--retries", "5", "--fragment-retries", "10", *args]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode:
        lineas = ((p.stderr or "") + "\n" + (p.stdout or "")).splitlines()
        errores = [x for x in lineas if "ERROR" in x[:20]]
        raise FalloFuente(red.sin_urls(" | ".join(errores[-2:])[:400] or f"yt-dlp terminó con código {p.returncode}"))


def bajar_audio(yt_id, carpeta):
    """El audio original del vídeo (lo mejor que haya, solo audio) → ruta del archivo."""
    _ytdlp(["-f", "ba/b", "-o", os.path.join(carpeta, "original.%(ext)s"), f"https://www.youtube.com/watch?v={yt_id}"])
    hechos = [x for x in glob.glob(os.path.join(carpeta, "original.*")) if not x.endswith((".part", ".ytdl"))]
    if not hechos:
        raise FalloFuente("yt-dlp no dejó el audio")
    return hechos[0]


def a_wav(entrada, salida, tasa=24000):
    """Audio mono PCM a `tasa` (para mezclar en numpy)."""
    p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", entrada, "-vn",
                        "-ac", "1", "-ar", str(tasa), "-c:a", "pcm_s16le", salida], capture_output=True, text=True,
                       timeout=1800)
    if p.returncode or not os.path.exists(salida):
        raise FalloFuente("ffmpeg no pudo pasar el audio a WAV: " + (p.stderr or "")[-160:])
    return salida


def miniatura(yt_id, carpeta):
    """La miniatura del vídeo (i.ytimg.com, imagen pública) → ruta, o "" si no hay."""
    for nombre in MINIATURAS:
        r = red.pedir(f"https://i.ytimg.com/vi/{yt_id}/{nombre}.jpg", timeout=30)
        if r.ok and len(r.cuerpo) > 5000:           # (la «no hay» de YouTube es una imagen gris diminuta)
            ruta = os.path.join(carpeta, "miniatura.jpg")
            with open(ruta, "wb") as f:
                f.write(r.cuerpo)
            return ruta
    return ""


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
                       capture_output=True, text=True, timeout=60)
    try:
        return float(p.stdout.strip())
    except ValueError:
        return 0.0


def pista_whisper(glosario):
    return ", ".join(glosario[:24]) + "."


def _es_la_pista(texto, pista, sin_voz=0.0):
    """¿Es la propia pista repetida por Whisper en un silencio? Solo si casi todo (80 %) son palabras de la pista y
    son 5 o más, o si además Whisper dice que casi no hay voz: «PS5 Jailbreak con GoldHEN» es una frase de verdad."""
    t = set(re.findall(r"\w+", texto.lower()))
    p = set(re.findall(r"\w+", pista.lower()))
    if not t or len(t & p) < 0.8 * len(t):
        return False
    return len(t) >= 5 or (sin_voz > 0.5 and len(t) >= 2)


def transcribir(audio, carpeta, glosario=(), registro=print, trozo_s=1200):
    """[(inicio, fin, texto)] de lo que se dice, con Whisper en trozos de 20 min (Groq gratis: 25 MB por archivo).
    Lanza FalloFuente si no hay clave o falla algún trozo (a medias, el doblaje saldría cojo)."""
    import time
    clave = os.environ.get("GROQ_API_KEY", "").strip()
    if not clave:
        raise FalloFuente("falta GROQ_API_KEY (Whisper)")
    for x in glob.glob(os.path.join(carpeta, "voz_*.mp3")):
        os.remove(x)
    p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", audio, "-vn",
                        "-ac", "1", "-ar", "16000", "-b:a", "32k", "-f", "segment", "-segment_time", str(trozo_s),
                        "-reset_timestamps", "1", os.path.join(carpeta, "voz_%03d.mp3")],
                       capture_output=True, text=True, timeout=1800)
    trozos = sorted(glob.glob(os.path.join(carpeta, "voz_*.mp3")))
    if p.returncode or not trozos:
        raise FalloFuente("no se pudo sacar el audio para Whisper")
    pista = pista_whisper(list(glosario))
    frases, desde = [], 0.0
    for k, archivo in enumerate(trozos):
        cuerpo, tipo = _multipart([("model", "whisper-large-v3-turbo"), ("language", "es"), ("temperature", "0"),
                                   ("response_format", "verbose_json"), ("prompt", pista)], archivo)
        for intento in range(3):
            r = red.pedir(GROQ_AUDIO, timeout=300, datos=cuerpo,
                          cabeceras={"Authorization": "Bearer " + clave, "Content-Type": tipo})
            if (r.status == 429 or r.status >= 500 or r.status == 0) and intento < 2:
                try:
                    espera = min(90.0, float(r.cabecera("retry-after") or 20))
                except ValueError:
                    espera = 20.0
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
        desde += _duracion(archivo) or trozo_s     # (lo real, no 20 min justos)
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
