"""Orquestación: mirar si hay vídeos nuevos, procesar uno (audio → Whisper → traducciones → doblajes →
portadas → paquete → Telegram) y el diagnóstico. El estado (rama «estado», pública) solo guarda ids, títulos
de vídeos públicos y en qué punto va cada uno."""
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from . import youtube_edicion, doblar, entregar, fuente, ia, portada, red, traducir, youtube


def cargar_conf(ruta=None):
    ruta = ruta or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.json")
    with open(ruta, encoding="utf-8") as f:
        return json.load(f)


def ahora():
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def fecha(s):
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def cargar(ruta):
    try:
        with open(ruta, encoding="utf-8") as f:
            e = json.load(f)
        if isinstance(e, dict):
            e.setdefault("vistos", [])
            e.setdefault("videos", {})
            return e
    except (OSError, ValueError):
        pass
    return {"vistos": [], "videos": {}}


def guardar(e, ruta):
    os.makedirs(os.path.dirname(os.path.abspath(ruta)), exist_ok=True)
    tmp = ruta + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(e, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, ruta)


def salida_github(clave, valor):
    ruta = os.environ.get("GITHUB_OUTPUT")
    if ruta:
        with open(ruta, "a", encoding="utf-8") as f:
            f.write(f"{clave}={valor}\n")


def _toca(x, momento):
    r = fecha(x.get("reintentar_en"))
    if x.get("estado") in ("procesando", "preparado"):   # un trabajo que murió (tiempo agotado…): otra vez
        a = fecha(x.get("actualizado"))
        return not a or momento - a >= timedelta(minutes=175)
    return x.get("estado") in ("pendiente", "esperando") and (not r or r <= momento)


def siguiente(e, conf, momento=None):
    """El vídeo pendiente más antiguo que ya toca (los que fallaron esperan su turno)."""
    momento = momento or ahora()
    pend = [(x.get("publicado") or "", k) for k, x in e["videos"].items()
            if _toca(x, momento) and int(x.get("intentos") or 0) < int(conf.get("max_intentos", 4))]
    return min(pend)[1] if pend else ""


def mirar(conf, ruta_estado, registro=print):
    """Apunta los vídeos largos públicos nuevos del canal y devuelve el id del que toca procesar ("" si nada).
    La primera vez solo apunta los que ya hay (el catálogo antiguo no se dobla de golpe)."""
    e = cargar(ruta_estado)
    acceso = youtube.token_acceso()
    canal, lista = youtube.subidas(acceso, 50)     # (las mismas unidades de cuota que 15)
    if canal != conf["canal_id"]:
        raise youtube.FalloYouTube(f"la clave es de otro canal ({canal}), no de {conf['canal_nombre']}")
    primera = not e.get("desde")
    for v in lista:
        if v["id"] in e["vistos"]:
            continue
        # Aún privado, oculto o sin emitir: ni se apunta (cuando salga público, se verá)
        if v["privacidad"] != "public" or v["emision"] != "none":
            continue
        e["vistos"].append(v["id"])
        motivo = youtube.motivo_no_vale(v, conf)
        if primera or motivo:
            continue
        e["videos"][v["id"]] = {"estado": "pendiente", "titulo": v["titulo"][:150], "publicado": v["publicado"],
                                "intentos": 0, "actualizado": iso(ahora())}
        registro(f"[mirar] nuevo: {v['id']} «{v['titulo'][:80]}»")
    if primera:
        e["desde"] = iso(ahora())
        registro(f"[mirar] primera vez: {len(e['vistos'])} vídeos apuntados como ya vistos")
    e["vistos"] = e["vistos"][-300:]
    guardar(e, ruta_estado)
    sig = siguiente(e, conf)
    registro(f"[mirar] toca: {sig or 'nada'}")
    return sig


