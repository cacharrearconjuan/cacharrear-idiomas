"""Doblaje: una voz por idioma (edge-tts, voces neuronales de Microsoft gratis y sin clave) frase a frase,
colocada en el segundo en que Juan dice esa frase, y el sonido original solo en las pausas largas.

- Cada frase se sintetiza aparte; se le quita el silencio del principio y del final y, si no cabe hasta la
  frase siguiente, se acelera como mucho ×1,24 (más suena a ardilla). Si aun así no cabe, la siguiente espera
  (empieza un poco más tarde) en vez de pisarse; en la siguiente pausa larga se vuelve a cuadrar.
- La mezcla se hace en numpy (muestras), no con un filtro de ffmpeg con cientos de entradas: con vídeos de
  más de 150 frases no hay límites de argumentos ni de memoria que reventar.
- Del audio original solo se oye lo que hay en las pausas sin voz de más de 1,5 s (clics, música de la intro,
  un pitido), con rampas de 80 ms: la voz en español nunca suena por debajo del doblaje.
- Al final, -14 LUFS (lo que normaliza YouTube) y AAC a 96 kbit/s y 48 kHz.
"""
import asyncio
import os
import subprocess
import wave

import numpy as np

TTS = None          # pruebas: función(texto, voz, ruta_mp3) que deja el mp3; si no, edge-tts


class FalloDoblaje(Exception):
    pass


def _edge(texto, voz, ruta):
    import edge_tts  # noqa: WPS433 (solo hace falta en Actions)

    async def una():
        await edge_tts.Communicate(texto, voz).save(ruta)
    asyncio.run(una())


def sintetizar(textos, voz, carpeta, simultaneas=4, registro=print):
    """[ruta mp3 o None] de cada texto, con `simultaneas` a la vez y 3 intentos por frase."""
    from concurrent.futures import ThreadPoolExecutor
    import time
    hacer = TTS or _edge
    os.makedirs(carpeta, exist_ok=True)

    def una(k):
        t = " ".join(str(textos[k] or "").split())
        if not t:
            return None
        ruta = os.path.join(carpeta, f"tts_{k:04d}.mp3")
        for intento in range(3):
            try:
                hacer(t, voz, ruta)
                if os.path.exists(ruta) and os.path.getsize(ruta) > 200:
                    return ruta
            except Exception as ex:  # noqa: BLE001 (servicio externo: cualquier fallo se reintenta)
                if intento == 2:
                    registro(f"[voz] frase {k + 1}: {type(ex).__name__}")
            time.sleep(2 * (intento + 1))
        return None
    with ThreadPoolExecutor(max_workers=max(1, int(simultaneas))) as ex:
        rutas = list(ex.map(una, range(len(textos))))
    fallan = sum(1 for t, r in zip(textos, rutas) if str(t or "").strip() and not r)
    if fallan > max(2, len(textos) // 20):
        raise FalloDoblaje(f"la voz falló en {fallan} de {len(textos)} frases")
    return rutas


def leer_wav(ruta):
    with wave.open(ruta, "rb") as w:
        datos = w.readframes(w.getnframes())
        return np.frombuffer(datos, dtype=np.int16).astype(np.float32) / 32768.0, w.getframerate()


def escribir_wav(ruta, muestras, tasa):
    a = np.clip(muestras, -1.0, 1.0)
    with wave.open(ruta, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(tasa)
        w.writeframes((a * 32767).astype(np.int16).tobytes())


RECORTAR = ("silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.03,areverse,"
            "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,areverse")


def preparar(mp3, disponible, tasa, atempo_max=1.24):
    """(muestras, tempo) de una frase: sin silencios en los bordes y, si no cabe en `disponible` s, acelerada
    (como mucho `atempo_max`)."""
    base = mp3 + ".wav"
    p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", mp3, "-af", RECORTAR,
                        "-ac", "1", "-ar", str(tasa), "-c:a", "pcm_s16le", base], capture_output=True, timeout=120)
    if p.returncode or not os.path.exists(base):
        raise FalloDoblaje("ffmpeg no pudo leer una frase de la voz")
    x, _ = leer_wav(base)
    dur = len(x) / tasa
    tempo = 1.0
    disponible = max(0.01, disponible)              # (con retraso acumulado, justo cuando más falta acelerar)
    if dur > disponible:
        tempo = min(float(atempo_max), dur / disponible)
        rapido = mp3 + ".r.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", base, "-af",
                        f"atempo={tempo:.3f}", "-ac", "1", "-ar", str(tasa), "-c:a", "pcm_s16le", rapido],
                       capture_output=True, timeout=120)
        if os.path.exists(rapido):
            x, _ = leer_wav(rapido)
    return x, tempo


