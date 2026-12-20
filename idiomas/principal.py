"""Orquestación: mirar si hay vídeos nuevos, procesar uno (audio → Whisper → traducciones → doblajes →
portadas → paquete → Telegram) y el diagnóstico. El estado (rama «estado», pública) solo guarda ids, títulos
de vídeos públicos y en qué punto va cada uno."""
import json
import os
import shutil
import time
from datetime import datetime, timedelta, timezone

from . import doblar, entregar, fuente, ia, portada, red, traducir, youtube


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
    if x.get("estado") == "procesando":             # un trabajo que murió (tiempo agotado, cancelado…): otra vez
        a = fecha(x.get("actualizado"))
        return not a or momento - a > timedelta(hours=3)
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


def _portada_limpia(url, carpeta):
    if not str(url or "").startswith(("https://", "http://")):
        return ""
    r = red.pedir(url, timeout=60)
    if not r.ok or len(r.cuerpo) < 5000:
        return ""
    ruta = os.path.join(carpeta, "limpia_original.img")
    with open(ruta, "wb") as f:
        f.write(r.cuerpo)
    return ruta


def portadas(conf, yt_id, idiomas, carpeta, salida, limpia_url="", registro=print):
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
    if limpia:
        fondo = portada.normalizar(limpia, os.path.join(carpeta, "limpia_1280.jpg"), W, H)
    else:
        fondo = portada.borrar(base, bloques, os.path.join(carpeta, "sin_texto.jpg"))
    out = {}
    for c in idiomas:
        try:
            out[c] = portada.pintar(fondo, bloques, c, conf["idiomas"][c].get("rtl", False),
                                    os.path.join(salida, f"portada_{c}.jpg"), W, H, conf["portada"]["max_bytes"])
        except portada.FalloPortada as ex:
            registro(f"[portada] {c}: {ex}")
    nombres = {c: x["nombre"] for c, x in conf["idiomas"].items()}
    return out, portada.prompts(bloques, idiomas, nombres)


def _fallo(e, yt_id, ruta_estado, motivo, conf, registro):
    x = e["videos"][yt_id]
    x["error"] = red.sin_urls(motivo)[:200]
    if int(x.get("intentos") or 0) >= int(conf.get("max_intentos", 4)):
        x["estado"] = "error"
        entregar.mandar(f"⚠️ 🌍 No he podido sacar los idiomas de «{x.get('titulo', yt_id)}» tras "
                        f"{x['intentos']} intentos: {x['error']}. Pídelo a mano cuando quieras.")
    else:
        x["estado"] = "esperando"
        x["reintentar_en"] = iso(ahora() + timedelta(hours=2 * int(x.get("intentos") or 1)))
    x["actualizado"] = iso(ahora())
    guardar(e, ruta_estado)
    registro(f"[procesar] {yt_id}: {x['error']}")


