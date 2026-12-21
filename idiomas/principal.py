"""Orquestación: mirar si hay vídeos nuevos, procesar uno (audio → Whisper → traducciones → doblajes →
paquete → YouTube y Telegram) y el diagnóstico. El estado (rama «estado», pública) solo guarda ids, títulos
de vídeos públicos y en qué punto va cada uno.

Modo discreto (un vídeo en Oculto, pedido a mano para preparar sus idiomas antes de programarlo): ni su id ni su
título van al estado, al registro público ni al paquete de GitHub; solo una huella (h:…) en «vistos» para que, cuando
se publique, la ronda no lo repita. El título y los archivos van solo al grupo privado de Telegram."""
import hashlib
import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone

from . import youtube_edicion, doblar, entregar, fuente, ia, red, traducir, youtube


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


def huella_id(yt_id):
    """Huella irreversible del id de un vídeo oculto (para «vistos», sin dar el id). Con clave (HMAC con
    YT_CLIENT_SECRET, que tienen los dos pasos que la usan: «toca» y «publicar»): sin ella no se puede probar id por
    id hasta dar con el bueno."""
    import hmac
    clave = os.environ.get("YT_CLIENT_SECRET", "").encode("utf-8")
    return "h:" + hmac.new(clave or b"idiomas", str(yt_id).encode("utf-8"), hashlib.sha256).hexdigest()[:24]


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
        if v["id"] in e["vistos"] or huella_id(v["id"]) in e["vistos"]:   # (huella: se preparó en Oculto)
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
        if x.pop("rehaciendo", False):              # ya estaba hecho: se queda hecho (lo de YouTube sigue ahí)
            x["estado"] = "hecho"
            x.pop("reintentar_en", None)
        elif int(x.get("intentos") or 0) >= int(conf.get("max_intentos", 4)):
            x["estado"] = "error"
        else:
            x["estado"] = "esperando"
            # «No soy un robot» desde la IP de casa: insistir pronto lo empeora; 6 h
            horas = 6 if _robot(error) else 2 * int(x.get("intentos") or 1)
            x["reintentar_en"] = iso(ahora() + timedelta(hours=horas))
        x["actualizado"] = iso(ahora())
    x = _cambiar(ruta_estado, yt_id, cambio)
    error_corto = _explicar(error)
    if x["estado"] == "error":
        entregar.mandar(f"⚠️ 🌍 No he podido sacar los idiomas de «{x.get('titulo', yt_id)}» tras "
                        f"{x.get('intentos')} intentos: {error_corto}. Pídelo a mano cuando quieras.")
    elif x["estado"] == "hecho":
        entregar.mandar(f"⚠️ 🌍 No he podido rehacer los idiomas de «{x.get('titulo', yt_id)}»: {error_corto}. "
                        "Lo que ya estaba en YouTube sigue igual.")
    registro(f"[procesar] {yt_id}: {error}")


def _robot(error):
    return "not a bot" in str(error) or "Sign in to confirm" in str(error)


def _explicar(error):
    if _robot(error):
        return "YouTube pide comprobar que no es un robot desde la conexión de casa (pasa si se bajan muchos vídeos)"
    return str(error)


def _guardar_ya(e, ruta_estado):
    """Guarda y, en Actions, sube ya el estado a su rama: si este trabajo muere, la ronda sabe que está en marcha."""
    guardar(e, ruta_estado)
    if os.environ.get("GITHUB_ACTIONS") and os.environ.get("GH_TOKEN") and os.path.exists("herramientas/estado.sh"):
        try:
            p = subprocess.run(["bash", "herramientas/estado.sh", "guardar"], capture_output=True, text=True,
                               timeout=600)
            if p.returncode:
                print("[estado] no se pudo subir ya el estado: "
                      + red.sin_urls(((p.stdout + p.stderr).strip().splitlines() or ["?"])[-1])[:160])
        except (OSError, subprocess.SubprocessError) as ex:
            print(f"[estado] no se pudo subir ya el estado: {type(ex).__name__}")