def envolvente_fondo(frases, n, tasa, pausa_s=1.5, volumen=0.85, rampa_ms=80):
    """Ganancia del audio original, muestra a muestra: `volumen` en las pausas sin voz de más de `pausa_s` s
    (con rampas dentro de la pausa) y 0 donde habla Juan."""
    g = np.zeros(n, dtype=np.float32)
    bordes = [0.0] + [x for f in frases for x in (f["ini"], f["fin"])] + [n / tasa]
    rampa = max(1, int(tasa * rampa_ms / 1000))
    for k in range(0, len(bordes), 2):
        a, b = bordes[k], bordes[k + 1]
        if b - a < pausa_s:
            continue
        i, j = int(a * tasa), min(n, int(b * tasa))
        if j - i <= 2 * rampa:
            continue
        g[i:j] = volumen
        g[i:i + rampa] = np.linspace(0, volumen, rampa, dtype=np.float32)
        g[j - rampa:j] = np.linspace(volumen, 0, rampa, dtype=np.float32)
    return g


def mezclar(frases, clips, original, tasa, conf_audio, registro=print):
    """Pista doblada entera (muestras float) del largo de `original`. `clips`: [ruta mp3 o None] por frase."""
    n = len(original)
    voz = np.zeros(n, dtype=np.float32)
    libre = 0.0                                     # desde cuándo se puede empezar a hablar (fin de la anterior)
    hueco = float(conf_audio.get("hueco_min_s", 0.08))
    acelerados, retraso_max = 0, 0.0
    for k, (f, mp3) in enumerate(zip(frases, clips)):
        if not mp3:
            continue
        sig = frases[k + 1]["ini"] if k + 1 < len(frases) else n / tasa
        inicio = max(f["ini"], libre)
        x, tempo = preparar(mp3, sig - inicio - hueco, tasa, conf_audio.get("atempo_max", 1.24))
        acelerados += tempo > 1.0
        i = int(inicio * tasa)
        if i >= n:
            break
        x = x[:n - i]
        voz[i:i + len(x)] += x
        libre = inicio + len(x) / tasa + 0.05
        retraso_max = max(retraso_max, inicio - f["ini"])
    # Las frases sin voz doblada (sin traducir, o la voz falló) cuentan como pausa: ahí se oye a Juan, que es
    # mejor que un silencio o que su español leído por una voz extranjera
    con_voz = [f for f, c in zip(frases, clips) if c]
    fondo = original * envolvente_fondo(con_voz, n, tasa, conf_audio.get("pausa_fondo_s", 1.5),
                                        conf_audio.get("volumen_fondo", 0.85), conf_audio.get("rampa_ms", 80))
    registro(f"[voz] {sum(1 for c in clips if c)} frases colocadas; {acelerados} aceleradas; "
             f"retraso máximo {retraso_max:.1f} s")
    return voz + fondo


def exportar(muestras, tasa, salida, bitrate="96k"):
    """La pista final en .m4a (AAC, 48 kHz) a -14 LUFS."""
    tmp = salida + ".wav"
    escribir_wav(tmp, muestras, tasa)
    p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", tmp, "-af",
                        "loudnorm=I=-14:TP=-1.5:LRA=11", "-ar", "48000", "-c:a", "aac", "-b:a", bitrate,
                        "-movflags", "+faststart", salida], capture_output=True, text=True, timeout=1800)
    os.remove(tmp)
    if p.returncode or not os.path.exists(salida):
        raise FalloDoblaje("ffmpeg no pudo exportar el audio doblado: " + (p.stderr or "")[-160:])
    return salida


def doblar(frases, textos, voz, original_wav, carpeta, conf_audio, salida, registro=print):
    """Todo el doblaje de un idioma → ruta del .m4a."""
    os.makedirs(carpeta, exist_ok=True)
    original, tasa = leer_wav(original_wav)
    clips = sintetizar(textos, voz, carpeta, conf_audio.get("simultaneas_tts", 4), registro)
    pista = mezclar(frases, clips, original, tasa, conf_audio, registro)
    return exportar(pista, tasa, salida, conf_audio.get("bitrate", "96k"))
