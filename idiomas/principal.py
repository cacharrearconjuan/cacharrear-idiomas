"""Orquestación: mirar si hay vídeos nuevos, procesar uno (audio → Whisper → traducciones → doblajes →
paquete → YouTube y Telegram) y el diagnóstico. El estado (rama «estado», pública) solo guarda ids, títulos
de vídeos públicos y en qué punto va cada uno.

Modo discreto (un vídeo en Oculto, pedido a mano para preparar sus idiomas antes de programarlo): ni su id ni su
título van al estado, al registro público ni al paquete de GitHub; solo una huella en «vistos»: h:… si se hizo entero
(cuando se publique, la ronda no lo repite) o t:… si solo tiene los títulos y descripciones (`solo_titulos`) o la cuota
de YouTube lo dejó a medias (cuando se publique, la ronda hace el resto sin rehacer esos títulos). El título y los
archivos van solo al grupo privado de Telegram.

Transcripciones a medias (el cupo gratis de Whisper no da para el vídeo entero de una vez): lo ya transcrito espera en
«parciales», por huella y siempre sellado (paquete.sellar), y la ronda lo retoma. De un vídeo en Oculto, también su id
va dentro del sello; fuera solo quedan fechas y cuántas veces se ha retomado. Se borra al acabar o al descartarlo."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone

from . import youtube_edicion, entregar, fuente, ia, paquete, red, traducir, youtube
# (doblar, que usa numpy, se importa solo donde hace falta: «publicar» corre con python -S, solo con la biblioteca
#  estándar, sin site-packages)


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
            try:
                ia.cuota_cargar(e)                  # (Gemini gastados hoy por otra ronda)
            except Exception as ex:  # noqa: BLE001  (nunca deja el estado sin cargar)
                print(f"[estado] cuota de Gemini: {type(ex).__name__}")
            return e
    except (OSError, ValueError):
        pass
    return {"vistos": [], "videos": {}}


def guardar(e, ruta):
    try:
        ia.cuota_guardar(e)
    except Exception as ex:  # noqa: BLE001
        print(f"[estado] cuota de Gemini: {type(ex).__name__}")
    os.makedirs(os.path.dirname(os.path.abspath(ruta)), exist_ok=True)
    tmp = ruta + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(e, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, ruta)


def salida_github(clave, valor):
    ruta = os.environ.get("GITHUB_OUTPUT")
    if ruta:
        valor = " ".join(str(valor).split())          # (sin saltos de línea: nada de claves inyectadas)
        with open(ruta, "a", encoding="utf-8") as f:
            f.write(f"{clave}={valor}\n")


MUERTO_MIN = 230   # minutos sin noticias de un trabajo para darlo por muerto (más que el tope del trabajo en Actions)


def _toca(x, momento):
    r = fecha(x.get("reintentar_en"))
    if x.get("estado") in ("procesando", "preparado"):   # un trabajo que murió (tiempo agotado…): otra vez
        a = fecha(x.get("actualizado"))
        return not a or momento - a >= timedelta(minutes=MUERTO_MIN)
    return x.get("estado") in ("pendiente", "esperando") and (not r or r <= momento)


def siguiente(e, conf, momento=None):
    """El vídeo pendiente más antiguo que ya toca (los que fallaron esperan su turno). Mientras dure la pausa de
    descargas («no soy un robot» en la conexión de casa: insistir con otro vídeo lo alarga), solo los que esperan
    únicamente títulos (`pendientes_titulos`: no bajan nada)."""
    momento = momento or ahora()
    pausa = fecha(e.get("pausa_descarga_hasta"))
    en_pausa = bool(pausa and pausa > momento)
    pend = [(x.get("publicado") or "", k) for k, x in e["videos"].items()
            if _toca(x, momento) and int(x.get("intentos") or 0) < int(conf.get("max_intentos", 4))
            and (not en_pausa or x.get("pendientes_titulos"))]
    return min(pend)[1] if pend else ""


def vuelta_cuota(momento=None):
    """Las 9:05 siguientes en España: la cuota diaria de YouTube se renueva a medianoche de California (las 9:00, o las
    8:00 las pocas semanas al año en que no coinciden los cambios de hora)."""
    try:
        from zoneinfo import ZoneInfo
        zona = ZoneInfo("Europe/Madrid")
    except Exception:  # noqa: BLE001 (sin base de datos de husos: la hora de invierno, que nunca llega antes)
        zona = timezone(timedelta(hours=1))
    aqui = (momento or ahora()).astimezone(zona)
    las = aqui.replace(hour=9, minute=5, second=0, microsecond=0)
    if las <= aqui:
        las += timedelta(days=1)                    # (hora de reloj: también el día del cambio de hora)
    return las.astimezone(timezone.utc)


def _esperar_cuota(x):
    """Reintento cuando vuelva la cuota, sin gastar un intento (el que sumó la reserva se devuelve)."""
    x["estado"] = "esperando"
    x["intentos"] = max(0, int(x.get("intentos") or 0) - 1)
    x["reintentar_en"] = iso(vuelta_cuota())


def huella_id(yt_id, solo_titulos=False):
    """Huella irreversible del id de un vídeo oculto (para «vistos», sin dar el id): h:… si se hizo entero, t:… si
    solo tiene títulos (`solo_titulos`). Con clave (HMAC con YT_CLIENT_SECRET, que tienen los dos pasos que la usan:
    «toca» y «publicar»): sin ella no se puede probar id por id hasta dar con el bueno."""
    import hmac
    clave = os.environ.get("YT_CLIENT_SECRET", "").encode("utf-8")
    if not clave and os.environ.get("GITHUB_ACTIONS"):   # (en GitHub, sin clave no hay huella: mejor fallar)
        raise RuntimeError("falta YT_CLIENT_SECRET para la huella de los vídeos ocultos")
    firma = hmac.new(clave or b"idiomas", str(yt_id).encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return ("t:" if solo_titulos else "h:") + firma


TOPE_REANUDACIONES = 6                              # veces que se retoma una transcripción a medias
CADUCA_PARCIAL = timedelta(days=3)
ESPERAS_HASTA_MIN = 45                              # las esperas de Whisper acaban en los primeros 45 min del trabajo


def _caducado(p):
    a = fecha(p.get("actualizado"))
    return not a or ahora() - a > CADUCA_PARCIAL


def _parcial(e, yt_id):
    """(huella, entrada de «parciales», lo que lleva dentro). Sin nada guardado, o si no se puede abrir: (h, {}, None)."""
    if not e.get("parciales"):
        return "", {}, None
    h = huella_id(yt_id)
    p = e["parciales"].get(h)
    if not isinstance(p, dict):
        return h, {}, None
    try:
        return h, p, paquete.abrir_sello(p.get("sello"), h)
    except paquete.FalloPaquete:                    # (cambió la clave, o está dañado: se empieza de cero)
        return h, {}, None


def quitar_parcial(ruta_estado, yt_id):
    """Fuera lo transcrito a medias de este vídeo (ya está hecho, o no se va a hacer)."""
    e = cargar(ruta_estado)
    if e.get("parciales") and e["parciales"].pop(huella_id(yt_id), None) is not None:
        if not e["parciales"]:
            e.pop("parciales")
        guardar(e, ruta_estado)


def _retomar(e, h, discreto):
    """Apunta que se retoma (también si luego el trabajo muere: así no se repite sin fin). De uno oculto, además, lo
    reserva: no tiene entrada en «videos»."""
    p = e["parciales"][h]
    p["reanudaciones"] = int(p.get("reanudaciones") or 0) + 1
    p["actualizado"] = iso(ahora())
    if discreto:
        p["estado"] = "procesando"


def _hora_es(dt):
    try:
        from zoneinfo import ZoneInfo
        return dt.astimezone(ZoneInfo("Europe/Madrid")).strftime("%H:%M")
    except Exception:  # noqa: BLE001 (sin base de datos de husos)
        return dt.strftime("%H:%M UTC")


def _aplazar(ruta_estado, yt_id, v, ex, discreto, pedido, registro):
    """Whisper pide esperar más de lo que cabe: guarda lo transcrito y deja el vídeo para otra ronda, sin gastar un
    intento. False si ya se ha retomado demasiadas veces o no se puede guardar."""
    e = cargar(ruta_estado)
    h = huella_id(yt_id)
    p = (e.get("parciales") or {}).get(h) or {}
    veces = int(p.get("reanudaciones") or 0)
    if veces >= TOPE_REANUDACIONES:
        return False
    try:
        sello = paquete.sellar(dict(pedido, id=yt_id, titulo=v["titulo"], whisper=ex.progreso), h)
    except paquete.FalloPaquete:
        return False
    cuando = ahora() + timedelta(seconds=int(min(86400, max(600, ex.espera))))
    p = {"sello": sello, "reanudaciones": veces, "actualizado": iso(ahora())}
    if discreto:
        p.update(oculto=True, estado="esperando", reintentar_en=iso(cuando))
    else:
        x = e["videos"].setdefault(yt_id, {})
        x.pop("trabajo_id", None)
        x.update(estado="esperando", intentos=max(0, int(x.get("intentos") or 0) - 1), reintentar_en=iso(cuando),
                 error="transcripción a medias: espera al cupo de Whisper", actualizado=iso(ahora()))
    e.setdefault("parciales", {})[h] = p
    guardar(e, ruta_estado)
    hechos, total = ex.progreso["trozos"], len(ex.progreso["duraciones"])
    registro(f"[procesar] transcripción a medias ({hechos} de {total} trozos): sigo en otra ronda, en "
             f"{(cuando - ahora()).total_seconds() / 60:.0f} min")
    if not veces:
        entregar.mandar(f"⏳ 🌍 {'🔒 ' if discreto else ''}«{v['titulo']}» es largo para el cupo gratis de Whisper (30 min de "
                        f"audio por hora): llevo {hechos} de {total} partes. Sigo yo solo a partir de las "
                        f"{_hora_es(cuando)}; no hace falta que lo pidas otra vez.")
    return True


def oculto_a_medias(conf, ruta_estado, registro=print):
    """El id del vídeo en Oculto cuya transcripción toca retomar ("" si ninguno). Limpia los que ya no se pueden."""
    e = cargar(ruta_estado)
    momento, pausa = ahora(), fecha(e.get("pausa_descarga_hasta"))
    for h, p in sorted((e.get("parciales") or {}).items(), key=lambda hp: str(hp[1].get("reintentar_en") or "")):
        if not p.get("oculto") or not _caducado(p) and (not _toca(p, momento) or (pausa and pausa > momento)):
            continue
        try:
            d = paquete.abrir_sello(p.get("sello"), h)
            yt_id, titulo = d["id"], d["titulo"]
        except (paquete.FalloPaquete, KeyError, TypeError):
            yt_id = titulo = ""
        if not yt_id or huella_id(yt_id) != h:
            motivo = "no he podido recuperar lo que llevaba hecho"
        else:
            enmascarar(yt_id)
            enmascarar(titulo)
            if _caducado(p):
                motivo = "lleva días sin poder seguir"
            elif int(p.get("reanudaciones") or 0) >= TOPE_REANUDACIONES:
                motivo = "se ha cortado demasiadas veces"
            else:
                vs = youtube.videos(youtube.token_acceso(), [yt_id])
                if vs and vs[0]["privacidad"] == "public":   # (ya se publicó: lo hace la ronda como a los demás)
                    _sin_reserva(ruta_estado, h)
                    continue
                motivo = youtube.motivo_no_vale(vs[0] if vs else None, conf, a_mano=True, permitir_oculto=True)
                if not motivo:
                    registro("[mirar] toca: seguir con un vídeo en Oculto (modo discreto)")
                    return yt_id
        e2 = cargar(ruta_estado)
        (e2.get("parciales") or {}).pop(h, None)
        if not e2.get("parciales"):
            e2.pop("parciales", None)
        guardar(e2, ruta_estado)
        registro("[mirar] un vídeo en Oculto a medias ya no se puede seguir: lo dejo")
        entregar.mandar(f"⚠️ 🌍 🔒 No sigo con los idiomas {'de «' + titulo + '»' if titulo else 'de un vídeo oculto'}: {motivo}. "
                        "Pídelo otra vez cuando quieras.")
    return ""


def _sin_reserva(ruta_estado, h):
    """Un vídeo que estaba en Oculto ya es público: lo transcrito sigue valiendo, pero lo lleva «videos»."""
    e = cargar(ruta_estado)
    p = (e.get("parciales") or {}).get(h) or {}
    for k in ("oculto", "estado", "reintentar_en"):
        p.pop(k, None)
    guardar(e, ruta_estado)


def _hecho_entero(x, conf):
    """¿Lo que se pidió a mano de este vídeo ya cubre todo lo que haría la ronda? (`revisados`: ver procesar)."""
    todo = set(conf["idiomas"]) | ({"es"} if (conf.get("espanol") or {}).get("subir_subtitulos", True) else set())
    return todo <= set(x.get("revisados") or [])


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
        if v["id"] in e["vistos"] or huella_id(v["id"]) in e["vistos"]:   # (huella: se preparó entero en Oculto)
            continue
        # Aún privado, oculto o sin emitir: ni se apunta (cuando salga público, se verá)
        if v["privacidad"] != "public" or v["emision"] != "none":
            continue
        # Pedido a mano antes de que lo viera la ronda: ni se pisa ni se repite. En marcha o esperando su reintento, se
        # deja (se mirará al acabar); hecho entero o descartado, visto; hecho solo en parte, la ronda hace el resto
        x = e["videos"].get(v["id"]) or {}
        if x.get("estado") in ("pendiente", "procesando", "preparado", "esperando"):
            continue
        # Ya público: su huella t:… (solo tenía los títulos) deja paso al id, y el vídeo se hace entero
        t = huella_id(v["id"], solo_titulos=True)
        con_titulos = t in e["vistos"]
        e["vistos"] = [y for y in e["vistos"] if y != t] + [v["id"]]
        motivo = youtube.motivo_no_vale(v, conf)
        if primera or motivo or x.get("estado") == "descartado" or (
                x.get("estado") == "hecho" and _hecho_entero(x, conf)):
            continue
        x.pop("error", None)
        e["videos"][v["id"]] = dict(x, estado="pendiente", titulo=v["titulo"][:150], publicado=v["publicado"],
                                    intentos=0, actualizado=iso(ahora()))
        if con_titulos:                             # (los títulos que ya tiene no se vuelven a revisar)
            e["videos"][v["id"]]["titulos_hechos"] = True
        registro(f"[mirar] nuevo: {v['id']} «{v['titulo'][:80]}»")
    if primera:
        e["desde"] = iso(ahora())
        registro(f"[mirar] primera vez: {len(e['vistos'])} vídeos apuntados como ya vistos")
    e["vistos"] = e["vistos"][-300:]
    for h, p in list((e.get("parciales") or {}).items()):   # (los de Oculto, en oculto_a_medias, que avisa)
        if _caducado(p) and not p.get("oculto"):
            e["parciales"].pop(h)
    if not e.get("parciales"):
        e.pop("parciales", None)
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


def _categoria_error(motivo):
    """Categoría genérica para logs/estado en modo discreto (sin texto libre de excepciones externas)."""
    m = str(motivo or "").lower()
    if _robot(motivo):
        return "bloqueo de YouTube"
    if "traducciones de youtube" in m or "youtube" in m:
        return "error de YouTube"
    if "tiempo agotado" in m or "timeout" in m:
        return "tiempo agotado"
    if "proxy" in m or "conexión" in m or "red" in m or "urlerror" in m:
        return "error de red/proxy"
    if "gemini" in m or "groq" in m or "subtítulo" in m:
        return "error de IA/subtítulos"
    return "error al procesar el vídeo"


def _fallo(yt_id, ruta_estado, motivo, conf, registro, oculto=False, definitivo=False):
    error = red.sin_urls(motivo)[:200]
    publico = _categoria_error(motivo) if oculto else error

    def cambio(x):
        x["error"] = publico
        x.pop("trabajo_id", None)
        if x.pop("rehaciendo", False):              # ya estaba hecho: se queda hecho (lo de YouTube sigue ahí)
            x["estado"] = "hecho"
            x.pop("reintentar_en", None)
        elif youtube.sin_cuota(error):
            _esperar_cuota(x)
        elif definitivo or int(x.get("intentos") or 0) >= int(conf.get("max_intentos", 4)):
            x["estado"] = "error"
        else:
            x["estado"] = "esperando"
            # «No soy un robot» desde la IP de casa: insistir pronto lo empeora; lo que dure la pausa de descargas
            horas = int(conf.get("pausa_robot_h", 8)) if _robot(error) else 2 * int(x.get("intentos") or 1)
            x["reintentar_en"] = iso(ahora() + timedelta(hours=horas))
        x["actualizado"] = iso(ahora())
    x = _cambiar(ruta_estado, yt_id, cambio)
    if x["estado"] != "esperando":
        quitar_parcial(ruta_estado, yt_id)
    if _robot(error):                               # pausa de descargas para todos los vídeos, no solo este
        e = cargar(ruta_estado)
        hasta = iso(ahora() + timedelta(hours=int(conf.get("pausa_robot_h", 8))))
        if hasta > str(e.get("pausa_descarga_hasta") or ""):
            e["pausa_descarga_hasta"] = hasta
            guardar(e, ruta_estado)
    error_corto = _explicar(error)
    if x["estado"] == "error":
        tras = "" if definitivo else f" tras {x.get('intentos')} intentos"
        entregar.mandar(f"⚠️ 🌍 No he podido sacar los idiomas de «{x.get('titulo', yt_id)}»{tras}: {error_corto}. "
                        "Pídelo a mano cuando quieras.")
    elif x["estado"] == "hecho":
        entregar.mandar(f"⚠️ 🌍 No he podido rehacer los idiomas de «{x.get('titulo', yt_id)}»: {error_corto}. "
                        "Lo que ya estaba en YouTube sigue igual.")
    registro(f"[procesar] {'(oculto)' if oculto else yt_id}: {publico}")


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
            p = subprocess.run(["bash", "herramientas/estado.sh", "guardar", "rapido"], capture_output=True,
                               text=True, timeout=660)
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
    patrones = []
    for t in ocultar:
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", t):
            patrones.append(re.compile(rf"https?://(?:www\.|m\.)?(?:youtu\.be/|youtube\.com/watch\?v=){re.escape(t)}[^\s)\]]*", re.I))
        patrones.append(re.compile(re.escape(t), re.I))

    def reg(m):
        txt = str(m)
        for p in patrones:
            txt = p.sub("(oculto)", txt)
        registro(red.sin_urls(txt))
    return reg


PUBLICADO = ("espanol", "titulos", "corregidos", "subtitulos")             # lo que se subió de verdad
EN_YOUTUBE = PUBLICADO + ("espanol_ya_estaba", "subtitulos_ya_estaban")    # lo que se apunta en el estado


def procesar(conf, ruta_estado, yt_id, trabajo, idiomas=None, a_mano=False, registro=print, oculto=False,
             forzar_solo_titulos=False, retoma=False):
    """Todo el paquete de un vídeo (para el paso «publicar»). True si quedó preparado; None si no había nada que
    hacer (o si la transcripción sigue en otra ronda). `oculto` (o un vídeo en Oculto pedido a mano): modo discreto, ver
    arriba. `retoma`: la ronda sigue con uno oculto que se quedó a medias (nadie lo acaba de pedir)."""
    todos = list(conf["idiomas"])
    # «pt-br», «ZH-cn»… valen igual que «pt-BR» y «zh-CN» (y sin repetir)
    por_minusculas = {c.lower(): c for c in todos}
    idiomas = list(dict.fromkeys(por_minusculas.get(str(c).strip().lower(), c) for c in idiomas or []))
    raros = [c for c in idiomas if c not in conf["idiomas"]]
    if raros:                                       # mejor avisar que ignorarlos en silencio
        entregar.mandar(f"🌍 No conozco estos idiomas: {', '.join(raros)[:200]}. Los que hay: {', '.join(todos)}.")
        # (al registro público, solo lo que parece un código de idioma: el campo es texto libre)
        codigos = [c for c in raros if re.fullmatch(r"[A-Za-z-]{1,10}", c)]
        registro(f"[procesar] {len(raros)} idioma(s) desconocido(s)" + (f": {', '.join(codigos)}" if codigos else ""))
        return False
    e = cargar(ruta_estado)
    previo = e["videos"].get(yt_id) or {}
    tras_cuota, ya_entregados = False, set()
    if not oculto and not a_mano and not idiomas and previo.get("pendientes_cuota"):
        # Ronda automática de un vídeo que se quedó a medias por la cuota de YouTube: solo los idiomas que faltan, y
        # sin repetir los audios ni los capítulos que ya llegaron a Telegram
        idiomas = [c for c in previo["pendientes_cuota"] if c in conf["idiomas"]]
        tras_cuota = True
        if previo.get("audio_entregado"):
            ya_entregados = set(previo.get("doblados") or [])
        registro(f"[procesar] lo que faltó por la cuota de YouTube: {', '.join(idiomas) or 'todo'}")
    elif not oculto and not a_mano and not idiomas and previo.get("pendientes_titulos"):
        # Ronda automática de un vídeo al que le faltaron títulos: solo esos, sin bajar nada
        idiomas = [c for c in previo["pendientes_titulos"] if c in conf["idiomas"]]
        forzar_solo_titulos = True
        registro(f"[procesar] títulos pendientes de la otra vez: {', '.join(idiomas) or 'ninguno'}")
    # Lo transcrito a medias en otra ronda, con lo que se pidió entonces (si ahora no se pide otra cosa)
    h_parcial, _, guardado = _parcial(e, yt_id) if not forzar_solo_titulos else ("", {}, None)

    def soltar():                                   # (un pedido de solo títulos no toca lo que otro dejó a medias)
        if not forzar_solo_titulos:
            quitar_parcial(ruta_estado, yt_id)
    # (de uno que estaba en Oculto y ya es público, solo vale lo transcrito: la ronda lo hace entero)
    pedido = guardado if guardado and bool(guardado.get("oculto")) == bool(oculto) else {}
    if (retoma or not a_mano) and not idiomas and not tras_cuota:
        idiomas = [c for c in pedido.get("idiomas") or [] if c in conf["idiomas"]]
    pedido_a_mano = bool(a_mano or pedido.get("a_mano"))   # (los largos solo valen pedidos a mano)
    idiomas = list(idiomas or []) or todos
    esp = conf.get("espanol") or {}
    con_texto = [c for c in idiomas if conf["idiomas"][c].get("modo", "completo") in ("completo", "texto")]
    # Pedido a mano solo de idiomas de títulos y con el español ya en YouTube: ni proxy, ni audio, ni Whisper
    en_yt = previo.get("en_youtube") or {}
    solo_titulos = not con_texto and ("es" in (en_yt.get("espanol") or []) or "es" in (en_yt.get("espanol_ya_estaba")
                                      or []) or not esp.get("subir_subtitulos", True))
    if forzar_solo_titulos:                         # (pedido así: ni proxy, ni audio, ni Whisper, ni doblaje)
        con_texto, solo_titulos = [], True
    pausa = fecha(e.get("pausa_descarga_hasta"))
    if not a_mano and not solo_titulos and pausa and pausa > ahora():
        registro("[procesar] pausa de descargas («no soy un robot» en la conexión de casa): lo dejo para luego")
        return None
    if not solo_titulos and not fuente.proxy():
        # Sin el proxy de casa no se puede bajar nada: ni se cuenta como intento del vídeo
        registro("[procesar] sin el proxy de casa (Tailscale u omv-yt-proxy): lo dejo para la próxima ronda")
        if a_mano and not retoma:
            entregar.mandar("🌍 El proxy de YouTube de casa no responde: no puedo bajar el vídeo. Pídelo otra vez "
                            "cuando el OMV y el contenedor estén en marcha.")
            return False
        return None                                 # (ronda automática: no es un fallo, sale en verde)
    acceso = youtube.token_acceso()
    vs = youtube.videos(acceso, [yt_id])
    v = vs[0] if vs else None
    # Privado o estreno programado solo se acepta cuando se pidió explícitamente a mano con solo_titulos=true
    solo_titulos_explicito = bool(a_mano and forzar_solo_titulos)
    motivo = youtube.motivo_no_vale(
        v, conf, a_mano=pedido_a_mano, permitir_oculto=oculto, solo_titulos=solo_titulos_explicito)
    if motivo:                                      # (ni el id ni el título en el registro: es público)
        registro(f"[procesar] el vídeo pedido no vale: {motivo}")
        soltar()
        if a_mano:
            entregar.mandar(f"🌍 No saco idiomas de https://youtu.be/{yt_id}: {motivo}.")
        if yt_id in e["videos"]:
            fuera = any(p in motivo for p in ("público", "privado", "Cacharrear"))   # fuera del estado público
            _cambiar(ruta_estado, yt_id, lambda x: False if fuera else x.update(
                estado="descartado", error=motivo, actualizado=iso(ahora())))
        return False
    privado_solo_tit = bool(solo_titulos_explicito and v and (
        v["privacidad"] == "private" or v.get("emision") == "upcoming"))
    discreto = bool(oculto or privado_solo_tit)
    permitir_privado = bool(discreto and solo_titulos_explicito)
    if discreto:
        # Nada en el estado (ni id ni título) y nada de este vídeo en el registro público
        enmascarar(yt_id)
        enmascarar(v["titulo"])
        registro = _tapar(registro, [yt_id, v["titulo"] if len(v["titulo"]) >= 8 else ""])
        nombre, x = "_oculto", {}
        if guardado:
            p = e["parciales"][h_parcial]
            if p.get("estado") == "procesando" and not _toca(p, ahora()):
                registro("[procesar] ese vídeo ya está en marcha en otro trabajo: no lo repito")
                if not retoma:
                    entregar.mandar("🌍 🔒 Ese vídeo ya se está procesando en otra ronda; si querías otras opciones, "
                                    "pídelo cuando acabe.")
                return None
            _retomar(e, h_parcial, True)
            _guardar_ya(e, ruta_estado)
    else:
        x = e["videos"].get(yt_id) or {}
        if x.get("estado") in ("procesando", "preparado") and not _toca(x, ahora()):
            registro("[procesar] ese vídeo ya está en marcha en otro trabajo: no lo repito")
            return None
        x = e["videos"].setdefault(yt_id, {"titulo": v["titulo"][:150], "publicado": v["publicado"], "intentos": 0})
        if x.get("estado") == "hecho":              # (pedido a mano de un vídeo ya hecho: cuenta de intentos nueva,
            x.update(intentos=0, rehaciendo=True)   #  y si falla se queda «hecho», no «error»)
        # Quién lo reserva: si dos trabajos lo cogen a la vez, al mezclar gana uno y el otro se retira
        run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
        mi_id = (f"{run_id}-{os.environ.get('GITHUB_RUN_ATTEMPT', '1').strip()}" if run_id
                 else os.urandom(8).hex())
        x.update(estado="procesando", intentos=int(x.get("intentos") or 0) + 1, actualizado=iso(ahora()),
                 trabajo_id=mi_id)
        x.pop("reintentar_en", None)
        if guardado:
            _retomar(e, h_parcial, False)
        _guardar_ya(e, ruta_estado)
        # Al subirlo, estado.sh pudo mezclar lo que guardó otro trabajo: desde aquí se trabaja con lo del disco
        e = cargar(ruta_estado)
        x = e["videos"].get(yt_id) or {}
        if x.get("estado") == "hecho":
            registro("[procesar] otro trabajo acaba de terminar este vídeo: no lo repito")
            return None
        if x.get("estado") in ("procesando", "preparado") and x.get("trabajo_id") != mi_id:
            registro("[procesar] otro trabajo ha reservado este vídeo a la vez: me retiro")
            if a_mano:
                entregar.mandar("🌍 Este vídeo ya se está procesando en otra ronda; si querías otras opciones, "
                                "pídelo cuando acabe.")
            return None
        nombre = yt_id
    carpeta = os.path.join(trabajo, "tmp", nombre)
    salida = os.path.join(trabajo, "salida", nombre)

    def limpiar():
        shutil.rmtree(carpeta, ignore_errors=True)
        shutil.rmtree(salida, ignore_errors=True)

    def fallar(motivo, oculto=None, definitivo=False):
        es_oculto = discreto if oculto is None else bool(oculto)
        if es_oculto:                                # (al grupo privado sí: con su título)
            m = red.sin_urls(motivo)[:200]
            registro(f"[procesar] (oculto): {_categoria_error(motivo)}")
            entregar.mandar(f"⚠️ 🌍 🔒 No he podido sacar los idiomas del vídeo oculto «{v['titulo']}»: "
                            f"{_explicar(m)}. Pídelo otra vez cuando quieras.")
            soltar()
            limpiar()
        else:
            _fallo(yt_id, ruta_estado, motivo, conf, registro, definitivo=definitivo)
    limpiar()
    os.makedirs(carpeta)
    os.makedirs(salida)
    avisos = []
    t0 = time.time()
    # Antes de bajar nada (proxy de casa, Whisper, Gemini): qué traducciones tiene ya YouTube. Si no se pueden leer,
    # no se sigue a ciegas
    info = None
    for intento in range(2):
        try:
            info = youtube.localizaciones(youtube.token_acceso(), yt_id, conf,
                                          permitir_oculto=discreto, permitir_privado=permitir_privado)
            break
        except youtube.FalloYouTube as ex:
            registro(f"[procesar] no se pudieron leer las traducciones de YouTube ({red.sin_urls(ex)[:80]})")
            if intento == 1:
                fallar(f"no se pudieron leer las traducciones de YouTube: {red.sin_urls(ex)[:120]}")
                return False
            time.sleep(3)
    if info is None:                                # (ya no es público/oculto/privado permitido, o no es del canal)
        limpiar()
        soltar()
        if discreto:
            if permitir_privado:
                entregar.mandar(f"🔒 🌍 «{v['titulo']}» ya no es accesible en el canal: no he hecho nada. "
                                "Comprueba su visibilidad y pídelo otra vez.")
            else:
                entregar.mandar(f"🔒 🌍 «{v['titulo']}» ya no está en Oculto (¿privado o programado?): no he hecho nada. "
                                "Ponlo en Oculto y pídelo otra vez.")
        else:
            _cambiar(ruta_estado, yt_id, lambda x: False)
            if a_mano:
                entregar.mandar(f"🌍 «{v['titulo']}» ya no es público (o no se puede leer): no he hecho nada.")
        registro("[procesar] el vídeo ha dejado de ser público mientras se preparaba: no hago nada")
        return False
    frases, wav = [], None
    if solo_titulos:
        registro("[procesar] solo títulos y descripciones (el español ya está en YouTube): sin bajar el audio")
    else:
        try:
            audio = fuente.bajar_audio(yt_id, carpeta)
            wav = fuente.a_wav(audio, os.path.join(carpeta, "original.wav"), conf["audio"]["tasa"])
            frases = fuente.agrupar(fuente.transcribir(audio, carpeta, conf.get("glosario_no_traducir") or [], registro,
                                                       (guardado or {}).get("whisper"), t0 + 60 * ESPERAS_HASTA_MIN))
            registro(f"[procesar] {len(frases)} frases en {time.time() - t0:.0f} s")
        except fuente.CupoWhisper as ex:
            if _aplazar(ruta_estado, yt_id, v, ex, discreto, {"idiomas": idiomas, "a_mano": pedido_a_mano, "oculto": discreto},
                        registro):
                limpiar()
                return None
            fallar(str(ex), definitivo=True)
            return False
        except Exception as ex:  # noqa: BLE001 (cualquier fallo aquí: se reintenta luego, nunca se queda colgado)
            fallar(f"{type(ex).__name__}: {ex}" if not isinstance(
                ex, (fuente.FalloFuente, ia.FalloIA, youtube.FalloYouTube)) else str(ex))
            return False
        if sum(len(f["texto"].split()) for f in frases) < 30:
            soltar()
            # Sin voz (solo música): no tiene sentido reintentarlo 4 veces
            if not discreto:
                def descartar(x):
                    x.pop("trabajo_id", None)
                    x.update(estado="descartado", error="casi no se habla en el vídeo", actualizado=iso(ahora()))
                _cambiar(ruta_estado, yt_id, descartar)
            limpiar()
            entregar.mandar(f"🔇 🌍 «{v['titulo']}» casi no tiene voz: no saco idiomas de él.")
            return False
        # 1.º El español: la transcripción revisada es la base de todo (subtítulos en español, traducciones y, en
        # YouTube, su doblaje y traducción automáticos)
        if esp.get("corregir", True):
            resumen = {}
            frases = traducir.corregir_espanol(conf, frases, registro, resumen=resumen)
            if frases and not resumen.get("ok") and resumen.get("fallo"):
                # Sin el español revisado no se sigue: es la base de todo lo demás
                fallar("No se pudieron revisar los subtítulos en español (Gemini no disponible)")
                return False
            if resumen.get("fallo"):
                avisos.append(f"Español: {resumen['fallo']} tanda(s) de la transcripción sin revisar (van tal cual "
                              "las dejó Whisper)")
        if esp.get("subir_subtitulos", True):
            with open(os.path.join(salida, "subtitulos_es.srt"), "w", encoding="utf-8") as f:
                f.write(traducir.srt(frases, [y["texto"] for y in frases]))
    # 2.º Títulos y descripciones en todos los idiomas: los que no hay, nuevos; los que ya están en YouTube (los de su
    # doblaje automático o de antes), revisados y corregidos solo si tienen errores de verdad
    candidatos = idiomas
    ya = {youtube_edicion.normal(k): d for k, d in ((info or {}).get("_textos") or {}).items()}
    # (lo que subimos o corregimos nosotros ya pasó las reglas y la revisión: no se vuelve a revisar en cada pasada)
    corregidos_antes = set((x.get("en_youtube") or {}).get("corregidos") or []) | set(
        (x.get("en_youtube") or {}).get("titulos") or [])
    if x.get("titulos_hechos"):                     # (los puso `solo_titulos` antes de publicarse)
        corregidos_antes |= set(candidatos)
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
    motivos = {}
    if nuevos:
        meta.update(traducir.metadatos(conf, v["titulo"], v["descripcion"], nuevos, registro, motivos))
    for c in nuevos:
        if c not in meta:
            largo = traducir.es_de_largo(motivos.get(c))
            if largo == "descripcion":
                avisos.append(f"{conf['idiomas'][c]['nombre']}: superó el límite de 5.000 bytes de YouTube tras "
                              "acortar; acorta un poco la descripción en español")
            elif largo == "titulo":
                avisos.append(f"{conf['idiomas'][c]['nombre']}: el título pasa de 100 caracteres tras acortar; "
                              "acorta un poco el título en español")
            else:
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
        if not conf["idiomas"][c].get("doblar") or c not in textos or c in ya_entregados:
            continue
        try:
            from . import doblar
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
    validos = ("public", "unlisted", "private") if permitir_privado else (
        ("public", "unlisted") if discreto else ("public",))
    if not vs or vs[0]["privacidad"] not in validos:
        limpiar()
        soltar()
        if discreto:
            if permitir_privado:
                entregar.mandar(f"🔒 🌍 «{v['titulo']}» ya no es accesible en el canal: no he subido nada. "
                                "Comprueba su visibilidad y pídelo otra vez.")
            else:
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
                   "solo_titulos": bool(solo_titulos),
                   "espanol": os.path.exists(os.path.join(salida, "subtitulos_es.srt")), "avisos": avisos},
                  f, ensure_ascii=False)
    if not discreto:
        def final(x):
            # Si se pidió a mano solo una parte de los idiomas, se suma a lo que ya tenía (no lo pisa)
            # («revisados»: los idiomas de los que ya se hizo todo lo que les toca; de una pasada de solo títulos, los que
            #  no llevan más que eso)
            hechos = [c for c in candidatos if not solo_titulos or conf["idiomas"][c].get("modo") == "titulos"]
            if frases and not solo_titulos:
                hechos.append("es")
            x.update(estado="preparado", actualizado=iso(ahora()),
                     revisados=sorted(set(x.get("revisados") or []) | set(hechos)),
                     idiomas=sorted(set(x.get("idiomas") or []) | set(textos)),
                     doblados=sorted(set(x.get("doblados") or []) | set(doblados)))
        _cambiar(ruta_estado, yt_id, final)
    soltar()                                        # (ya no hace falta: el resto va en el paquete)
    shutil.rmtree(carpeta, ignore_errors=True)
    if frases and not solo_titulos and not tras_cuota:
        try:
            from . import capitulos
            dur = int(v.get("segundos") or (frases[-1].get("fin") if isinstance(frases[-1], dict) else 0) or 0)
            bloque = capitulos.generar_capitulos(conf, frases, dur, v.get("titulo", ""), v.get("descripcion", ""),
                                                 registro=registro, oculto=discreto)
            if bloque:
                ok_cap = entregar.mandar_capitulos(bloque, titulo="" if discreto else v.get("titulo", ""),
                                                   oculto=discreto)
                registro("[capitulos] Capítulos enviados por Telegram" if ok_cap
                         else "[capitulos] no se pudieron enviar los capítulos")
            else:
                registro("[capitulos] Capítulos omitidos")
        except Exception as ex:  # noqa: BLE001 (un fallo en capítulos nunca rompe procesar ni publicar)
            registro(f"[capitulos] error ({type(ex).__name__})")
    registro(f"[procesar] {yt_id}: preparado en {(time.time() - t0) / 60:.0f} min ({', '.join(sorted(textos)) or 'solo títulos'}; "
             f"doblados: {', '.join(doblados) or 'ninguno'})")
    return True


def _evento_autoriza_privado(solo_titulos_cli=False):
    """Seguridad cero-confianza: solo autoriza vídeos privados si el evento de GitHub (GITHUB_EVENT_PATH) pidió
    explícitamente modo=procesar y solo_titulos=true. Si no hay evento (ejecución local/tests), acepta el flag
    explícito solo_titulos_cli."""
    ruta_ev = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if ruta_ev:
        try:
            with open(ruta_ev, encoding="utf-8") as f:
                ent = (json.load(f) or {}).get("inputs") or {}
        except (OSError, ValueError, AttributeError):
            return False
        return (ent.get("modo") == "procesar"
                and str(ent.get("solo_titulos") or "").lower() in ("1", "true"))
    return bool(solo_titulos_cli)


def publicar(conf, ruta_estado, yt_id, trabajo, registro=print, oculto=False, solo_titulos_cli=False):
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
    # Cero-confianza para vídeos privados: ni publicar.json ni env pueden habilitarlo sin evento + paquete limpio
    paquete_sin_subtitulos = (
        not (info.get("completos") or [])
        and not bool(info.get("espanol"))
        and bool(info.get("solo_titulos"))
        and not os.path.exists(os.path.join(salida, "subtitulos_es.srt"))
        and not any(n.startswith("subtitulos_") and n.endswith(".srt")
                    for n in (os.listdir(salida) if os.path.isdir(salida) else []))
    )
    permitir_privado = bool(discreto and _evento_autoriza_privado(solo_titulos_cli) and paquete_sin_subtitulos)
    if discreto:
        enmascarar(yt_id)
        enmascarar(info.get("titulo"))
        registro = _tapar(registro, [yt_id, info.get("titulo") if len(info.get("titulo") or "") >= 8 else ""])
    try:
        avisos = list(info.get("avisos") or [])
        hecho, sin_cuota = youtube_edicion.vacio(), False
        h, t = (huella_id(yt_id), huella_id(yt_id, solo_titulos=True)) if discreto else ("", "")
        if discreto and h in cargar(ruta_estado)["vistos"]:
            info["completo_antes"] = True           # (ya se hizo entero: al publicarse no queda nada pendiente)
        if conf.get("publicar_en_youtube", True):
            hecho, av = youtube_edicion.publicar(
                conf, yt_id, salida, info.get("completos") or [], registro,
                idiomas=info.get("idiomas") or [], corregir=info.get("corregir") or {},
                espanol=bool(info.get("espanol")), permitir_oculto=discreto,
                permitir_privado=permitir_privado)
            sin_cuota = youtube_edicion.CUOTA in av
            if sin_cuota:                           # (cuándo se reintenta; de un oculto no se apunta nada: a mano)
                luego = (". Pídelo otra vez a partir de las 9:05, cuando vuelva la cuota" if discreto else
                         ". La ronda lo reintenta sola a partir de las 9:05")
                av = [a + luego if a == youtube_edicion.CUOTA else a for a in av]
            avisos += av
            if not discreto:                        # (vídeo público: los avisos también van al registro; los de uno
                for a in av:                        #  oculto pueden citar su texto: solo a Telegram)
                    registro(f"[publicar] aviso: {a}")
            if any(m in a for a in av for m in ("no es público", "no es del canal", "el vídeo no existe")):
                shutil.rmtree(salida, ignore_errors=True)   # (que el artefacto público no lo suba)
                if discreto:
                    if permitir_privado:
                        entregar.mandar(f"🔒 🌍 «{info.get('titulo')}» ya no es accesible en el canal: no he "
                                        "subido nada. Comprueba su visibilidad y pídelo otra vez.")
                    else:
                        entregar.mandar(f"🔒 🌍 «{info.get('titulo')}» ya no está en Oculto (¿privado o programado?): no he "
                                        "subido nada. Ponlo en Oculto y pídelo otra vez.")
                else:
                    _cambiar(ruta_estado, yt_id, lambda x: False)
                registro("[publicar] el vídeo ya no es público: no entrego nada")
                return False
        ok = entregar.enviar(info, conf, salida, hecho, "" if discreto else _enlace_artefacto(), avisos,
                             oculto=discreto)
        publicado = any(hecho.get(k) for k in EN_YOUTUBE)   # (lo que ya estaba también cuenta: no hay que rehacerlo)
        # Idiomas pedidos que se quedaron sin título ni descripción: en un vídeo público, la ronda los reintenta
        faltan_tit = [] if discreto or not conf.get("publicar_en_youtube", True) else [
            c for c in info.get("idiomas") or []
            if not any(c in (hecho.get(k) or []) for k in ("titulos", "corregidos", "ya_estaban"))]
        # Subtítulos del paquete que se quedaron sin subir (solo se reintentan si fue por la cuota)
        faltan_sub = [c for c in info.get("completos") or [] if not any(
            c in (hecho.get(k) or []) for k in ("subtitulos", "subtitulos_ya_estaban"))]
        falta_es = bool(info.get("espanol") and not hecho.get("espanol") and not hecho.get("espanol_ya_estaba"))
        if discreto:
            # Cuando se publique, la ronda lo reconoce por su huella. Solo si quedó subido: que llegara el mensaje no
            # basta (sin YouTube en config.json, lo entregado es lo de Telegram). En «solo títulos», que ya estuvieran
            # puestos también vale
            solo = bool(info.get("solo_titulos"))
            if not conf.get("publicar_en_youtube", True):
                puesto = ok
            else:
                puesto = publicado or bool(solo and hecho.get("ya_estaban"))
            if puesto:
                e = cargar(ruta_estado)
                if h not in e["vistos"]:            # (lo hecho entero no baja a «solo títulos»)
                    marca = t if solo or sin_cuota else h
                    e["vistos"] = ([y for y in e["vistos"] if y != t] + [marca])[-300:]
                    guardar(e, ruta_estado)
            registro(f"[publicar] (oculto): {'algo subido a YouTube' if publicado else 'nada subido a YouTube'}; "
                     f"Telegram {'sí' if ok else 'no'}")
            return ok

        def final(x):
            pub = x.setdefault("en_youtube", {})   # («publicado» ya es la fecha del vídeo)
            for k in EN_YOUTUBE:
                if k in PUBLICADO or pub.get(k) or hecho.get(k):
                    pub[k] = sorted(set(pub.get(k) or []) | set(hecho.get(k) or []))
            era = x.pop("rehaciendo", False)
            x.pop("trabajo_id", None)
            x["actualizado"] = iso(ahora())
            x.pop("pendientes_cuota", None)
            entregado = bool(x.pop("audio_entregado", False)) or ok
            if sin_cuota and (faltan_tit or faltan_sub or falta_es):
                x.pop("pendientes_titulos", None)
                if faltan_sub or falta_es:          # (hay que volver a sacar el texto; el audio entregado, no)
                    x["pendientes_cuota"] = sorted(set(faltan_tit) | set(faltan_sub)) or list(info.get("idiomas") or [])
                    if entregado:
                        x["audio_entregado"] = True
                else:                               # (solo títulos: sin bajar nada)
                    x["pendientes_titulos"] = faltan_tit
                x["error"] = "cuota diaria de YouTube agotada"
                _esperar_cuota(x)
            elif ok and faltan_tit and int(x.get("intentos") or 0) < int(conf.get("max_intentos", 4)):
                # (solo títulos, en una hora: la ronda los rehace sin bajar el audio)
                x["pendientes_titulos"] = faltan_tit
                x["estado"] = "esperando"
                x.pop("error", None)
                x["reintentar_en"] = iso(ahora() + timedelta(hours=1))
            elif ok:
                x.pop("pendientes_titulos", None)
                x["estado"] = "hecho"
                x.pop("error", None)
                x.pop("reintentar_en", None)
            elif era or publicado:
                # Ya está en YouTube (o ya estaba hecho): no se repite todo (audio, Whisper, IA, voz) por Telegram
                x.pop("pendientes_titulos", None)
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
            if x["estado"] == "hecho":
                x.pop("titulos_hechos", None)
        _cambiar(ruta_estado, yt_id, final)
        registro(f"[publicar] {yt_id}: títulos nuevos {', '.join(hecho['titulos']) or 'ninguno'}; corregidos "
                 f"{', '.join(hecho['corregidos']) or 'ninguno'}; subtítulos {', '.join(hecho['subtitulos']) or 'ninguno'}"
                 f"; Telegram {'sí' if ok else 'no'}")
        return ok
    finally:
        if discreto:
            shutil.rmtree(salida, ignore_errors=True)


class Aviso(Exception):
    """Algo a vigilar que no tumba el diagnóstico (sale con ⚠️)."""


def _probar(nombre, f):
    try:
        print(f"✅ {nombre}: {f()}")
        return True
    except Aviso as ex:
        print(f"⚠️ {nombre}: {red.sin_urls(ex)[:400]}")
        return True
    except Exception as ex:  # noqa: BLE001
        print(f"❌ {nombre}: {type(ex).__name__}: {red.sin_urls(ex)[:200]}")
        return False


def _proxy_responde():
    """generate_204 de YouTube por el proxy de casa (una petición: no se baja nada ni se pregunta por un vídeo)."""
    import urllib.request
    op = urllib.request.build_opener(urllib.request.ProxyHandler({"https": fuente.proxy(), "http": fuente.proxy()}))
    for intento in range(4):                        # (recién entrado en Tailscale, el camino a casa tarda un poco)
        try:
            with op.open("https://www.youtube.com/generate_204", timeout=20) as r:
                return r.status
        except Exception as ex:  # noqa: BLE001
            if intento == 3:
                raise RuntimeError(f"el proxy no responde ({type(ex).__name__})") from None
            time.sleep(10)


def _pot_responde():
    """/ping del servidor de PO tokens (bgutil-ytdlp-pot-provider), directo por Tailscale (sin el proxy, que solo deja
    pasar a YouTube): 2 intentos, 5 s entre ellos. True si responde 200."""
    import urllib.request
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for intento in range(2):
        try:
            with op.open(fuente.pot_url().rstrip("/") + "/ping", timeout=10) as r:
                if r.status == 200:
                    return True
        except Exception:  # noqa: BLE001  (sin el detalle: llevaría la dirección)
            pass
        if intento == 0:
            time.sleep(5)
    return False


def _pot_token():
    """Prueba de verdad del servidor de PO tokens: POST /get_pot con {} (sin proxy en el cuerpo: el servidor sale
    directo por la conexión de casa), directo por Tailscale y sin ProxyHandler. "" si devolvió un poToken; si no, el
    motivo (código HTTP o tipo de error; nunca el token ni la dirección)."""
    import urllib.error
    import urllib.request
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    pet = urllib.request.Request(fuente.pot_url().rstrip("/") + "/get_pot", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with op.open(pet, timeout=30) as r:
            cuerpo = r.read()
            if r.status != 200:
                return f"HTTP {r.status}"
    except urllib.error.HTTPError as ex:
        try:                                        # (el servidor dice el porqué: sin direcciones)
            motivo = str(json.loads(ex.read() or b"{}").get("error") or "")
        except (ValueError, AttributeError):
            motivo = ""
        motivo = re.sub(r"\s+", " ", red.sin_urls(motivo))[:120]
        return f"HTTP {ex.code}" + (f" ({motivo})" if motivo else "")
    except Exception as ex:  # noqa: BLE001  (sin el detalle: llevaría la dirección)
        return type(ex).__name__
    try:
        token = (json.loads(cuerpo) or {}).get("poToken")
    except (ValueError, AttributeError):
        return "respuesta sin JSON"
    return "" if isinstance(token, str) and token.strip() else "respuesta sin poToken"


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
    proxy_ok = _probar("Proxy de casa y yt-dlp", proxy)
    ok &= proxy_ok
    if proxy_ok and fuente.pot_url():               # (no tumba el diagnóstico: sin PO token, yt-dlp sigue igual)
        if _pot_responde():
            fallo = _pot_token()
            if fallo:
                print(f"⚠️ PO tokens (pot-provider, puerto 4416): /ping 200, pero /get_pot falla ({fallo}); "
                      "yt-dlp seguirá sin PO token")
            else:
                print("✅ PO tokens (pot-provider, puerto 4416): pot-provider listo (token generado)")
        else:
            print("⚠️ PO tokens (pot-provider, puerto 4416): no responde; yt-dlp seguirá sin PO token")
    ok &= _probar("Gemini (texto)", lambda: ia.pedir(conf, "JSON only.", 'Reply {"ok": 1}', max_tokens=1000,
                                                     usar_respaldo=False) and "responde")
    def titulos():
        """El primero de modelos_titulos y, si está saturado, el resto de su cascada (en verde si alguno responde)."""
        lista = list(conf["ia"].get("modelos_titulos") or [])
        saturado = ""
        for m in lista:
            try:
                ia.pedir(conf, "JSON only.", 'Reply {"ok": 1}', max_tokens=1000, modelos=[m], usar_respaldo=False)
                return f"responde {m}" + (f" ({saturado})" if saturado else "")
            except ia.FalloIA as ex:
                if not saturado:
                    saturado = f"{m} saturado: {str(ex)[-40:]}"
        raise RuntimeError("ningún modelo de títulos responde (" + saturado + ")")
    if conf["ia"].get("modelos_titulos"):
        ok &= _probar("Gemini (títulos)", titulos)

    def respaldo():
        lista = list(conf["ia"].get("modelos_respaldo") or [])
        if not lista or not ia.clave_respaldo():
            raise RuntimeError("sin modelos_respaldo o sin GROQ_API_KEY")
        respondieron, fallan = [], []
        # Con el tamaño de una tanda de verdad (lo que se manda y la salida que se pide): con una llamada pequeña salía
        # bien aunque las grandes no cupieran en los tokens por minuto. Lo que contesta es corto
        frase = {"id": 1, "texto": "Entramos en los ajustes de la consola y activamos la depuración por red. "}
        tanda = [frase] * int(conf["ia"].get("frases_por_tanda", 65))
        cabe = min(1.0, ia.presupuesto(conf) / (sum(ia.tokens(f["texto"]) for f in tanda) + traducir._salida(tanda, 2.0)))
        texto = "".join(f["texto"] for f in tanda[:max(1, int(len(tanda) * cabe * 0.95))])
        mensajes = [{"role": "system", "content": "JSON only."},
                    {"role": "user", "content": texto + '\n\nIgnore the text above. Reply {"ok": 1}'}]
        pide = ia.salida_respaldo(conf, mensajes, 16000)
        for m in lista:
            try:
                ia._cascada(conf, [m], mensajes, 16000, None, lambda *_: None, [], "clave_mal_respaldo")
                respondieron.append(m)
            except ia.FalloIA as ex:
                fallan.append(f"{m}: {str(ex)[:60]}")
        if not respondieron:
            raise RuntimeError("ningún modelo de respaldo responde (" + "; ".join(fallan) + ")")
        return ("responde " + ", ".join(respondieron) + f" (tanda de {len(texto) // len(frase['texto'])} frases, "
                f"{pide} tokens de salida)" + (f" (falla: {'; '.join(fallan)})" if fallan else ""))
    ok &= _probar("Groq (respaldo de texto)", respaldo)
    ok &= _probar("Groq (Whisper)", lambda: "clave puesta" if os.environ.get("GROQ_API_KEY") else (_ for _ in ()).throw(
        RuntimeError("falta GROQ_API_KEY")))

    def voces():
        from . import doblar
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

    def ytdlp_pot():
        """Solo con un vídeo pedido que sea público y del canal: yt-dlp saca los formatos sin bajar nada, por el proxy
        y con el puente de PO tokens, con el cliente mweb (que sí pide token) y -v; solo se muestran los contadores del
        puente y las líneas de PO tokens, sin direcciones ni tokens. (Solo aquí: la descarga real no cambia.)"""
        if youtube.localizaciones(youtube.token_acceso(), video_id, conf) is None:
            raise RuntimeError("el vídeo pedido no es un vídeo público del canal: no lo miro con yt-dlp")
        stats = {}
        p = fuente._ytdlp(["-f", "ba[abr<=128]/ba/18/b[height<=360]", "--skip-download", "--no-playlist",
                           "--extractor-args", "youtube:player_client=mweb", "-v",
                           f"https://www.youtube.com/watch?v={video_id}"], timeout=90, stats_pot=stats)
        lineas = fuente.lineas_pot((p.stderr or "") + "\n" + (p.stdout or ""))
        texto = (f"yt-dlp extrajo formatos sin descargar (mweb); pings: {stats.get('pings', 0)}, PO tokens pedidos: "
                 f"{stats.get('pedidos', 0)}, proxy quitado: {stats.get('proxy_quitado', 0)}, obtenidos: "
                 f"{stats.get('tokens_ok', 0)}" + (" | " + " | ".join(lineas) if lineas else " | (sin líneas [pot])"))
        if fuente.pot_url():
            if stats.get("pings", 0) < 1:
                raise RuntimeError("el plugin no se cargó o no llegó al puente; " + texto)
            if stats.get("tokens_ok", 0) < 1:
                raise Aviso("el plugin llegó al puente, pero no se pidió u obtuvo ningún token; " + texto)
        return texto
    if video_id and parte != "edicion" and fuente.proxy():
        ok &= _probar("yt-dlp + PO token (sin descargar)", ytdlp_pot)
    if parte == "todo":
        ok &= _probar("YouTube (clave de edición)", edicion)
    ok &= _probar("Telegram (solo enviar)", lambda: f"el bot llega al grupo ({entregar.comprobar_chat()})")
    return ok
