"""Doblaje: una voz por idioma (edge-tts, voces neuronales de Microsoft gratis y sin clave) frase a frase,
colocada en el segundo en que Juan dice esa frase, y el sonido original solo en las pausas largas.

- Cada frase se sintetiza aparte; se le quita el silencio del principio y del final y, si no cabe hasta la
  frase siguiente, se acelera como mucho ×1,24 (más suena a ardilla). Si aun así no cabe, la siguiente espera
  (empieza un poco más tarde) en vez de pisarse; en la siguiente pausa larga se vuelve a cuadrar.
- La mezcla se hace en numpy (muestras), no con un filtro de ffmpeg con cientos de entradas: con vídeos de
  más de 150 frases no hay límites de argumentos ni de memoria que reventar.
- Del audio original solo se oye lo que hay en las pausas de más de 1,5 s en que ni habla Juan ni suena el
  doblaje (clics, música de la intro, un pitido), con rampas de 80 ms: la voz en español nunca suena debajo.
- Al final, -14 LUFS (lo que normaliza YouTube) y AAC mono a 48 kHz: 64 kbit/s (de sobra para voz) y 48 kbit/s si
  el vídeo pasa de 1 h, para que quepa en los 48 MB de Telegram (90 min ≈ 32 MB).
"""
import asyncio
import os
import subprocess
import wave

import numpy as np

from . import red

TTS = None          # pruebas: función(texto, voz, ruta_mp3) que deja el mp3; si no, edge-tts


class FalloDoblaje(Exception):
    pass


def _edge(texto, voz, ruta, tope=60):
    import edge_tts  # noqa: WPS433 (solo hace falta en Actions)

    async def una():
        await asyncio.wait_for(edge_tts.Communicate(texto, voz).save(ruta), timeout=tope)
    asyncio.run(una())


_VOCES = None


def voces_disponibles():
    """[{ShortName, Locale, Gender}] de edge-tts (una vez por ejecución)."""
    global _VOCES
    if _VOCES is None:
        import edge_tts  # noqa: WPS433
        _VOCES = list(asyncio.run(edge_tts.list_voices()))
    return _VOCES


def elegir_voz(preferida, registro=print):
    """La voz pedida si existe; si Microsoft la ha retirado, otra del mismo idioma y país (masculina si la hay)."""
    voces = voces_disponibles()
    if any(v.get("ShortName") == preferida for v in voces):
        return preferida
    local = "-".join(preferida.split("-")[:2])
    mismas = [v for v in voces if v.get("Locale") == local]
    if not mismas:
        raise FalloDoblaje(f"no hay ninguna voz de {local}")
    mismas.sort(key=lambda v: (v.get("Gender") != "Male", "Multilingual" not in v.get("ShortName", ""),
                               v.get("ShortName", "")))
    registro(f"[voz] {preferida} ya no existe: uso {mismas[0]['ShortName']}")
    return mismas[0]["ShortName"]


