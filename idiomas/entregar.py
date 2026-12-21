"""El paquete para YouTube Studio → Idiomas: textos, .srt, portadas y audios doblados, en un ZIP, y su envío al
grupo de Telegram con el bot de órdenes (TELEGRAM_ORDENES_TOKEN) SOLO enviando: aquí nunca se leen mensajes
(getUpdates), que los lee directo-a-shorts y dos lectores se quitan los mensajes."""
import json
import os
import time
import zipfile

from . import red

API = "https://api.telegram.org/bot{token}/{metodo}"


def token():
    return os.environ.get("TELEGRAM_ORDENES_TOKEN", "").strip()


def chat():
    return os.environ.get("TELEGRAM_CHAT_ID", "").strip()


def leeme(v, metadatos, conf, doblados, portadas, avisos=()):
    nombres = {c: x["nombre"] for c, x in conf["idiomas"].items()}
    out = [f"Paquete de idiomas — «{v['titulo']}» (https://youtu.be/{v['id']})", "",
           f"Súbelo en YouTube Studio → este vídeo → Idiomas: https://studio.youtube.com/video/{v['id']}/translations",
           "", "Los títulos, las descripciones y los subtítulos se suben solos a YouTube. Si alguno no se pudo",
           "(lo dice el mensaje de Telegram), por cada idioma: «Añadir idioma» y luego",
           "  · Título y descripción: copia los de abajo.",
           "  · Subtítulos: «Subir archivo» → subtitulos_<idioma>.srt (con tiempos).",
           "A mano siempre (YouTube no deja subirlos de otra forma):",
           "  · Audio: «Añadir» → audio_<idioma>.m4a.",
           "  · Miniatura: «Añadir» → portada_<idioma>.jpg.", ""]
    if avisos:
        out += ["Avisos:"] + [f"  · {a}" for a in avisos] + [""]
    for c, m in metadatos.items():
        extra = [x for x in (("audio doblado" if c in doblados else ""), ("portada" if c in portadas else "")) if x]
        out += [f"===== {nombres.get(c, c)} ({c}){' — ' + ', '.join(extra) if extra else ''} =====",
                "TÍTULO:", m["titulo"], "", "DESCRIPCIÓN:", m["descripcion"], ""]
    return "\n".join(out)


def empaquetar(carpeta, v, metadatos, conf, doblados, portadas, prompts_txt, avisos=()):
    """Escribe los textos en `carpeta` y devuelve (zip completo, zip sin audios, [audios])."""
    with open(os.path.join(carpeta, "LEEME_SUBIR.txt"), "w", encoding="utf-8") as f:
        f.write(leeme(v, metadatos, conf, doblados, portadas, avisos))
    with open(os.path.join(carpeta, "titulos_y_descripciones.json"), "w", encoding="utf-8") as f:
        json.dump(metadatos, f, ensure_ascii=False, indent=1)
    if prompts_txt:
        with open(os.path.join(carpeta, "prompts_portadas.txt"), "w", encoding="utf-8") as f:
            f.write(prompts_txt)
    nombres = sorted(x for x in os.listdir(carpeta) if x.endswith((".txt", ".json", ".srt", ".jpg", ".m4a")))
    audios = [os.path.join(carpeta, x) for x in nombres if x.endswith(".m4a")]
    base = os.path.dirname(carpeta.rstrip("/"))
    completo = os.path.join(base, f"idiomas_{v['id']}.zip")
    textos = os.path.join(base, f"idiomas_{v['id']}_textos.zip")
    for ruta, solo_textos in ((completo, False), (textos, True)):
        with zipfile.ZipFile(ruta, "w", zipfile.ZIP_DEFLATED) as z:
            for x in nombres:
                if solo_textos and x.endswith(".m4a"):
                    continue
                z.write(os.path.join(carpeta, x), x)
    return completo, textos, audios