def _enlace_artefacto():
    s, r, i = (os.environ.get(k, "") for k in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"))
    return f"{s}/{r}/actions/runs/{i}" if s and r and i else ""


def url_segura(url):
    """¿Se puede bajar algo de aquí? Solo https y a un servidor de internet: nunca de la red de casa, de la tailnet
    (100.64.0.0/10), de la propia máquina ni de direcciones privadas o reservadas (la portada limpia la escribe una
    persona a mano: que un enlace raro no sirva para mirar dentro de la red)."""
    u = urllib.parse.urlsplit(str(url or ""))
    try:
        puerto = u.port
    except ValueError:
        return False
    if u.scheme != "https" or not u.hostname or puerto not in (None, 443):
        return False
    try:
        ips = {x[4][0] for x in socket.getaddrinfo(u.hostname, u.port or 443, proto=socket.IPPROTO_TCP)}
    except (socket.gaierror, UnicodeError, OSError):
        return False
    return bool(ips) and all(ipaddress.ip_address(ip.split("%")[0]).is_global for ip in ips)


class _SinSaltosRaros(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not url_segura(newurl):
            raise urllib.error.HTTPError(newurl, code, "redirección a un sitio no permitido", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _portada_limpia(url, carpeta, tope=15 * 1024 * 1024):
    """La miniatura sin texto que pasa Juan a mano → ruta, o "" si no vale (solo imágenes, 15 MB como mucho)."""
    if not url_segura(url):
        return ""
    try:
        abrir = urllib.request.build_opener(_SinSaltosRaros)
        with abrir.open(urllib.request.Request(url, headers={"User-Agent": red.UA}), timeout=60) as r:
            if not str(r.headers.get("Content-Type") or "").startswith("image/"):
                return ""
            datos = r.read(tope + 1)
    except (urllib.error.URLError, OSError, ValueError):
        return ""
    if len(datos) < 5000 or len(datos) > tope:
        return ""
    ruta = os.path.join(carpeta, "limpia_original.img")
    with open(ruta, "wb") as f:
        f.write(datos)
    return ruta


def portadas(conf, yt_id, idiomas, carpeta, salida, limpia_url="", registro=print, avisos=None):
    """{idioma: ruta} de las portadas y el texto de prompts_portadas.txt. Sin texto que traducir, ninguna."""
    original = fuente.miniatura(yt_id, carpeta)
    if not original:
        raise portada.FalloPortada("el vídeo no tiene miniatura")
    W, H = conf["portada"]["ancho"], conf["portada"]["alto"]
    base = portada.normalizar(original, os.path.join(carpeta, "miniatura_1280.jpg"), W, H)
    bloques = portada.detectar(conf, base, idiomas, registro)
    if not bloques:
        return {}, ""
    limpia = _portada_limpia(limpia_url, carpeta)
    if limpia_url and not limpia:
        registro("[portada] la portada limpia pedida no vale (no es https, no es una imagen, pesa más de 15 MB o "
                 "no se pudo bajar): borro el texto de la miniatura")
        if avisos is not None:
            avisos.append("La portada limpia que pasaste no se pudo usar: las portadas salen de borrar el texto.")
    if limpia:
        fondo = portada.normalizar(limpia, os.path.join(carpeta, "limpia_1280.png"), W, H)
    else:
        fondo = portada.borrar(base, bloques, os.path.join(carpeta, "sin_texto.png"))
    out = {}
    for c in idiomas:
        try:
            out[c] = portada.pintar(fondo, bloques, c, conf["idiomas"][c].get("rtl", False),
                                    os.path.join(salida, f"portada_{c}.jpg"), W, H, conf["portada"]["max_bytes"])
        except portada.FalloPortada as ex:
            registro(f"[portada] {c}: {ex}")
    nombres = {c: x["nombre"] for c, x in conf["idiomas"].items()}
    return out, portada.prompts(bloques, idiomas, nombres)


def _cambiar(ruta_estado, yt_id, cambio):
    """Vuelve a leer el estado del disco (puede traer lo que guardó otro trabajo al mezclar en la rama), aplica
    `cambio(x)` solo a este vídeo y guarda. `cambio` devuelve False para quitar el vídeo del estado."""
    e = cargar(ruta_estado)
    x = e["videos"].setdefault(yt_id, {})
    if cambio(x) is False:
        e["videos"].pop(yt_id, None)
    guardar(e, ruta_estado)
    return x


def _fallo(yt_id, ruta_estado, motivo, conf, registro):
    error = red.sin_urls(motivo)[:200]

    def cambio(x):
        x["error"] = error
        if int(x.get("intentos") or 0) >= int(conf.get("max_intentos", 4)):
            x["estado"] = "error"
        else:
            x["estado"] = "esperando"
            x["reintentar_en"] = iso(ahora() + timedelta(hours=2 * int(x.get("intentos") or 1)))
        x["actualizado"] = iso(ahora())
    x = _cambiar(ruta_estado, yt_id, cambio)
    if x["estado"] == "error":
        entregar.mandar(f"⚠️ 🌍 No he podido sacar los idiomas de «{x.get('titulo', yt_id)}» tras "
                        f"{x.get('intentos')} intentos: {error}. Pídelo a mano cuando quieras.")
    registro(f"[procesar] {yt_id}: {error}")


def _guardar_ya(e, ruta_estado):
    """Guarda y, en Actions, sube ya el estado a su rama: si este trabajo muere, la ronda sabe que está en marcha."""
    guardar(e, ruta_estado)
    if os.environ.get("GITHUB_ACTIONS") and os.environ.get("GH_TOKEN") and os.path.exists("herramientas/estado.sh"):
        try:
            p = subprocess.run(["bash", "herramientas/estado.sh", "guardar"], capture_output=True, text=True,
                               timeout=600)
            if p.returncode:
                print("[estado] no se pudo subir ya el estado: "
                      + red.sin_urls((p.stdout + p.stderr).strip().splitlines()[-1:] or ["?"])[:160])
        except (OSError, subprocess.SubprocessError) as ex:
            print(f"[estado] no se pudo subir ya el estado: {type(ex).__name__}")


def procesar(conf, ruta_estado, yt_id, trabajo, idiomas=None, limpia_url="", a_mano=False, registro=print):
    """Todo el paquete de un vídeo. True si llegó a Telegram."""
    todos = list(conf["idiomas"])
    raros = [c for c in (idiomas or []) if c not in conf["idiomas"]]
    if raros:                                       # mejor avisar que ignorarlos en silencio
        entregar.mandar(f"🌍 No conozco estos idiomas: {', '.join(raros)}. Los que hay: {', '.join(todos)}.")
        registro(f"[procesar] idiomas desconocidos: {', '.join(raros)}")
        return False
    if not fuente.proxy():
        # Sin el proxy de casa no se puede bajar nada: ni se cuenta como intento del vídeo
        registro("[procesar] sin el proxy de casa (Tailscale u omv-yt-proxy): lo dejo para la próxima ronda")
        if a_mano:
            entregar.mandar("🌍 El proxy de YouTube de casa no responde: no puedo bajar el vídeo. Pídelo otra vez "
                            "cuando el OMV y el contenedor estén en marcha.")
            return False
        return None                                 # (ronda automática: no es un fallo, sale en verde)
    e = cargar(ruta_estado)
    acceso = youtube.token_acceso()
    vs = youtube.videos(acceso, [yt_id])
    v = vs[0] if vs else None
    motivo = youtube.motivo_no_vale(v, conf, a_mano=a_mano)
    if motivo:                                      # (ni el id ni el título en el registro: es público)
        registro(f"[procesar] el vídeo pedido no vale: {motivo}")
        if a_mano:
            entregar.mandar(f"🌍 No saco idiomas de https://youtu.be/{yt_id}: {motivo}.")
        if yt_id in e["videos"]:
            fuera = "público" in motivo or "Cacharrear" in motivo   # ya no es público: fuera del estado público
            _cambiar(ruta_estado, yt_id, lambda x: False if fuera else x.update(
                estado="descartado", error=motivo, actualizado=iso(ahora())))
        return False
    x = e["videos"].get(yt_id) or {}
    if x.get("estado") in ("procesando", "preparado") and not _toca(x, ahora()):
        registro("[procesar] ese vídeo ya está en marcha en otro trabajo: no lo repito")
        return None
    x = e["videos"].setdefault(yt_id, {"titulo": v["titulo"][:150], "publicado": v["publicado"], "intentos": 0})
    x.update(estado="procesando", intentos=int(x.get("intentos") or 0) + 1, actualizado=iso(ahora()))
    x.pop("reintentar_en", None)
    _guardar_ya(e, ruta_estado)
    # Al subirlo, estado.sh pudo mezclar lo que guardó otro trabajo: desde aquí se trabaja con lo del disco
    e = cargar(ruta_estado)
    x = e["videos"].get(yt_id) or {}
    if x.get("estado") == "hecho":
        registro("[procesar] otro trabajo acaba de terminar este vídeo: no lo repito")
        return None
    idiomas = [c for c in (idiomas or todos)] or todos
    carpeta = os.path.join(trabajo, "tmp", yt_id)
    salida = os.path.join(trabajo, "salida", yt_id)
    shutil.rmtree(carpeta, ignore_errors=True)
    shutil.rmtree(salida, ignore_errors=True)
    os.makedirs(carpeta)
    os.makedirs(salida)
    avisos = []
    t0 = time.time()
    try:
        audio = fuente.bajar_audio(yt_id, carpeta)
        wav = fuente.a_wav(audio, os.path.join(carpeta, "original.wav"), conf["audio"]["tasa"])
        frases = fuente.agrupar(fuente.transcribir(audio, carpeta, conf.get("glosario_no_traducir") or [], registro))
        registro(f"[procesar] {len(frases)} frases en {time.time() - t0:.0f} s")
    except Exception as ex:  # noqa: BLE001 (cualquier fallo aquí: se reintenta luego, nunca se queda colgado)
        _fallo(yt_id, ruta_estado, f"{type(ex).__name__}: {ex}" if not isinstance(
            ex, (fuente.FalloFuente, ia.FalloIA, youtube.FalloYouTube)) else str(ex), conf, registro)
        return False
    if sum(len(f["texto"].split()) for f in frases) < 30:
        # Sin voz (solo música): no tiene sentido reintentarlo 4 veces
        _cambiar(ruta_estado, yt_id, lambda x: x.update(estado="descartado", error="casi no se habla en el vídeo",
                                                        actualizado=iso(ahora())))
        entregar.mandar(f"🔇 🌍 «{v['titulo']}» casi no tiene voz: no saco idiomas de él.")
        return False
    # 1.º El español: la transcripción revisada es la base de todo (subtítulos en español, traducciones y, en
    # YouTube, su doblaje y traducción automáticos)
    esp = conf.get("espanol") or {}
    if esp.get("corregir", True):
        frases = traducir.corregir_espanol(conf, frases, registro)
    if esp.get("subir_subtitulos", True):
        with open(os.path.join(salida, "subtitulos_es.srt"), "w", encoding="utf-8") as f:
            f.write(traducir.srt(frases, [x["texto"] for x in frases]))
    # 2.º Títulos y descripciones en todos los idiomas: los que no hay, nuevos; los que ya están en YouTube (los de su
    # doblaje automático o de antes), revisados y corregidos solo si tienen errores de verdad
    con_texto = [c for c in idiomas if conf["idiomas"][c].get("modo", "completo") in ("completo", "texto")]
    try:
        info = youtube.localizaciones(youtube.token_acceso(), yt_id, conf) or {}
    except youtube.FalloYouTube:
        info = {}
    ya = {youtube_edicion.normal(k): d for k, d in (info.get("_textos") or {}).items()}
    nuevos, meta, corregir = [], {}, {}
    for c in idiomas:
        d = ya.get(youtube_edicion.normal(conf["idiomas"][c].get("yt") or c))
        if d is None:
            nuevos.append(c)
            continue
        r = traducir.revisar(conf, c, v["titulo"], v["descripcion"], d, registro)
        if r:
            meta[c] = {"titulo": r["titulo"], "descripcion": r["descripcion"]}
            # (huella de lo que había: si alguien lo cambia en Studio mientras tanto, no se pisa)
            corregir[c] = youtube_edicion.huella(d)
            avisos.append(f"{conf['idiomas'][c]['nombre']}: título o descripción de YouTube corregidos ("
                          + "; ".join(r.get("errores") or [])[:160] + ")")
    if nuevos:
        meta.update(traducir.metadatos(conf, v["titulo"], v["descripcion"], nuevos, registro))
    for c in nuevos:
        if c not in meta:
            avisos.append(f"{conf['idiomas'][c]['nombre']}: sin título ni descripción (Gemini no respondió bien)")
    # 3.º Subtítulos (y doblaje) de los idiomas que no hace YouTube
    textos, doblados = {}, []
    for c in con_texto:
        try:
            textos[c] = traducir.frases(conf, frases, c, registro)   # (None en las que no salieron)
            with open(os.path.join(salida, f"subtitulos_{c}.srt"), "w", encoding="utf-8") as f:
                f.write(traducir.srt(frases, textos[c]))
            sin = sum(1 for t in textos[c] if not t)
            if sin:
                avisos.append(f"{conf['idiomas'][c]['nombre']}: {sin} frase(s) sin traducir (van en español en el "
                              ".srt y sin doblar)")
        except ia.FalloIA as ex:
            avisos.append(f"{conf['idiomas'][c]['nombre']}: sin subtítulos ({str(ex)[:80]})")
    for c in con_texto:
        if not conf["idiomas"][c].get("doblar") or c not in textos:
            continue
        try:
            _, av = doblar.doblar(frases, textos[c], conf["idiomas"][c]["voz"], wav, os.path.join(carpeta, "voz_" + c),
                                  conf["audio"], os.path.join(salida, f"audio_{c}.m4a"), registro)
            doblados.append(c)
            avisos += [f"{conf['idiomas'][c]['nombre']}: {a}" for a in av]
        except Exception as ex:  # noqa: BLE001 (un idioma sin voz no tumba los demás)
            avisos.append(f"{conf['idiomas'][c]['nombre']}: sin doblaje ({type(ex).__name__}: {red.sin_urls(ex)[:80]})")
    if not conf.get("portadas", True):              # (las miniaturas por idioma las hace Juan por su cuenta)
        hechas, prompts_txt = {}, ""
    else:
        try:
            hechas, prompts_txt = portadas(conf, yt_id, idiomas, carpeta, salida, limpia_url, registro, avisos)
            if not hechas:
                avisos.append("La miniatura no tiene texto que traducir: no hacen falta portadas por idioma.")
        except Exception as ex:  # noqa: BLE001 (sin portadas, el resto del paquete vale igual)
            hechas, prompts_txt = {}, ""
            avisos.append(f"Sin portadas ({type(ex).__name__}: {red.sin_urls(ex)[:100]})")
    if con_texto and not textos:
        _fallo(yt_id, ruta_estado, "no salió ningún subtítulo traducido", conf, registro)
        return False
    # Antes de entregar nada (y de que el artefacto, que es público, lo suba): ¿sigue siendo público?
    vs = youtube.videos(youtube.token_acceso(), [yt_id])
    if not vs or vs[0]["privacidad"] != "public":
        shutil.rmtree(salida, ignore_errors=True)
        shutil.rmtree(carpeta, ignore_errors=True)
        _cambiar(ruta_estado, yt_id, lambda x: False)
        registro("[procesar] el vídeo ha dejado de ser público mientras se preparaba: no entrego nada")
        return False
    entregar.empaquetar(salida, v, meta, conf, doblados, list(hechas), prompts_txt, avisos)
    # Lo que necesita el paso siguiente («publicar»: sube a YouTube lo que tiene API y manda a Telegram el resto)
    with open(os.path.join(salida, "publicar.json"), "w", encoding="utf-8") as f:
        json.dump({"id": yt_id, "titulo": v["titulo"], "idiomas": idiomas, "completos": sorted(textos),
                   "doblados": sorted(doblados), "portadas": sorted(hechas), "corregir": corregir,
                   "espanol": os.path.exists(os.path.join(salida, "subtitulos_es.srt")), "avisos": avisos},
                  f, ensure_ascii=False)

    def final(x):
        # Si se pidió a mano solo una parte de los idiomas, se suma a lo que ya tenía (no lo pisa)
        x.update(estado="preparado", actualizado=iso(ahora()),
                 idiomas=sorted(set(x.get("idiomas") or []) | set(textos)),
                 doblados=sorted(set(x.get("doblados") or []) | set(doblados)),
                 portadas=sorted(set(x.get("portadas") or []) | set(hechas)))
    _cambiar(ruta_estado, yt_id, final)
    shutil.rmtree(carpeta, ignore_errors=True)
    registro(f"[procesar] {yt_id}: preparado en {(time.time() - t0) / 60:.0f} min ({', '.join(sorted(textos))}; "
             f"doblados: {', '.join(doblados) or 'ninguno'}; portadas: {len(hechas)})")
    return True


def publicar(conf, ruta_estado, yt_id, trabajo, registro=print):
    """Paso aparte (es el único que ve la clave de edición): sube a YouTube los títulos, descripciones y
    subtítulos del paquete que dejó `procesar`, y manda a Telegram solo lo que hay que subir a mano (audio
    doblado y miniaturas por idioma). True si llegó a Telegram; None si no había nada que publicar."""
    salida = os.path.join(trabajo, "salida", yt_id)
    try:
        with open(os.path.join(salida, "publicar.json"), encoding="utf-8") as f:
            info = json.load(f)
    except (OSError, ValueError):
        return None
    avisos = list(info.get("avisos") or [])
    hecho = {"titulos": [], "subtitulos": []}
    if conf.get("publicar_en_youtube", True):
        hecho, av = youtube_edicion.publicar(conf, yt_id, salida, info.get("completos") or [], registro,
                                             idiomas=info.get("idiomas") or [], corregir=info.get("corregir") or {},
                                             espanol=bool(info.get("espanol")))
        avisos += av
        for a in av:                                # (el vídeo es público: los avisos también van al registro)
            registro(f"[publicar] aviso: {a}")
        if any("no es público" in a or "no es del canal" in a for a in av):
            shutil.rmtree(salida, ignore_errors=True)   # (que el artefacto público no lo suba)
            _cambiar(ruta_estado, yt_id, lambda x: False)
            registro("[publicar] el vídeo ya no es público: no entrego nada")
            return False
    ok = entregar.enviar(info, conf, salida, hecho, _enlace_artefacto(), avisos)

    def final(x):
        pub = x.setdefault("en_youtube", {})   # («publicado» ya es la fecha del vídeo)
        for k in ("espanol", "titulos", "corregidos", "subtitulos"):
            pub[k] = sorted(set(pub.get(k) or []) | set(hecho[k]))
        x.update(estado="hecho" if ok else "esperando", actualizado=iso(ahora()))
        if not ok:
            x["error"] = "no llegó a Telegram"
            if int(x.get("intentos") or 0) >= int(conf.get("max_intentos", 4)):
                x["estado"] = "error"               # (el paquete sigue 7 días en la ejecución de GitHub)
            else:
                x["reintentar_en"] = iso(ahora() + timedelta(hours=1))
        else:
            x.pop("error", None)
            x.pop("reintentar_en", None)
    _cambiar(ruta_estado, yt_id, final)
    registro(f"[publicar] {yt_id}: títulos {', '.join(hecho['titulos']) or 'ninguno'}; subtítulos "
             f"{', '.join(hecho['subtitulos']) or 'ninguno'}; Telegram {'sí' if ok else 'no'}")
    return ok


def _probar(nombre, f):
    try:
        print(f"✅ {nombre}: {f()}")
        return True
    except Exception as ex:  # noqa: BLE001
        print(f"❌ {nombre}: {type(ex).__name__}: {red.sin_urls(ex)[:200]}")
        return False


def diagnostico(conf, video_id=""):
    ok = True

    def canal():
        cid, lista = youtube.subidas(youtube.token_acceso(), 5)
        if cid != conf["canal_id"]:
            raise RuntimeError(f"la clave es del canal {cid}")
        return f"{conf['canal_nombre']} ({cid}); {len(lista)} subidas leídas"
    ok &= _probar("YouTube (solo lectura)", canal)
    def proxy():
        if not fuente.proxy():
            raise RuntimeError("no hay YT_PROXY (Tailscale o el contenedor omv-yt-proxy)")
        _, lista = youtube.subidas(youtube.token_acceso(), 15)
        publico = next((v for v in lista if v["privacidad"] == "public" and v["emision"] == "none"), None)
        if publico:                                 # yt-dlp de verdad (con node) por el proxy, sin bajar nada
            fuente._ytdlp(["--simulate", "-f", "ba/b", f"https://www.youtube.com/watch?v={publico['id']}"], 300)
        return "yt-dlp llega a YouTube por el proxy de casa"
    ok &= _probar("Proxy de casa y yt-dlp", proxy)
    ok &= _probar("Gemini (texto)", lambda: ia.pedir(conf, "JSON only.", 'Reply {"ok": 1}', max_tokens=1000) and "responde")
    ok &= _probar("Groq (Whisper)", lambda: "clave puesta" if os.environ.get("GROQ_API_KEY") else (_ for _ in ()).throw(
        RuntimeError("falta GROQ_API_KEY")))

    def voces():
        elegidas = {c: doblar.elegir_voz(x["voz"], lambda *_: None) for c, x in conf["idiomas"].items()
                    if x.get("doblar")}
        cambiadas = [f"{c}: {conf['idiomas'][c]['voz']} → {v}" for c, v in elegidas.items() if v != conf["idiomas"][c]["voz"]]
        import tempfile
        d = tempfile.mkdtemp()
        try:                                        # y una palabra de verdad, desde la IP de GitHub
            voz = next(iter(elegidas.values()))
            ruta = os.path.join(d, "prueba.mp3")
            doblar._edge("Bonjour", voz, ruta, 30)
            if not os.path.exists(ruta) or os.path.getsize(ruta) < 500:
                raise RuntimeError("edge-tts no devolvió audio")
            tam = os.path.getsize(ruta)
        finally:
            shutil.rmtree(d, ignore_errors=True)
        return (f"voces: {', '.join(f'{c} {v}' for c, v in elegidas.items())}; síntesis real {tam} bytes"
                + (f" (sustituidas: {'; '.join(cambiadas)})" if cambiadas else ""))
    ok &= _probar("Voces (edge-tts)", voces)

    def fuentes():
        import subprocess
        p = subprocess.run(["fc-list", ":", "family"], capture_output=True, text=True, timeout=30)
        faltan = [f for f in set(portada.FUENTES.values()) if f not in p.stdout]
        if faltan:
            raise RuntimeError("faltan fuentes: " + ", ".join(faltan))
        return "Noto para árabe, chino e hindi"
    ok &= _probar("Fuentes", fuentes)
    def localizaciones():
        acceso = youtube.token_acceso()
        vid = video_id
        if not vid:                                 # el primer vídeo largo público del canal
            _, lista = youtube.subidas(acceso, 15)
            vid = next((v["id"] for v in lista if not youtube.motivo_no_vale(v, conf, a_mano=True)), "")
        if not vid:
            return "no hay ningún vídeo largo público para mirar"
        info = youtube.localizaciones(acceso, vid, conf)
        if info is None:                            # (ni el id: puede ser privado)
            raise RuntimeError("el vídeo pedido no es un vídeo público del canal")
        cods = ", ".join(f"{c} ({'título' if d['titulo'] else 'sin título'}, "
                         f"{'descripción' if d['descripcion'] else 'sin descripción'})"
                         for c, d in sorted(info["localizations"].items())) or "ninguna"
        return (f"{vid}: defaultLanguage={info['default_language'] or '(vacío)'}; "
                f"defaultAudioLanguage={info['default_audio_language'] or '(vacío)'}; localizations: {cods}")
    ok &= _probar("YouTube (localizations, solo lectura)", localizaciones)
    def edicion():
        if not youtube_edicion.credenciales():
            raise RuntimeError("falta YT_REFRESH_TOKEN_IDIOMAS: títulos y subtítulos no se subirán solos")
        youtube_edicion.token_acceso()              # (solo renueva el acceso y mira el permiso: no escribe nada)
        return "clave de edición válida (youtube.force-ssl)"
    ok &= _probar("YouTube (clave de edición)", edicion)
    ok &= _probar("Telegram (solo enviar)", lambda: f"el bot llega al grupo ({entregar.comprobar_chat()})")
    return ok