def sintetizar(textos, voz, carpeta, simultaneas=4, registro=print, corte=15):
    """[ruta mp3 o None] de cada texto, con `simultaneas` a la vez y 3 intentos por frase. Si fallan `corte`
    frases sin que haya salido ninguna (el servicio no responde desde aquí), se para ese idioma enseguida."""
    from concurrent.futures import ThreadPoolExecutor
    import threading
    import time
    hacer = TTS or _edge
    os.makedirs(carpeta, exist_ok=True)
    cuenta = {"bien": 0, "mal": 0, "seguidos": 0, "parar": False}
    tope = max(2, len(textos) // 20)                # con más fallos que esto el idioma ya no vale
    cerrojo = threading.Lock()

    def una(k):
        t = " ".join(str(textos[k] or "").split())
        if not t or cuenta["parar"]:
            return None
        ruta = os.path.join(carpeta, f"tts_{k:04d}.mp3")
        for intento in range(3):
            if cuenta["parar"]:
                return None
            try:
                hacer(t, voz, ruta)
                if os.path.exists(ruta) and os.path.getsize(ruta) > 200:
                    with cerrojo:
                        cuenta["bien"] += 1
                        cuenta["seguidos"] = 0
                    return ruta
            except Exception as ex:  # noqa: BLE001 (servicio externo: cualquier fallo se reintenta)
                if intento == 2:
                    registro(f"[voz] frase {k + 1}: {type(ex).__name__}")
            if intento < 2:
                time.sleep(2 * (intento + 1))
        with cerrojo:
            cuenta["mal"] += 1
            cuenta["seguidos"] += 1
            # Se para si fallan `corte` seguidas (p. ej. Microsoft bloquea la IP a mitad) o si ya son demasiadas
            if cuenta["seguidos"] >= corte or cuenta["mal"] > tope:
                cuenta["parar"] = True
        return None
    with ThreadPoolExecutor(max_workers=max(1, int(simultaneas))) as ex:
        rutas = list(ex.map(una, range(len(textos))))
    # Segunda pasada, de una en una y con calma, para las que Microsoft cortó («ConnectionClosedBeforeAudio» suele
    # ser por pedir varias a la vez): cada una que falte es un silencio en el doblaje
    faltan = [k for k, r in enumerate(rutas) if not r and str(textos[k] or "").strip()]
    if faltan and not cuenta["parar"] and len(faltan) <= max(2, len(textos) // 20) + 5:
        time.sleep(5)
        cuenta["seguidos"] = 0
        for k in faltan:
            # Ya estaba contada como fallo: si vuelve a fallar, una() la cuenta otra vez (sin contarla dos veces)
            with cerrojo:
                cuenta["mal"] -= 1
            rutas[k] = una(k)
        registro(f"[voz] segunda pasada: {sum(1 for k in faltan if rutas[k])} de {len(faltan)} recuperadas")
    fallan = sum(1 for t, r in zip(textos, rutas) if str(t or "").strip() and not r)
    if cuenta["parar"] and cuenta["mal"] <= tope:
        raise FalloDoblaje(f"la voz no responde ({corte} frases seguidas fallan)")
    if cuenta["parar"] or fallan > tope:
        raise FalloDoblaje(f"la voz falló en {fallan} de {len(textos)} frases")
    return rutas


def leer_wav(ruta):
    with wave.open(ruta, "rb") as w:
        datos = w.readframes(w.getnframes())
        return np.frombuffer(datos, dtype=np.int16).astype(np.float32) / 32768.0, w.getframerate()


def escribir_wav(ruta, muestras, tasa):
    """WAV mono de 16 bits, por bloques de 1 min (sin otra copia entera del audio en memoria)."""
    with wave.open(ruta, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(tasa)
        paso = tasa * 60
        for k in range(0, len(muestras), paso):
            w.writeframes((np.clip(muestras[k:k + paso], -1.0, 1.0) * 32767).astype(np.int16).tobytes())


RECORTAR = ("silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.03,areverse,"
            "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,areverse")


def decodificar(mp3, tasa):
    """La frase en .wav mono a `tasa`, sin silencios en los bordes → ruta. No depende de las demás frases: se hace
    en paralelo (mezclar)."""
    base = mp3 + ".wav"
    p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", mp3, "-af", RECORTAR,
                        "-ac", "1", "-ar", str(tasa), "-c:a", "pcm_s16le", base], capture_output=True, timeout=120,
                       env=red.entorno_minimo())
    if p.returncode or not os.path.exists(base):
        raise FalloDoblaje("ffmpeg no pudo leer una frase de la voz")
    return base


def preparar(mp3, disponible, tasa, atempo_max=1.24, base=None):
    """(muestras, tempo) de una frase: sin silencios en los bordes y, si no cabe en `disponible` s, acelerada
    (como mucho `atempo_max`). `base`: el .wav ya decodificado (si no, se decodifica aquí)."""
    base = base or decodificar(mp3, tasa)
    x, _ = leer_wav(base)
    dur = len(x) / tasa
    tempo = 1.0
    disponible = max(0.01, disponible)              # (con retraso acumulado, justo cuando más falta acelerar)
    if dur > disponible:
        tempo = min(float(atempo_max), dur / disponible)
        rapido = mp3 + ".r.wav"
        p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", base, "-af",
                            f"atempo={tempo:.3f}", "-ac", "1", "-ar", str(tasa), "-c:a", "pcm_s16le", rapido],
                           capture_output=True, timeout=120, env=red.entorno_minimo())
        if p.returncode == 0 and os.path.exists(rapido):
            x, _ = leer_wav(rapido)
        else:
            tempo = 1.0                             # (no se pudo acelerar: va tal cual)
    return x, tempo


def unir(intervalos):
    """Unión ordenada de intervalos (a, b)."""
    out = []
    for a, b in sorted((float(a), float(b)) for a, b in intervalos if b > a):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def envolvente_fondo(voz, n, tasa, pausa_s=1.5, volumen=0.85, rampa_ms=80):
    """Ganancia del audio original, muestra a muestra: `volumen` solo en los huecos de más de `pausa_s` s fuera de
    `voz` (intervalos donde habla Juan o suena el doblaje, unidos), con rampas dentro del hueco; 0 en el resto."""
    g = np.zeros(n, dtype=np.float32)
    bordes = [0.0] + [x for a, b in unir(voz) for x in (a, b)] + [n / tasa]
    rampa = max(1, int(tasa * rampa_ms / 1000))
    for k in range(0, len(bordes), 2):
        a, b = bordes[k], bordes[k + 1]
        if b - a < pausa_s:
            continue
        i, j = max(0, int(a * tasa)), min(n, int(b * tasa))
        if j - i <= 2 * rampa:
            continue
        g[i:j] = volumen
        g[i:i + rampa] = np.linspace(0, volumen, rampa, dtype=np.float32)
        g[j - rampa:j] = np.linspace(volumen, 0, rampa, dtype=np.float32)
    return g