def enmascarar(texto):
    """Que Actions tape `texto` en el registro de este trabajo (solo dentro de GitHub Actions)."""
    t = str(texto or "").strip()
    if os.environ.get("GITHUB_ACTIONS") and len(t) >= 8:
        for linea in t.splitlines():                # (::add-mask:: va por líneas)
            if len(linea.strip()) >= 8:
                print(f"::add-mask::{linea.strip()}", flush=True)


def _tapar(registro, ocultar):
    """`registro` que nunca escribe el id ni el título de un vídeo oculto (el registro de Actions es público)."""
    ocultar = [t for t in ocultar if t]

    def reg(m):
        m = red.sin_urls(m)
        for t in ocultar:
            m = m.replace(t, "(oculto)")
        registro(m)
    return reg


PUBLICADO = ("espanol", "titulos", "corregidos", "subtitulos")


def procesar(conf, ruta_estado, yt_id, trabajo, idiomas=None, a_mano=False, registro=print, oculto=False):
    """Todo el paquete de un vídeo (para el paso «publicar»). True si quedó preparado; None si no había nada que
    hacer. `oculto` (o un vídeo en Oculto pedido a mano): modo discreto, ver arriba."""
    todos = list(conf["idiomas"])
    raros = [c for c in (idiomas or []) if c not in conf["idiomas"]]
    if raros:                                       # mejor avisar que ignorarlos en silencio
        entregar.mandar(f"🌍 No conozco estos idiomas: {', '.join(raros)}. Los que hay: {', '.join(todos)}.")
        registro(f"[procesar] idiomas desconocidos: {', '.join(raros)}")
        return False
    e = cargar(ruta_estado)
    idiomas = list(idiomas or []) or todos
    esp = conf.get("espanol") or {}
    con_texto = [c for c in idiomas if conf["idiomas"][c].get("modo", "completo") in ("completo", "texto")]
    previo = e["videos"].get(yt_id) or {}
    # Pedido a mano solo de idiomas de títulos y con el español ya en YouTube: ni proxy, ni audio, ni Whisper
    solo_titulos = not con_texto and ("es" in ((previo.get("en_youtube") or {}).get("espanol") or [])
                                      or not esp.get("subir_subtitulos", True))
    if not solo_titulos and not fuente.proxy():
        # Sin el proxy de casa no se puede bajar nada: ni se cuenta como intento del vídeo
        registro("[procesar] sin el proxy de casa (Tailscale u omv-yt-proxy): lo dejo para la próxima ronda")
        if a_mano:
            entregar.mandar("🌍 El proxy de YouTube de casa no responde: no puedo bajar el vídeo. Pídelo otra vez "
                            "cuando el OMV y el contenedor estén en marcha.")
            return False
        return None                                 # (ronda automática: no es un fallo, sale en verde)
    acceso = youtube.token_acceso()
    vs = youtube.videos(acceso, [yt_id])
    v = vs[0] if vs else None
    # Oculto solo si se pidió así desde el principio («toca» ya lo vio oculto): uno que pasa a Oculto a mitad no se
    # cuela por otro camino (se avisa y ya)
    motivo = youtube.motivo_no_vale(v, conf, a_mano=a_mano, permitir_oculto=oculto)
    if motivo:                                      # (ni el id ni el título en el registro: es público)
        registro(f"[procesar] el vídeo pedido no vale: {motivo}")
        if a_mano:
            entregar.mandar(f"🌍 No saco idiomas de https://youtu.be/{yt_id}: {motivo}.")
        if yt_id in e["videos"]:
            fuera = any(p in motivo for p in ("público", "privado", "Cacharrear"))   # fuera del estado público
            _cambiar(ruta_estado, yt_id, lambda x: False if fuera else x.update(
                estado="descartado", error=motivo, actualizado=iso(ahora())))
        return False
    discreto = bool(oculto)
    if discreto:
        # Nada en el estado (ni id ni título) y nada de este vídeo en el registro público
        enmascarar(yt_id)
        enmascarar(v["titulo"])
        registro = _tapar(registro, [yt_id, v["titulo"] if len(v["titulo"]) >= 8 else ""])
        nombre, x = "_oculto", {}
    else:
        x = e["videos"].get(yt_id) or {}
        if x.get("estado") in ("procesando", "preparado") and not _toca(x, ahora()):
            registro("[procesar] ese vídeo ya está en marcha en otro trabajo: no lo repito")
            return None
        x = e["videos"].setdefault(yt_id, {"titulo": v["titulo"][:150], "publicado": v["publicado"], "intentos": 0})
        if x.get("estado") == "hecho":              # (pedido a mano de un vídeo ya hecho: cuenta de intentos nueva,
            x.update(intentos=0, rehaciendo=True)   #  y si falla se queda «hecho», no «error»)
        x.update(estado="procesando", intentos=int(x.get("intentos") or 0) + 1, actualizado=iso(ahora()))
        x.pop("reintentar_en", None)
        _guardar_ya(e, ruta_estado)
        # Al subirlo, estado.sh pudo mezclar lo que guardó otro trabajo: desde aquí se trabaja con lo del disco
        e = cargar(ruta_estado)
        x = e["videos"].get(yt_id) or {}
        if x.get("estado") == "hecho":
            registro("[procesar] otro trabajo acaba de terminar este vídeo: no lo repito")
            return None
        nombre = yt_id
    carpeta = os.path.join(trabajo, "tmp", nombre)
    salida = os.path.join(trabajo, "salida", nombre)

    def limpiar():
        shutil.rmtree(carpeta, ignore_errors=True)
        shutil.rmtree(salida, ignore_errors=True)

    def fallar(motivo):
        if discreto:                                # (al grupo privado sí: con su título)
            m = red.sin_urls(motivo)[:200]
            registro(f"[procesar] {m}")
            entregar.mandar(f"⚠️ 🌍 🔒 No he podido sacar los idiomas del vídeo oculto «{v['titulo']}»: "
                            f"{_explicar(m)}. Pídelo otra vez cuando quieras.")
            limpiar()
        else:
            _fallo(yt_id, ruta_estado, motivo, conf, registro)
    limpiar()
    os.makedirs(carpeta)
    os.makedirs(salida)
    avisos = []
    t0 = time.time()
    frases, wav = [], None
    if solo_titulos:
        registro("[procesar] solo títulos y descripciones (el español ya está en YouTube): sin bajar el audio")
    else:
        try:
            audio = fuente.bajar_audio(yt_id, carpeta)
            wav = fuente.a_wav(audio, os.path.join(carpeta, "original.wav"), conf["audio"]["tasa"])
            frases = fuente.agrupar(fuente.transcribir(audio, carpeta, conf.get("glosario_no_traducir") or [],
                                                       registro))
            registro(f"[procesar] {len(frases)} frases en {time.time() - t0:.0f} s")
        except Exception as ex:  # noqa: BLE001 (cualquier fallo aquí: se reintenta luego, nunca se queda colgado)
            fallar(f"{type(ex).__name__}: {ex}" if not isinstance(
                ex, (fuente.FalloFuente, ia.FalloIA, youtube.FalloYouTube)) else str(ex))
            return False
        if sum(len(f["texto"].split()) for f in frases) < 30:
            # Sin voz (solo música): no tiene sentido reintentarlo 4 veces
            if not discreto:
                _cambiar(ruta_estado, yt_id, lambda x: x.update(estado="descartado",
                                                                error="casi no se habla en el vídeo",
                                                                actualizado=iso(ahora())))
            limpiar()
            entregar.mandar(f"🔇 🌍 «{v['titulo']}» casi no tiene voz: no saco idiomas de él.")
            return False
        # 1.º El español: la transcripción revisada es la base de todo (subtítulos en español, traducciones y, en
        # YouTube, su doblaje y traducción automáticos)
        if esp.get("corregir", True):
            frases = traducir.corregir_espanol(conf, frases, registro)
        if esp.get("subir_subtitulos", True):
            with open(os.path.join(salida, "subtitulos_es.srt"), "w", encoding="utf-8") as f:
                f.write(traducir.srt(frases, [y["texto"] for y in frases]))
    # 2.º Títulos y descripciones en todos los idiomas: los que no hay, nuevos; los que ya están en YouTube (los de su
    # doblaje automático o de antes), revisados y corregidos solo si tienen errores de verdad
    info, leido = None, False
    for intento in range(2):
        try:
            info = youtube.localizaciones(youtube.token_acceso(), yt_id, conf, permitir_oculto=discreto)
            leido = True
            break
        except youtube.FalloYouTube as ex:
            registro(f"[procesar] no se pudieron leer las traducciones de YouTube ({red.sin_urls(ex)[:80]})")
            if intento == 0:
                time.sleep(3)
    candidatos = idiomas
    if not leido:                                   # (sin saber qué hay, ni se revisa ni se traduce a ciegas)
        candidatos = [c for c in idiomas if conf["idiomas"][c].get("modo") != "titulos"]
        saltados = [conf["idiomas"][c]["nombre"] for c in idiomas if c not in candidatos]
        if saltados:
            avisos.append("No pude leer las traducciones que ya tiene YouTube: sin revisar " + ", ".join(saltados))
    ya = {youtube_edicion.normal(k): d for k, d in ((info or {}).get("_textos") or {}).items()}
    # (lo que subimos o corregimos nosotros ya pasó las reglas y la revisión: no se vuelve a revisar en cada pasada)
    corregidos_antes = set((x.get("en_youtube") or {}).get("corregidos") or []) | set(
        (x.get("en_youtube") or {}).get("titulos") or [])
    nuevos, meta, corregir = [], {}, {}
    for c in candidatos:
        d = ya.get(youtube_edicion.normal(conf["idiomas"][c].get("yt") or c))
        if d is None:
            nuevos.append(c)
            continue
        # Una corrección por idioma y vídeo: si ya se corrigió y sigue cumpliendo las reglas, no se le pasa otra vez el
        # revisor (que no cambie el título en cada pasada); solo se rehace si rompe una regla objetiva
        if c in corregidos_antes and not traducir.problema(
                c, {"titulo": d.get("title"), "descripcion": d.get("description")}, v["titulo"], v["descripcion"]):
            registro(f"[traducir] {c}: ya la subimos o corregimos y cumple las reglas: no la reviso otra vez")
            continue
        try:
            r = traducir.revisar(conf, c, v["titulo"], v["descripcion"], d, registro)
        except ia.FalloIA as ex:                    # (revisar ya no lanza; por si acaso, que no tumbe el vídeo)
            registro(f"[traducir] {c}: no se pudo revisar ({str(ex)[:80]})")
            r = None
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
    if con_texto and not textos:
        fallar("no salió ningún subtítulo traducido")
        return False
    # Antes de entregar nada (y de que el artefacto, que es público, lo suba): ¿sigue siendo público (u oculto)?
    try:
        vs = youtube.videos(youtube.token_acceso(), [yt_id])
    except youtube.FalloYouTube as ex:
        fallar(str(ex))
        return False
    validos = ("public", "unlisted") if discreto else ("public",)
    if not vs or vs[0]["privacidad"] not in validos:
        limpiar()
        if discreto:
            entregar.mandar(f"🔒 🌍 «{v['titulo']}» ha pasado a privado o programado mientras se preparaba: no he "
                            "subido nada. Ponlo en Oculto y pídelo otra vez.")
        else:
            _cambiar(ruta_estado, yt_id, lambda x: False)
        registro("[procesar] el vídeo ha dejado de ser público mientras se preparaba: no entrego nada")
        return False
    entregar.empaquetar(salida, v, meta, conf, doblados, avisos)
    # Lo que necesita el paso siguiente («publicar»: sube a YouTube lo que tiene API y manda a Telegram el resto).
    # (Solo en el disco del trabajo: con un vídeo oculto no se sube a ningún sitio)
    with open(os.path.join(salida, "publicar.json"), "w", encoding="utf-8") as f:
        json.dump({"id": yt_id, "titulo": v["titulo"], "idiomas": candidatos, "completos": sorted(textos),
                   "doblados": sorted(doblados), "corregir": corregir, "oculto": discreto,
                   "espanol": os.path.exists(os.path.join(salida, "subtitulos_es.srt")), "avisos": avisos},
                  f, ensure_ascii=False)
    if not discreto:
        def final(x):
            # Si se pidió a mano solo una parte de los idiomas, se suma a lo que ya tenía (no lo pisa)
            x.update(estado="preparado", actualizado=iso(ahora()),
                     idiomas=sorted(set(x.get("idiomas") or []) | set(textos)),
                     doblados=sorted(set(x.get("doblados") or []) | set(doblados)))
        _cambiar(ruta_estado, yt_id, final)
    shutil.rmtree(carpeta, ignore_errors=True)
    registro(f"[procesar] {yt_id}: preparado en {(time.time() - t0) / 60:.0f} min ({', '.join(sorted(textos)) or 'solo títulos'}; "
             f"doblados: {', '.join(doblados) or 'ninguno'})")
    return True