def _con_reintentos(hacer, intentos=3):
    """Telegram a veces da 429 o 5xx un momento: 3 intentos, esperando 5 y 15 s (o lo que pida con retry_after)."""
    r = None
    for k in range(intentos):
        r = hacer()
        if r.ok or (r.status and r.status < 500 and r.status != 429):
            return r
        if k < intentos - 1:
            espera = 5 * 3 ** k
            try:
                espera = max(espera, int(json.loads(r.cuerpo or b"{}").get("parameters", {}).get("retry_after", 0)))
            except (ValueError, AttributeError, TypeError):
                pass
            time.sleep(min(espera, 60))
    return r


def _motivo(r):
    """La explicación de Telegram («chat not found»…), sin nada más (ni token ni ids)."""
    try:
        d = str(json.loads(r.cuerpo or b"{}").get("description") or "")
    except (ValueError, AttributeError):
        return ""
    return f": {red.sin_urls(d)[:120]}" if d else ""


def comprobar_chat():
    """Que el bot llega al grupo, sin leer mensajes (getChat, no getUpdates). Devuelve el tipo de chat."""
    if not (token() and chat()):
        raise RuntimeError("falta TELEGRAM_ORDENES_TOKEN o TELEGRAM_CHAT_ID")
    r = red.pedir(API.format(token=token(), metodo="getChat"), timeout=30, datos={"chat_id": chat()})
    if not r.ok:
        raise RuntimeError(f"Telegram no deja llegar al grupo (HTTP {r.status}{_motivo(r)})")
    return (r.json().get("result") or {}).get("type", "?")


def mandar(texto):
    if not (token() and chat()):
        print("[telegram] sin TELEGRAM_ORDENES_TOKEN o TELEGRAM_CHAT_ID; no se manda el mensaje")
        return False
    r = _con_reintentos(lambda: red.pedir(API.format(token=token(), metodo="sendMessage"), timeout=30, datos={
        "chat_id": chat(), "text": texto[:4000], "disable_web_page_preview": True}))
    if not r.ok:
        print(f"[telegram] no se pudo mandar el mensaje (HTTP {r.status}{_motivo(r)})")
    return r.ok