def mezclar(frases, clips, original, tasa, conf_audio, registro=print):
    """(pista doblada entera del largo de `original`, avisos). `clips`: [ruta mp3 o None] por frase. Ojo: reutiliza
    `original` (lo multiplica en su sitio) para no tener tres copias de un vídeo de 45 min en memoria."""
    n = len(original)
    voz = np.zeros(n, dtype=np.float32)
    libre = 0.0                                     # desde cuándo se puede empezar a hablar (fin de la anterior)
    hueco = float(conf_audio.get("hueco_min_s", 0.08))
    acelerados, retraso_max, colocados, cortadas = 0, 0.0, [], 0
    # Decodificar y recortar silencios no depende del resto: en paralelo (a disco, no en memoria). Colocar cada
    # frase (inicio, libre) y acelerarla si no cabe sí depende de la anterior: eso sigue en orden.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, min(4, os.cpu_count() or 2))) as pool:
        futuros = {k: pool.submit(decodificar, mp3, tasa) for k, mp3 in enumerate(clips) if mp3}
        try:
            for k, (f, mp3) in enumerate(zip(frases, clips)):
                if not mp3:
                    continue
                sig = frases[k + 1]["ini"] if k + 1 < len(frases) else n / tasa
                inicio = max(f["ini"], libre)
                x, tempo = preparar(mp3, sig - inicio - hueco, tasa, conf_audio.get("atempo_max", 1.24),
                                    base=futuros[k].result())
                acelerados += tempo > 1.0
                i = int(inicio * tasa)
                if i >= n:
                    cortadas += 1
                    continue
                if len(x) > n - i:
                    cortadas += 1
                    x = x[:n - i]
                voz[i:i + len(x)] += x
                colocados.append((inicio, inicio + len(x) / tasa))
                libre = inicio + len(x) / tasa + 0.05
                retraso_max = max(retraso_max, inicio - f["ini"])
        except BaseException:
            for fu in futuros.values():           # (si una frase falla, no se espera a las demás)
                fu.cancel()
            raise
    # Cero voz en español: el original solo suena fuera de TODO lo que habla Juan (también las frases sin doblar)
    # y de todo lo que suena del doblaje (que con retraso puede caer en una pausa)
    habla = [(f["ini"], f["fin"]) for f in frases] + colocados
    original *= envolvente_fondo(habla, n, tasa, conf_audio.get("pausa_fondo_s", 1.5),
                                 conf_audio.get("volumen_fondo", 0.85), conf_audio.get("rampa_ms", 80))
    voz += original
    avisos = []
    if retraso_max > 5:
        avisos.append(f"el doblaje llega a ir {retraso_max:.0f} s por detrás del vídeo en algún momento")
    if cortadas:
        avisos.append(f"{cortadas} frase(s) del final no caben en el vídeo y se cortan")
    registro(f"[voz] {len(colocados)} frases colocadas; {acelerados} aceleradas; retraso máximo {retraso_max:.1f} s")
    return voz, avisos


def bitrate_para(segundos, conf_audio):
    """64k (config.json → audio.bitrate) y 48k si dura más de 1 h."""
    return "48k" if segundos > 3600 else conf_audio.get("bitrate", "64k")


def exportar(muestras, tasa, salida, bitrate="64k"):
    """La pista final en .m4a (AAC, 48 kHz) a -14 LUFS."""
    tmp = salida + ".wav"
    try:
        escribir_wav(tmp, muestras, tasa)
        p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", tmp, "-af",
                            "loudnorm=I=-14:TP=-1.5:LRA=11", "-ar", "48000", "-c:a", "aac", "-b:a", bitrate,
                            "-movflags", "+faststart", salida], capture_output=True, text=True, timeout=1800,
                           env=red.entorno_minimo())
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    if p.returncode or not os.path.exists(salida):
        raise FalloDoblaje("ffmpeg no pudo exportar el audio doblado: " + (p.stderr or "")[-160:])
    return salida


def doblar(frases, textos, voz, original_wav, carpeta, conf_audio, salida, registro=print):
    """Todo el doblaje de un idioma → (ruta del .m4a, avisos)."""
    os.makedirs(carpeta, exist_ok=True)
    if TTS is None:
        voz = elegir_voz(voz, registro)
    clips = sintetizar(textos, voz, carpeta, conf_audio.get("simultaneas_tts", 4), registro)
    original, tasa = leer_wav(original_wav)
    segundos = len(original) / tasa
    pista, avisos = mezclar(frases, clips, original, tasa, conf_audio, registro)
    del original
    return exportar(pista, tasa, salida, bitrate_para(segundos, conf_audio)), avisos