def publicar(conf, ruta_estado, yt_id, trabajo, registro=print, oculto=False):
    """Paso aparte (es el único que ve la clave de edición): sube a YouTube los títulos, descripciones y
    subtítulos del paquete que dejó `procesar`, y manda a Telegram solo lo que hay que subir a mano (el audio
    doblado). True si llegó a Telegram; None si no había nada que publicar."""
    salida = os.path.join(trabajo, "salida", "_oculto" if oculto else yt_id)
    try:
        with open(os.path.join(salida, "publicar.json"), encoding="utf-8") as f:
            info = json.load(f)
    except (OSError, ValueError):
        return None
    if info.get("id") != yt_id:                     # (otro vídeo: no se publica nada)
        return None
    # Oculto o no, lo dice el evento (este paso), no un archivo que escribió el paso sin la clave de edición
    discreto = bool(oculto)
    if bool(info.get("oculto")) != discreto:
        registro("[publicar] el paquete no coincide con lo pedido (oculto o no): no publico nada")
        return False
    if discreto:
        enmascarar(yt_id)
        enmascarar(info.get("titulo"))
        registro = _tapar(registro, [yt_id, info.get("titulo") if len(info.get("titulo") or "") >= 8 else ""])
    try:
        avisos = list(info.get("avisos") or [])
        hecho = {"espanol": [], "titulos": [], "corregidos": [], "subtitulos": [], "ya_estaban": []}
        if conf.get("publicar_en_youtube", True):
            hecho, av = youtube_edicion.publicar(conf, yt_id, salida, info.get("completos") or [], registro,
                                                 idiomas=info.get("idiomas") or [], corregir=info.get("corregir") or {},
                                                 espanol=bool(info.get("espanol")), permitir_oculto=discreto)
            avisos += av
            if not discreto:                        # (vídeo público: los avisos también van al registro; los de uno
                for a in av:                        #  oculto pueden citar su texto: solo a Telegram)
                    registro(f"[publicar] aviso: {a}")
            if any("no es público" in a or "no es del canal" in a for a in av):
                shutil.rmtree(salida, ignore_errors=True)   # (que el artefacto público no lo suba)
                if discreto:
                    entregar.mandar(f"🔒 🌍 «{info.get('titulo')}» ya no está en Oculto (¿privado o programado?): no he "
                                    "subido nada. Ponlo en Oculto y pídelo otra vez.")
                else:
                    _cambiar(ruta_estado, yt_id, lambda x: False)
                registro("[publicar] el vídeo ya no es público: no entrego nada")
                return False
        ok = entregar.enviar(info, conf, salida, hecho, "" if discreto else _enlace_artefacto(), avisos,
                             oculto=discreto)
        publicado = any(hecho.get(k) for k in PUBLICADO)
        if discreto:
            if ok or publicado:                     # (cuando se publique, la ronda lo reconoce por su huella)
                e = cargar(ruta_estado)
                h = huella_id(yt_id)
                if h not in e["vistos"]:
                    e["vistos"] = (e["vistos"] + [h])[-300:]
                    guardar(e, ruta_estado)
            registro(f"[publicar] (oculto): {'algo subido a YouTube' if publicado else 'nada subido a YouTube'}; "
                     f"Telegram {'sí' if ok else 'no'}")
            return ok

        def final(x):
            pub = x.setdefault("en_youtube", {})   # («publicado» ya es la fecha del vídeo)
            for k in PUBLICADO:
                pub[k] = sorted(set(pub.get(k) or []) | set(hecho.get(k) or []))
            era = x.pop("rehaciendo", False)
            x["actualizado"] = iso(ahora())
            if ok:
                x["estado"] = "hecho"
                x.pop("error", None)
                x.pop("reintentar_en", None)
            elif era or publicado:
                # Ya está en YouTube (o ya estaba hecho): no se repite todo (audio, Whisper, IA, voz) por Telegram
                x["estado"] = "hecho"
                x["error"] = "no llegó a Telegram (el paquete está 7 días en GitHub)"
                x.pop("reintentar_en", None)
            else:
                x["error"] = "no llegó a Telegram"
                if int(x.get("intentos") or 0) >= int(conf.get("max_intentos", 4)):
                    x["estado"] = "error"           # (el paquete sigue 7 días en la ejecución de GitHub)
                else:
                    x["estado"] = "esperando"
                    x["reintentar_en"] = iso(ahora() + timedelta(hours=1))
        _cambiar(ruta_estado, yt_id, final)
        registro(f"[publicar] {yt_id}: títulos nuevos {', '.join(hecho['titulos']) or 'ninguno'}; corregidos "
                 f"{', '.join(hecho['corregidos']) or 'ninguno'}; subtítulos {', '.join(hecho['subtitulos']) or 'ninguno'}"
                 f"; Telegram {'sí' if ok else 'no'}")
        return ok
    finally:
        if discreto:
            shutil.rmtree(salida, ignore_errors=True)