def procesar(conf, ruta_estado, yt_id, trabajo, idiomas=None, limpia_url="", a_mano=False, registro=print):
    """Todo el paquete de un vídeo. True si llegó a Telegram."""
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
            if "público" in motivo or "Cacharrear" in motivo:   # ya no es público: fuera del estado público
                e["videos"].pop(yt_id)
            else:
                e["videos"][yt_id].update(estado="descartado", error=motivo, actualizado=iso(ahora()))
            guardar(e, ruta_estado)
        return False
    x = e["videos"].setdefault(yt_id, {"titulo": v["titulo"][:150], "publicado": v["publicado"], "intentos": 0})
    x.update(estado="procesando", intentos=int(x.get("intentos") or 0) + 1, actualizado=iso(ahora()))
    x.pop("reintentar_en", None)
    guardar(e, ruta_estado)
    todos = list(conf["idiomas"])
    idiomas = [c for c in (idiomas or todos) if c in conf["idiomas"]] or todos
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
        if sum(len(f["texto"].split()) for f in frases) < 30:
            raise fuente.FalloFuente("casi no se habla en el vídeo (Whisper no saca voz)")
        registro(f"[procesar] {len(frases)} frases en {time.time() - t0:.0f} s")
    except Exception as ex:  # noqa: BLE001 (cualquier fallo aquí: se reintenta luego, nunca se queda colgado)
        _fallo(e, yt_id, ruta_estado, f"{type(ex).__name__}: {ex}" if not isinstance(
            ex, (fuente.FalloFuente, ia.FalloIA, youtube.FalloYouTube)) else str(ex), conf, registro)
        return False
    meta = traducir.metadatos(conf, v["titulo"], v["descripcion"], idiomas, registro)
    for c in idiomas:
        if c not in meta:
            avisos.append(f"{conf['idiomas'][c]['nombre']}: sin título ni descripción (Gemini no respondió bien)")
    textos, doblados = {}, []
    for c in idiomas:
        try:
            textos[c] = traducir.frases(conf, frases, c, registro)   # (None en las que no salieron)
            with open(os.path.join(salida, f"subtitulos_{c}.srt"), "w", encoding="utf-8") as f:
                f.write(traducir.srt(frases, textos[c]))
        except ia.FalloIA as ex:
            avisos.append(f"{conf['idiomas'][c]['nombre']}: sin subtítulos ({str(ex)[:80]})")
    for c in idiomas:
        if not conf["idiomas"][c].get("doblar") or c not in textos:
            continue
        try:
            doblar.doblar(frases, textos[c], conf["idiomas"][c]["voz"], wav, os.path.join(carpeta, "voz_" + c),
                          conf["audio"], os.path.join(salida, f"audio_{c}.m4a"), registro)
            doblados.append(c)
        except Exception as ex:  # noqa: BLE001 (un idioma sin voz no tumba los demás)
            avisos.append(f"{conf['idiomas'][c]['nombre']}: sin doblaje ({type(ex).__name__}: {red.sin_urls(ex)[:80]})")
    try:
        hechas, prompts_txt = portadas(conf, yt_id, idiomas, carpeta, salida, limpia_url, registro)
        if not hechas:
            avisos.append("La miniatura no tiene texto que traducir: no hacen falta portadas por idioma.")
    except Exception as ex:  # noqa: BLE001 (sin portadas, el resto del paquete vale igual)
        hechas, prompts_txt = {}, ""
        avisos.append(f"Sin portadas ({type(ex).__name__}: {red.sin_urls(ex)[:100]})")
    if not textos:
        _fallo(e, yt_id, ruta_estado, "no salió ningún subtítulo traducido", conf, registro)
        return False
    completo, solo_textos, audios = entregar.empaquetar(salida, v, meta, conf, doblados, list(hechas), prompts_txt,
                                                        avisos)
    ok = entregar.enviar(v, meta, completo, solo_textos, audios, conf, _enlace_artefacto(), avisos)
    x.update(estado="hecho" if ok else "esperando", actualizado=iso(ahora()), idiomas=sorted(textos),
             doblados=sorted(doblados), portadas=sorted(hechas))
    if not ok:
        x["error"] = "no llegó a Telegram"
        if int(x.get("intentos") or 0) >= int(conf.get("max_intentos", 4)):
            x["estado"] = "error"                   # (el paquete sigue 7 días en la ejecución de GitHub)
        else:
            x["reintentar_en"] = iso(ahora() + timedelta(hours=1))
    else:
        x.pop("error", None)
    guardar(e, ruta_estado)
    shutil.rmtree(carpeta, ignore_errors=True)
    registro(f"[procesar] {yt_id}: hecho en {(time.time() - t0) / 60:.0f} min ({', '.join(sorted(textos))}; "
             f"doblados: {', '.join(doblados) or 'ninguno'}; portadas: {len(hechas)})")
    return ok


def _probar(nombre, f):
    try:
        print(f"✅ {nombre}: {f()}")
        return True
    except Exception as ex:  # noqa: BLE001
        print(f"❌ {nombre}: {type(ex).__name__}: {red.sin_urls(ex)[:200]}")
        return False


def diagnostico(conf):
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
    ok &= _probar("Gemini (texto)", lambda: ia.pedir(conf, "JSON only.", 'Reply {"ok": 1}', max_tokens=200) and "responde")
    ok &= _probar("Groq (Whisper)", lambda: "clave puesta" if os.environ.get("GROQ_API_KEY") else (_ for _ in ()).throw(
        RuntimeError("falta GROQ_API_KEY")))

    def voces():
        import asyncio
        import edge_tts
        hay = {v["ShortName"] for v in asyncio.run(edge_tts.list_voices())}
        faltan = [x["voz"] for x in conf["idiomas"].values() if x.get("doblar") and x["voz"] not in hay]
        if faltan:
            raise RuntimeError("no existen estas voces: " + ", ".join(faltan))
        return "voces de " + ", ".join(c for c, x in conf["idiomas"].items() if x.get("doblar"))
    ok &= _probar("Voces (edge-tts)", voces)

    def fuentes():
        import subprocess
        p = subprocess.run(["fc-list", ":", "family"], capture_output=True, text=True, timeout=30)
        faltan = [f for f in set(portada.FUENTES.values()) if f not in p.stdout]
        if faltan:
            raise RuntimeError("faltan fuentes: " + ", ".join(faltan))
        return "Noto para árabe, chino e hindi"
    ok &= _probar("Fuentes", fuentes)
    ok &= _probar("Telegram (solo enviar)", lambda: "listo" if entregar.token() and entregar.chat() else (_ for _ in ()).throw(
        RuntimeError("falta TELEGRAM_ORDENES_TOKEN o TELEGRAM_CHAT_ID")))
    return ok
