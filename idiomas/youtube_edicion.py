"""Subida automática a YouTube de lo que tiene API: títulos y descripciones por idioma (`videos.update`, parte
`localizations`) y subtítulos (`captions.insert`). Usa una clave aparte, YT_REFRESH_TOKEN_IDIOMAS
(`youtube.force-ssl`), que en GitHub solo ve el paso «Publicar en YouTube».

Blindajes (auditoría de Gemini):
- Lista blanca: solo estas cuatro peticiones, y siempre sobre el vídeo validado (`_permitida`). Nunca borrar,
  nunca `captions.update`, nunca otra parte del vídeo (ni `snippet` ni `status`).
- Antes de escribir: el vídeo es del canal y público (u oculto, solo en un pedido a mano: `permitir_oculto`).
  Nunca privado.
- El cuerpo del PUT lleva solo `id` y `localizations`, y todas las traducciones que ya había van idénticas, salvo
  las que se corrigen (revisadas con errores de verdad y sin tocar en Studio desde la revisión: huella). Solo idiomas
  de config.json, nunca el idioma original.
- Subtítulos: si la red falla a medias, se vuelve a mirar la lista antes de reintentar (sin duplicar pistas ni
  gastar otras 400 unidades). Nunca se sube una pista de un idioma que ya tiene subtítulos no automáticos. Con la
  cuota del día agotada, se para (no se gastan las demás llamadas sabiendo que fallan).

El audio doblado no tiene API: va a Telegram para subirlo a mano en Studio.
"""
import json
import os
import re
import urllib.parse

from . import red
from .youtube import TOKEN, motivo_http, sin_cuota

API = "https://www.googleapis.com/youtube/v3"
SUBIR = "https://www.googleapis.com/upload/youtube/v3"


class FalloEdicion(Exception):
    pass


