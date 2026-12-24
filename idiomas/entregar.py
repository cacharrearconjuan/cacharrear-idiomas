"""El paquete para YouTube Studio → Idiomas (textos, .srt y audios doblados) y su envío al grupo de Telegram con
el bot de órdenes (TELEGRAM_ORDENES_TOKEN) SOLO enviando: aquí nunca se leen mensajes (getUpdates), que los lee
directo-a-shorts y dos lectores se quitan los mensajes."""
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


def leeme(v, metadatos, conf, doblados, avisos=()):
    nombres = {c: x["nombre"] for c, x in conf["idiomas"].items()}
    out = [f"Paquete de idiomas — «{v['titulo']}» (https://youtu.be/{v['id']})", "",
           f"Súbelo en YouTube Studio → este vídeo → Idiomas: https://studio.youtube.com/video/{v['id']}/translations",
           "", "Los títulos, las descripciones y los subtítulos se suben solos a YouTube. Si alguno no se pudo",
           "(lo dice el mensaje de Telegram), por cada idioma: «Añadir idioma» y luego",
           "  · Título y descripción: copia los de abajo.",
           "  · Subtítulos: «Subir archivo» → subtitulos_<idioma>.srt (con tiempos).",
           "A mano siempre (YouTube no deja subirlos de otra forma):",
           "  · Audio: «Añadir» → audio_<idioma>.m4a.", ""]
    if avisos:
        out += ["Avisos:"] + [f"  · {a}" for a in avisos] + [""]
    for c, m in metadatos.items():
        extra = ["audio doblado"] if c in doblados else []
        out += [f"===== {nombres.get(c, c)} ({c}){' — ' + ', '.join(extra) if extra else ''} =====",
                "TÍTULO:", m["titulo"], "", "DESCRIPCIÓN:", m["descripcion"], ""]
    return "\n".join(out)


def empaquetar(carpeta, v, metadatos, conf, doblados, avisos=()):
    """Escribe en `carpeta` el LEEME y los títulos y descripciones (lo demás, .srt y audios, ya está ahí)."""
    with open(os.path.join(carpeta, "LEEME_SUBIR.txt"), "w", encoding="utf-8") as f:
        f.write(leeme(v, metadatos, conf, doblados, avisos))
    with open(os.path.join(carpeta, "titulos_y_descripciones.json"), "w", encoding="utf-8") as f:
        json.dump(metadatos, f, ensure_ascii=False, indent=1)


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


def mandar(texto, parse_mode=None):
    if not (token() and chat()):
        print("[telegram] sin TELEGRAM_ORDENES_TOKEN o TELEGRAM_CHAT_ID; no se manda el mensaje")
        return False
    datos = {"chat_id": chat(), "text": texto[:4000], "disable_web_page_preview": True}
    if parse_mode:
        datos["parse_mode"] = parse_mode
    r = _con_reintentos(lambda: red.pedir(API.format(token=token(), metodo="sendMessage"), timeout=30, datos=datos))
    if not r.ok:
        print(f"[telegram] no se pudo mandar el mensaje (HTTP {r.status}{_motivo(r)})")
    return r.ok


def mandar_capitulos(bloque, titulo="", oculto=False):
    """Manda capítulos como mensaje aparte fácil de copiar (<pre> HTML), con fallback a texto plano."""
    import html
    bloque = str(bloque or "").strip()
    if not bloque:
        return False
    prefijo = "🔒 " if oculto else ""
    extra = f" de «{html.escape(str(titulo)[:120], quote=False)}»" if (titulo and not oculto) else ""
    cab_html = f"{prefijo}📑 Capítulos sugeridos{extra} (toca para copiar):"
    if mandar(f"{cab_html}\n<pre>{html.escape(bloque, quote=False)}</pre>", parse_mode="HTML"):
        return True
    extra_txt = f" de «{str(titulo)[:120]}»" if (titulo and not oculto) else ""
    cab_txt = f"{prefijo}📑 Capítulos sugeridos{extra_txt} (toca para copiar):"
    return mandar(f"{cab_txt}\n{bloque}")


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