def mandar_archivo(ruta, pie=""):
    if not (token() and chat()):
        print(f"[telegram] sin Telegram; no se manda {os.path.basename(ruta)}")
        return False
    limite = "----idiomas" + os.urandom(12).hex()
    campos = [("chat_id", chat()), ("caption", pie[:1000])]
    cuerpo = b"".join(f'--{limite}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                      for k, v in campos)
    with open(ruta, "rb") as f:
        cuerpo += (f'--{limite}\r\nContent-Disposition: form-data; name="document"; '
                   f'filename="{os.path.basename(ruta)}"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()
        cuerpo += f.read() + f"\r\n--{limite}--\r\n".encode()
    r = _con_reintentos(lambda: red.pedir(API.format(token=token(), metodo="sendDocument"), timeout=600, datos=cuerpo,
                                          cabeceras={"Content-Type": "multipart/form-data; boundary=" + limite}))
    if not r.ok:
        print(f"[telegram] no se pudo mandar {os.path.basename(ruta)} (HTTP {r.status}{_motivo(r)})")
    return r.ok


def enviar(info, conf, salida, hecho, enlace_artefacto="", avisos=()):
    """A Telegram, lo mínimo: qué se ha subido solo a YouTube y lo que falta a mano (audio doblado y miniatura de
    cada idioma, que no tienen API), en un ZIP pequeño con las portadas y cada audio aparte."""
    nombres = {c: x["nombre"] for c, x in conf["idiomas"].items()}
    studio = f"https://studio.youtube.com/video/{info['id']}/translations"
    tope = float(conf.get("telegram_max_mb", 48)) * 1024 * 1024
    audios = [c for c in info.get("doblados") or [] if os.path.exists(os.path.join(salida, f"audio_{c}.m4a"))]
    portadas = [c for c in info.get("portadas") or [] if os.path.exists(os.path.join(salida, f"portada_{c}.jpg"))]
    completos = info.get("completos") or []
    lineas = [f"🌍 🔧 Idiomas de «{info['titulo']}»"]
    if enlace_artefacto:                            # (lo primero: si algún archivo no llega, está ahí)
        lineas.append(f"Todo el paquete (7 días): {enlace_artefacto}")
    if any(hecho.get(k) for k in ("espanol", "titulos", "corregidos", "subtitulos")):
        lineas += ["", "✅ Ya en YouTube, solo:"]
        if hecho.get("espanol"):
            lineas.append("  · Subtítulos en español revisados (base del doblaje y la traducción de YouTube)")
        if hecho.get("titulos"):
            lineas.append("  · Títulos y descripciones: " + ", ".join(nombres[c] for c in hecho["titulos"]))
        if hecho.get("corregidos"):
            lineas.append("  · Corregidos (tenían errores): " + ", ".join(nombres[c] for c in hecho["corregidos"]))
        if hecho.get("subtitulos"):
            lineas.append("  · Subtítulos: " + ", ".join(nombres[c] for c in hecho["subtitulos"]))
    # Texto que no se pudo subir solo: va en el ZIP para hacerlo a mano
    sin_sub = [c for c in completos if c not in (hecho.get("subtitulos") or [])
               and os.path.exists(os.path.join(salida, f"subtitulos_{c}.srt"))]
    a_mano = []
    for c in completos:
        partes = []
        if c in audios:
            partes.append(f"Audio → audio_{c}.m4a")
        if c in portadas:
            partes.append(f"Miniatura → portada_{c}.jpg")
        if c in sin_sub:
            partes.append(f"Subtítulos → subtitulos_{c}.srt")
        if partes:
            ya = c in (hecho.get("titulos") or []) or c in (hecho.get("subtitulos") or [])
            entrar = "ábrelo (ya está en la lista)" if ya else "«Añadir idioma»"
            a_mano.append(f"  · {nombres[c]}: {entrar} → " + " · ".join(partes) + " → Publicar")
    for c in info.get("idiomas") or []:
        if c not in completos and c in portadas:     # (YouTube ya lo dobla: solo falta su miniatura)
            a_mano.append(f"  · {nombres[c]}: ábrelo → Miniatura → portada_{c}.jpg → Actualizar")
    if a_mano:
        lineas += ["", f"👉 Te toca en Studio → Idiomas: {studio}"] + a_mano
    else:
        lineas += ["", "Nada que subir a mano."]
    if avisos:
        lineas += [""] + [f"⚠️ {a}" for a in avisos]
    ok = mandar("\n".join(lineas))
    # El ZIP pequeño: portadas y, si hizo falta, los .srt y el LEEME con los títulos
    archivos = [f"portada_{c}.jpg" for c in portadas] + [f"subtitulos_{c}.srt" for c in sin_sub]
    if [c for c in completos if c not in (hecho.get("titulos") or [])]:
        archivos += [x for x in ("LEEME_SUBIR.txt",) if os.path.exists(os.path.join(salida, x))]
    if archivos:
        zipr = os.path.join(os.path.dirname(salida.rstrip("/")), f"a_mano_{info['id']}.zip")
        with zipfile.ZipFile(zipr, "w", zipfile.ZIP_DEFLATED) as z:
            for x in archivos:
                z.write(os.path.join(salida, x), x)
        ok &= mandar_archivo(zipr, "Miniaturas por idioma" + (" y lo que no se pudo subir solo" if sin_sub else ""))
    for c in audios:
        a = os.path.join(salida, f"audio_{c}.m4a")
        if os.path.getsize(a) <= tope:
            ok &= mandar_archivo(a, f"Audio {nombres[c]}")
        else:
            mandar(f"⚠️ audio_{c}.m4a pesa más de {tope / 1048576:.0f} MB: bájalo del enlace de GitHub.")
    return ok