def credenciales():
    c = {k: os.environ.get(k, "").strip() for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN_IDIOMAS")}
    return c if all(c.values()) else None


def token_acceso():
    cred = credenciales()
    if not cred:
        raise FalloEdicion("falta el secreto YT_REFRESH_TOKEN_IDIOMAS (o YT_CLIENT_ID / YT_CLIENT_SECRET)")
    r = red.pedir(TOKEN, form={"client_id": cred["YT_CLIENT_ID"], "client_secret": cred["YT_CLIENT_SECRET"],
                               "refresh_token": cred["YT_REFRESH_TOKEN_IDIOMAS"], "grant_type": "refresh_token"},
                  metodo="POST", timeout=30)
    try:
        j = r.json()
    except ValueError:
        j = {}
    if not r.ok or not j.get("access_token"):
        raise FalloEdicion(f"no se pudo renovar el acceso de edición ({j.get('error') or r.error or r.status})")
    if "youtube.force-ssl" not in str(j.get("scope") or ""):   # (sin «scope» en la respuesta, tampoco vale)
        raise FalloEdicion("El token de edición no incluye permiso youtube.force-ssl (scope vacío o insuficiente)")
    return j["access_token"]


CON_SUBTITULOS = ("public", "unlisted")             # las únicas privacidades a las que se suben subtítulos


def _permitida(metodo, url, yt_id, privacidad=None):
    """¿Está en la lista blanca? Solo sobre `yt_id` (11 caracteres de id de YouTube). Subir subtítulos, además, solo
    si se dice la `privacidad` del vídeo y es pública u oculta: en uno privado (o sin saberlo), nunca."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", yt_id or ""):
        return False
    u = urllib.parse.urlsplit(url)
    q = urllib.parse.parse_qs(u.query, keep_blank_values=True)
    base = f"{u.scheme}://{u.netloc}{u.path}"
    uno = {k: v[0] for k, v in q.items() if len(v) == 1}
    if len(uno) != len(q):
        return False
    if metodo == "GET" and base == f"{API}/videos":
        return uno == {"part": "snippet,status,localizations", "id": yt_id}
    if metodo == "PUT" and base == f"{API}/videos":
        return uno == {"part": "localizations"}
    if metodo == "GET" and base == f"{API}/captions":
        return uno == {"part": "snippet", "videoId": yt_id}
    if metodo == "POST" and base == f"{SUBIR}/captions":
        return privacidad in CON_SUBTITULOS and uno == {"part": "snippet", "uploadType": "multipart"}
    return False


def _pedir(acceso, metodo, url, yt_id, datos=None, cabeceras=None, timeout=60, privacidad=None):
    if not _permitida(metodo, url, yt_id, privacidad):
        raise FalloEdicion(f"petición no permitida: {metodo} {urllib.parse.urlsplit(url).path}")
    cab = {"Authorization": "Bearer " + acceso}
    cab.update(cabeceras or {})
    return red.pedir(url, cabeceras=cab, datos=datos, metodo=metodo, timeout=timeout)


def normal(codigo):
    """Código de idioma comparable: «en-US» → «en», «pt-BR» → «pt», chino simplificado («zh-CN», «zh-Hans»,
    «zh-SG») → «zh-hans» y tradicional → «zh-hant» (YouTube a veces usa una clave y a veces otra)."""
    c = str(codigo or "").strip().lower().replace("_", "-")
    if c.startswith("zh"):
        return "zh-hant" if any(t in c for t in ("hant", "tw", "hk", "mo")) else "zh-hans"
    # Portugués de Portugal e inglés británico (u otro) son otros idiomas: no se revisan ni se pisan como si
    # fueran el de Brasil o el de EE. UU.
    if c.startswith("pt-") and c != "pt-br":
        return c
    if c.startswith("en-") and c != "en-us":
        return c
    return c.split("-")[0]


def leer(acceso, yt_id, conf, permitir_oculto=False, permitir_privado=False):
    """(snippet, localizations) del vídeo, solo si es del canal y público (u oculto con `permitir_oculto`, o privado
    con `permitir_privado`); si no, FalloEdicion."""
    return _leer(acceso, yt_id, conf, permitir_oculto, permitir_privado)[:2]


def _leer(acceso, yt_id, conf, permitir_oculto=False, permitir_privado=False):
    """Como `leer`, y además la privacidad del vídeo: (snippet, localizations, privacidad)."""
    r = _pedir(acceso, "GET", f"{API}/videos?part=snippet,status,localizations&id={yt_id}", yt_id, timeout=30)
    if not r.ok:
        raise FalloEdicion(f"no se pudo leer el vídeo ({motivo_http(r)})")
    items = r.json().get("items") or []
    if not items:
        raise FalloEdicion("el vídeo no existe")
    v = items[0]
    sn, st = v.get("snippet") or {}, v.get("status") or {}
    if sn.get("channelId") != conf["canal_id"]:
        raise FalloEdicion("el vídeo no es del canal")
    validos = ("public", "unlisted", "private") if permitir_privado else (
        ("public", "unlisted") if permitir_oculto else ("public",))
    if st.get("privacyStatus") not in validos:
        if permitir_privado:
            raise FalloEdicion("el vídeo no es público, oculto ni privado")
        raise FalloEdicion("el vídeo no es público ni oculto" if permitir_oculto else "el vídeo no es público")
    return sn, dict(v.get("localizations") or {}), st.get("privacyStatus")


def huella(d):
    """Huella de una traducción (título + descripción) para saber si ha cambiado desde que se revisó."""
    import hashlib
    t = f"{(d or {}).get('title') or ''}\n{(d or {}).get('description') or ''}"
    return hashlib.sha256(t.encode("utf-8")).hexdigest()[:16]


def _igual(a, b):
    """¿La misma traducción? (YouTube puede devolver \r\n o espacios al final)."""
    def n(d):
        d = d or {}
        return tuple(str(d.get(k) or "").replace("\r\n", "\n").strip() for k in ("title", "description"))
    return n(a) == n(b)


def publicar_titulos(acceso, yt_id, conf, metadatos, registro=print, corregir=None, permitir_oculto=False,
                     permitir_privado=False):
    """Títulos y descripciones de `metadatos` ({idioma: {titulo, descripcion}}): añade los que faltan y sustituye
    solo los de `corregir` ({idioma: huella de lo que había}) si siguen exactamente como se revisaron. Nunca toca el
    idioma original ni ningún idioma que no esté en config.json. Devuelve ([añadidos ahora], [corregidos], [avisos],
    [los que ya estaban y no se tocan])."""
    corregir = corregir or {}
    sn, antes = leer(acceso, yt_id, conf, permitir_oculto, permitir_privado=permitir_privado)
    original = normal(sn.get("defaultLanguage"))
    if not sn.get("defaultLanguage"):
        return [], [], ["el vídeo no tiene idioma del título puesto: en Studio → Detalles → Idioma del título y la "
                        "descripción → Español (España), y pídelo otra vez a mano (títulos sin subir)"], []
    por_normal = {normal(k): k for k in antes}
    nuevos, sustituir, ya_estaban, avisos = {}, {}, [], []
    for c, m in metadatos.items():
        x = conf["idiomas"].get(c)
        if not x:
            continue
        yt = x.get("yt") or c
        if normal(yt) == original:                  # (nunca el español)
            continue
        t, d = " ".join(str((m or {}).get("titulo") or "").split()), str((m or {}).get("descripcion") or "").strip()
        clave = por_normal.get(normal(yt))
        if clave is not None:
            if c not in corregir:
                ya_estaban.append(c)
                continue
            if huella(antes[clave]) != corregir[c]:   # (alguien la cambió desde la revisión: no se pisa)
                avisos.append(f"{x.get('nombre', c)}: la traducción cambió en YouTube desde la revisión; no la toco")
                continue
        if not t:                                   # (sin traducción: ya lo avisó procesar)
            continue
        if len((t or "").encode("utf-16-le")) // 2 > 100 or len(d.encode("utf-8")) > 5000:   # (como cuenta YouTube)
            avisos.append(f"{x.get('nombre', c)}: título o descripción no válidos para YouTube (sin subir)")
            continue
        if clave is not None:
            sustituir[clave] = (c, {"title": t, "description": d})
        else:
            nuevos[yt] = (c, {"title": t, "description": d})
    if not nuevos and not sustituir:
        return [], [], avisos, ya_estaban
    locs = dict(antes)
    for k, (_, v) in list(nuevos.items()) + list(sustituir.items()):
        locs[k] = v
    cuerpo = {"id": yt_id, "localizations": locs}
    # Inmutabilidad: lo que no se añade ni se corrige va tal cual (el español, los idiomas de fuera de config…)
    if set(cuerpo) != {"id", "localizations"} or cuerpo["id"] != yt_id:
        raise FalloEdicion("cuerpo de la petición no permitido")
    for k, v in antes.items():
        if k not in sustituir and cuerpo["localizations"].get(k) != v:
            raise FalloEdicion("se iba a cambiar una traducción que ya existía: no subo nada")
    r = _pedir(acceso, "PUT", f"{API}/videos?part=localizations", yt_id, datos=cuerpo,
               cabeceras={"Content-Type": "application/json; charset=utf-8"}, timeout=60)
    if not r.ok:
        raise FalloEdicion(f"YouTube no aceptó los títulos ({motivo_http(r)})")
    # Lo que dice YouTube que ha quedado: la respuesta del PUT (volver a leer justo después a veces da lo de antes).
    # Si la respuesta no lo trae, se vuelve a leer pasados 2 s (nunca se da por bueno a ciegas)
    try:
        despues = dict((r.json() or {}).get("localizations") or {})
    except ValueError:
        despues = {}
    if not despues:
        import time
        time.sleep(2)
        _, despues = leer(acceso, yt_id, conf, permitir_oculto, permitir_privado=permitir_privado)
    despues_n = {normal(k): v for k, v in despues.items()}

    def queda(k):                               # (por su clave o por la normalizada: «zh-CN» ↔ «zh-Hans»)
        return despues[k] if k in despues else despues_n.get(normal(k))
    cambiadas = [k for k in antes if k not in sustituir and not _igual(queda(k), antes[k])]
    if cambiadas:                               # (no debería pasar nunca: avisar fuerte)
        avisos.append(f"OJO: tras subir, cambiaron traducciones que no debían ({', '.join(cambiadas)}). Revísalo")
    puestos = [c for k, (c, v) in nuevos.items() if _igual(queda(k), v)]
    corregidos = [c for k, (c, v) in sustituir.items() if _igual(queda(k), v)]
    registro(f"[youtube] títulos y descripciones nuevos: {', '.join(puestos) or 'ninguno'}; corregidos: "
             f"{', '.join(corregidos) or 'ninguno'}")
    return puestos, corregidos, avisos, ya_estaban


def _pistas(acceso, yt_id):
    r = _pedir(acceso, "GET", f"{API}/captions?part=snippet&videoId={yt_id}", yt_id, timeout=30)
    if not r.ok:
        raise FalloEdicion(f"no se pudieron leer los subtítulos ({motivo_http(r)})")
    return [((i.get("snippet") or {}).get("language", ""), (i.get("snippet") or {}).get("trackKind", ""))
            for i in r.json().get("items") or []]


def _tiene(pistas, yt):
    return any(normal(lang) == normal(yt) and str(kind).lower() != "asr" for lang, kind in pistas)


def publicar_subtitulo(acceso, yt_id, yt, ruta_srt, pistas=None, registro=print, privacidad=None):
    """Sube un .srt como pista de `yt` (si no la hay ya). "subido" si la sube ahora, "ya_estaba" si ya había una
    pista manual de ese idioma (no se toca), "error" si no se pudo; FalloEdicion si YouTube la rechaza o si la
    `privacidad` del vídeo no es pública ni oculta (sin decirla, tampoco se sube)."""
    if not str(yt or "").strip():
        raise FalloEdicion("pista sin idioma")
    pistas = _pistas(acceso, yt_id) if pistas is None else pistas
    if _tiene(pistas, yt):
        return "ya_estaba"
    with open(ruta_srt, "rb") as f:
        srt = f.read()
    limite = "----idiomas" + os.urandom(12).hex()
    snippet = {"videoId": yt_id, "language": yt, "name": "", "isDraft": False}
    if snippet["videoId"] != yt_id or not re.fullmatch(r"[A-Za-z0-9_-]{11}", yt_id or ""):
        raise FalloEdicion("la pista no es de este vídeo")
    meta = json.dumps({"snippet": snippet}).encode()
    cuerpo = (f"--{limite}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode() + meta
              + f"\r\n--{limite}\r\nContent-Type: application/octet-stream\r\n\r\n".encode() + srt
              + f"\r\n--{limite}--\r\n".encode())
    url = f"{SUBIR}/captions?part=snippet&uploadType=multipart"
    for intento in range(2):
        r = _pedir(acceso, "POST", url, yt_id, datos=cuerpo,
                   cabeceras={"Content-Type": f"multipart/related; boundary={limite}"}, timeout=180,
                   privacidad=privacidad)
        if r.ok:
            return "subido"
        if r.status == 409:                         # (409 captionExists: ya estaba)
            return "ya_estaba"
        if r.status == 0 and intento == 0:          # ¿entró aunque la red cortara? Mirar antes de repetir
            if _tiene(_pistas(acceso, yt_id), yt):
                return "subido"
            continue
        raise FalloEdicion(f"YouTube no aceptó los subtítulos {yt} ({motivo_http(r)})")
    return "error"


def vacio():
    """Lo que devuelve publicar() cuando no se ha hecho nada."""
    return {"espanol": [], "titulos": [], "corregidos": [], "subtitulos": [], "ya_estaban": [],
            "espanol_ya_estaba": [], "subtitulos_ya_estaban": []}


# (principal.publicar le añade cuándo se reintenta)
CUOTA = "Cuota diaria de YouTube agotada: lo que falta se queda sin subir"


def publicar(conf, yt_id, salida, completos, registro=print, idiomas=None, corregir=None, espanol=False,
             permitir_oculto=False, permitir_privado=False):
    """1.º los subtítulos en español revisados (si el vídeo no tiene ya unos manuales en español); 2.º títulos y
    descripciones de `idiomas` (nuevos o corregidos); 3.º subtítulos de `completos`. Con `permitir_privado=True`
    se permiten vídeos privados pero NUNCA se suben subtítulos (`captions`), solo títulos y descripciones
    (`localizations`). Devuelve ({"espanol": [...], "titulos": [nuevos], "corregidos": [...], "subtitulos": [...],
    "ya_estaban": [...], "espanol_ya_estaba": [...], "subtitulos_ya_estaban": [...]}, [avisos]). Nunca lanza: lo que
    falla va a avisos. Con la cuota del día agotada, para ahí."""
    hecho = vacio()
    avisos = []
    idiomas = list(idiomas or completos)
    if permitir_privado:
        espanol = False
        completos = []
    nombres = {c: x.get("nombre", c) for c, x in conf["idiomas"].items()}
    try:
        acceso = token_acceso()
        sn, _, privacidad = _leer(acceso, yt_id, conf, permitir_oculto, permitir_privado=permitir_privado)
        pistas = [] if permitir_privado else _pistas(acceso, yt_id)
        srt_es = os.path.join(salida, "subtitulos_es.srt")
        if espanol and os.path.exists(srt_es):
            es = (conf.get("espanol") or {}).get("yt") or sn.get("defaultLanguage") or "es-ES"
            try:
                r = publicar_subtitulo(acceso, yt_id, es, srt_es, pistas, registro, privacidad)
                if r == "subido":
                    hecho["espanol"].append("es")
                elif r == "ya_estaba":              # (una pista manual en español: no se toca)
                    hecho["espanol_ya_estaba"].append("es")
            except FalloEdicion as ex:
                if sin_cuota(ex):
                    return hecho, avisos + [CUOTA]
                avisos.append(f"Español: subtítulos revisados sin subir ({red.sin_urls(ex)[:100]})")
        ruta = os.path.join(salida, "titulos_y_descripciones.json")
        try:
            meta = {}
            if os.path.exists(ruta):                # (roto: aviso, y los subtítulos se suben igual)
                try:
                    with open(ruta, encoding="utf-8") as f:
                        meta = {c: m for c, m in json.load(f).items() if c in idiomas}
                except (ValueError, OSError, AttributeError) as ex:
                    raise FalloEdicion(f"no se pudo leer titulos_y_descripciones.json ({type(ex).__name__})") from None
            for c in idiomas:                       # (sin texto nuevo porque ya lo tenía: también se cuenta)
                meta.setdefault(c, {})
            hecho["titulos"], hecho["corregidos"], av, hecho["ya_estaban"] = publicar_titulos(
                acceso, yt_id, conf, meta, registro, corregir, permitir_oculto, permitir_privado=permitir_privado)
            avisos += av
        except FalloEdicion as ex:
            if sin_cuota(ex):
                return hecho, avisos + [CUOTA]
            avisos.append(f"Títulos y descripciones sin subir: {red.sin_urls(ex)[:120]}")
        _, _, privacidad = _leer(acceso, yt_id, conf, permitir_oculto, permitir_privado=permitir_privado)
        for c in completos:
            srt = os.path.join(salida, f"subtitulos_{c}.srt")
            if not os.path.exists(srt):
                continue
            try:
                r = publicar_subtitulo(acceso, yt_id, conf["idiomas"][c].get("yt") or c, srt, pistas, registro,
                                       privacidad)
                if r == "subido":
                    hecho["subtitulos"].append(c)
                elif r == "ya_estaba":
                    hecho["subtitulos_ya_estaban"].append(c)
            except FalloEdicion as ex:
                if sin_cuota(ex):
                    avisos.append(CUOTA)
                    break
                avisos.append(f"{nombres[c]}: subtítulos sin subir ({red.sin_urls(ex)[:100]})")
        registro(f"[youtube] español: {'sí' if hecho['espanol'] else 'no'}; subtítulos: "
                 f"{', '.join(hecho['subtitulos']) or 'ninguno'}")
    except FalloEdicion as ex:
        # (la cuota ya agotada al empezar falla en la primera lectura, no al subir)
        avisos.append(CUOTA if sin_cuota(ex) else f"No he podido subir nada a YouTube: {red.sin_urls(ex)[:140]}")
    return hecho, avisos
