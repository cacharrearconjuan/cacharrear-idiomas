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
           "", "Por cada idioma: «Añadir idioma» y luego",
           "  · Título y descripción: copia los de abajo.",
           "  · Subtítulos: «Subir archivo» → subtitulos_<idioma>.srt (con tiempos).",
           "  · Doblaje (solo los que llevan audio): «Añadir audio» → audio_<idioma>.m4a.",
           "  · Miniatura: si Studio deja miniatura por idioma, portada_<idioma>.jpg.", ""]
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


def mandar(texto):
    if not (token() and chat()):
        print("[telegram] sin TELEGRAM_ORDENES_TOKEN o TELEGRAM_CHAT_ID; no se manda el mensaje")
        return False
    r = _con_reintentos(lambda: red.pedir(API.format(token=token(), metodo="sendMessage"), timeout=30, datos={
        "chat_id": chat(), "text": texto[:4000], "disable_web_page_preview": True}))
    if not r.ok:
        print(f"[telegram] no se pudo mandar el mensaje (HTTP {r.status})")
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
        print(f"[telegram] no se pudo mandar {os.path.basename(ruta)} (HTTP {r.status})")
    return r.ok


def enviar(v, metadatos, completo, textos, audios, conf, enlace_artefacto="", avisos=()):
    """Resumen + ZIP (si cabe en Telegram, el completo; si no, el de textos y cada audio aparte)."""
    tope = float(conf.get("telegram_max_mb", 48)) * 1024 * 1024
    lineas = [f"🌍 🔧 Idiomas listos — «{v['titulo']}»"]
    if enlace_artefacto:                            # (lo primero: si algún archivo no llega, está ahí)
        lineas += [f"Todo el paquete (7 días): {enlace_artefacto}"]
    lineas += [f"Súbelos en Studio → Idiomas: https://studio.youtube.com/video/{v['id']}/translations", ""]
    lineas += [f"{c}: {m['titulo']}" for c, m in metadatos.items()]
    if avisos:
        lineas += [""] + [f"⚠️ {a}" for a in avisos]
    ok = mandar("\n".join(lineas))
    if os.path.getsize(completo) <= tope:
        return mandar_archivo(completo, "Paquete completo: abre LEEME_SUBIR.txt") and ok
    ok &= mandar_archivo(textos, "Textos, subtítulos y portadas (los audios van aparte)")
    for a in audios:
        if os.path.getsize(a) <= tope:
            ok &= mandar_archivo(a, os.path.basename(a))
        else:
            mandar(f"⚠️ {os.path.basename(a)} pesa más de {tope / 1048576:.0f} MB: bájalo del enlace de GitHub.")
            ok = False
    return ok