def enviar(info, conf, salida, hecho, enlace_artefacto="", avisos=(), oculto=False):
    """A Telegram, lo mínimo: qué se ha subido solo a YouTube y lo que falta a mano (el audio doblado, que no tiene
    API). Los audios y el texto que no se pudo subir solo (.srt, LEEME) van juntos en un ZIP (o varios de ≤ 48 MB).
    Si faltaron títulos o subtítulos, dice cómo relanzar solo eso (`idiomas=…`, y `solo_titulos=sí` si solo faltan
    títulos; en vídeos públicos la ronda lo reintenta sola). `oculto`: vídeo en Oculto (sin paquete en GitHub;
    recuerda pasarlo a Programado; si solo se pidieron títulos, dice en cambio que el resto se hará al publicarse)."""
    nombres = {c: x["nombre"] for c, x in conf["idiomas"].items()}
    studio = f"https://studio.youtube.com/video/{info['id']}/translations"
    tope = float(conf.get("telegram_max_mb", 48)) * 1024 * 1024
    audios = [c for c in info.get("doblados") or [] if os.path.exists(os.path.join(salida, f"audio_{c}.m4a"))]
    completos = info.get("completos") or []
    lineas = [f"🌍 🔧 Idiomas de «{info['titulo']}»"]
    if enlace_artefacto and not oculto:             # (lo primero: si algún archivo no llega, está ahí)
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
    if hecho.get("espanol_ya_estaba"):
        lineas += ["", "ℹ️ Ya existía una pista manual en español en Studio; no se ha tocado por seguridad."]
    if hecho.get("subtitulos_ya_estaban"):
        lineas.append("ℹ️ Ya había subtítulos manuales (no se han tocado) en: "
                      + ", ".join(nombres.get(c, c) for c in hecho["subtitulos_ya_estaban"]))
    # Texto que no se pudo subir solo: va en el ZIP para hacerlo a mano
    sin_sub = [c for c in completos if c not in (hecho.get("subtitulos") or [])
               and c not in (hecho.get("subtitulos_ya_estaban") or [])
               and os.path.exists(os.path.join(salida, f"subtitulos_{c}.srt"))]
    es_sin_subir = bool(info.get("espanol") and not hecho.get("espanol") and not hecho.get("espanol_ya_estaba")
                        and os.path.exists(os.path.join(salida, "subtitulos_es.srt")))
    a_mano = []
    if es_sin_subir:
        a_mano.append("  · Español: Subtítulos → «Añadir» → subtitulos_es.srt (revisados) → Publicar")
    for c in completos:
        partes = []
        if c in audios:
            partes.append(f"Audio → audio_{c}.m4a")
        if c in sin_sub:
            partes.append(f"Subtítulos → subtitulos_{c}.srt")
        if partes:
            ya = any(c in (hecho.get(k) or []) for k in ("titulos", "corregidos", "subtitulos", "ya_estaban",
                                                          "subtitulos_ya_estaban"))
            entrar = "ábrelo (ya está en la lista)" if ya else "«Añadir idioma»"
            a_mano.append(f"  · {nombres[c]}: {entrar} → " + " · ".join(partes) + " → Publicar")
    if a_mano:
        lineas += ["", f"👉 Te toca en Studio → Idiomas: {studio}"] + a_mano
    else:
        lineas += ["", "Nada que subir a mano."]
    sin_titulo = [c for c in info.get("idiomas") or []
                  if not any(c in (hecho.get(k) or []) for k in ("titulos", "corregidos", "ya_estaban"))]
    faltan_sub = [c for c in info.get("idiomas") or [] if conf["idiomas"].get(c, {}).get("modo") in ("completo", "texto")
                  and not info.get("solo_titulos") and c not in completos]
    if faltan_sub:
        lista = ",".join(sorted(set(faltan_sub) | set(sin_titulo)))
        lineas += ["", f"🔁 Para completar lo que faltó: idiomas={lista}"]
    elif sin_titulo:
        lineas += ["", f"🔁 Para completar solo los títulos que faltaron (sin bajar audio): idiomas={','.join(sorted(set(sin_titulo)))}"
                   " · solo_titulos=sí"]
    if oculto and info.get("solo_titulos"):         # (programado, privado, estreno u oculto: solo sus títulos)
        lineas.append("🔒 Solo títulos y descripciones: la visibilidad del vídeo sigue como estaba." + (
            "" if info.get("completo_antes") else
            " Cuando se publique, la ronda hará sola el resto (español, subtítulos, doblaje y capítulos)."))
    elif oculto:
        lineas.append("🔒 Vídeo en Oculto: cuando subas los audios en Studio, ya puedes pasarlo a Programado.")
    if avisos:
        lineas += [""] + [f"⚠️ {a}" for a in avisos]
    ok = mandar("\n".join(lineas))
    # Un solo ZIP (o varios de ≤ 48 MB si no cabe): los audios doblados + el texto (.srt o LEEME) que no se pudo
    # subir solo
    ruta_meta = os.path.join(salida, "titulos_y_descripciones.json")
    if os.path.exists(ruta_meta):
        try:
            with open(ruta_meta, encoding="utf-8") as f:
                meta_generada = json.load(f) or {}
        except (OSError, ValueError):
            meta_generada = {}
        falta_leeme = any(c in meta_generada for c in sin_titulo)
    else:
        falta_leeme = bool(sin_titulo)
    archivos = [f"audio_{c}.m4a" for c in audios]
    archivos += [f"subtitulos_{c}.srt" for c in sin_sub] + (["subtitulos_es.srt"] if es_sin_subir else [])
    if falta_leeme and os.path.exists(os.path.join(salida, "LEEME_SUBIR.txt")):
        archivos.append("LEEME_SUBIR.txt")
    # En el mínimo de ZIPs que quepan en `tope` (los .m4a ya van comprimidos: ZIP_STORED)
    limite_zip = max(1024 * 1024, int(tope) - 512 * 1024)
    lotes, actual, tam_actual = [], [], 0
    for x in archivos:
        tam = os.path.getsize(os.path.join(salida, x))
        if tam > limite_zip:
            mandar(f"⚠️ {x} pesa más de {tope / 1048576:.0f} MB: "
                   + ("no cabe en Telegram (vídeo oculto: no hay copia en GitHub)." if oculto
                      else "bájalo del enlace de GitHub."))
            continue
        if actual and tam_actual + tam > limite_zip:
            lotes.append(actual)
            actual, tam_actual = [], 0
        actual.append(x)
        tam_actual += tam
    if actual:
        lotes.append(actual)
    base_dir = os.path.dirname(salida.rstrip("/\\"))
    etiqueta = "oculto" if oculto else info["id"]   # (de un oculto, ni en el nombre del archivo)
    for idx, lote in enumerate(lotes, 1):
        sufijo = f"_{idx}" if len(lotes) > 1 else ""
        zipr = os.path.join(base_dir, f"paquete_{etiqueta}{sufijo}.zip")
        try:
            with zipfile.ZipFile(zipr, "w") as z:
                for x in lote:
                    comp = zipfile.ZIP_STORED if x.endswith(".m4a") else zipfile.ZIP_DEFLATED
                    z.write(os.path.join(salida, x), x, compress_type=comp)
            pie = "Audios y archivos para subir a mano en Studio" + (f" ({idx}/{len(lotes)})" if len(lotes) > 1 else "")
            ok &= mandar_archivo(zipr, pie)
        finally:
            if os.path.exists(zipr):
                os.remove(zipr)
    return ok