def _probar(nombre, f):
    try:
        print(f"✅ {nombre}: {f()}")
        return True
    except Exception as ex:  # noqa: BLE001
        print(f"❌ {nombre}: {type(ex).__name__}: {red.sin_urls(ex)[:200]}")
        return False


def _proxy_responde():
    """generate_204 de YouTube por el proxy de casa (una petición: no se baja nada ni se pregunta por un vídeo)."""
    import urllib.request
    op = urllib.request.build_opener(urllib.request.ProxyHandler({"https": fuente.proxy(), "http": fuente.proxy()}))
    try:
        with op.open("https://www.youtube.com/generate_204", timeout=20) as r:
            return r.status
    except Exception as ex:  # noqa: BLE001
        raise RuntimeError(f"el proxy no responde ({type(ex).__name__})") from None


def diagnostico(conf, video_id="", parte="todo"):
    """Comprueba claves y servicios sin escribir nada. `parte`: "todo", "resto" (todo menos la clave de edición) o
    "edicion" (solo la clave de edición: en GitHub va en un paso aparte, sin yt-dlp ni edge-tts al lado)."""
    ok = True

    def edicion():
        if not youtube_edicion.credenciales():
            raise RuntimeError("falta YT_REFRESH_TOKEN_IDIOMAS: títulos y subtítulos no se subirán solos")
        youtube_edicion.token_acceso()              # (solo renueva el acceso y mira el permiso: no escribe nada)
        return "clave de edición válida (youtube.force-ssl)"
    if parte == "edicion":
        return _probar("YouTube (clave de edición)", edicion)

    def canal():
        cid, lista = youtube.subidas(youtube.token_acceso(), 5)
        if cid != conf["canal_id"]:
            raise RuntimeError(f"la clave es del canal {cid}")
        return f"{conf['canal_nombre']} ({cid}); {len(lista)} subidas leídas"
    ok &= _probar("YouTube (solo lectura)", canal)
    def proxy():
        if not fuente.proxy():
            raise RuntimeError("no hay YT_PROXY (Tailscale o el contenedor omv-yt-proxy)")
        if not shutil.which("yt-dlp"):
            raise RuntimeError("no hay yt-dlp")
        estado = _proxy_responde()
        if estado != 204:
            raise RuntimeError(f"YouTube respondió {estado} por el proxy")
        return "YouTube responde por el proxy de casa (204) y yt-dlp está instalado"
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
    if parte == "todo":
        ok &= _probar("YouTube (clave de edición)", edicion)
    ok &= _probar("Telegram (solo enviar)", lambda: f"el bot llega al grupo ({entregar.comprobar_chat()})")
    return ok
