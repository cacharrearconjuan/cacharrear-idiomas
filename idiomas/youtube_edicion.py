"""Subida automática a YouTube de lo que tiene API: títulos y descripciones por idioma (`videos.update`, parte
`localizations`) y subtítulos (`captions.insert`). Usa una clave aparte, YT_REFRESH_TOKEN_IDIOMAS
(`youtube.force-ssl`), que en GitHub solo ve el paso «Publicar en YouTube».

Blindajes (auditoría de Gemini):
- Lista blanca: solo estas cuatro peticiones, y siempre sobre el vídeo validado (`_permitida`). Nunca borrar,
  nunca `captions.update`, nunca otra parte del vídeo (ni `snippet` ni `status`).
- Antes de escribir: el vídeo es del canal y público.
- El cuerpo del PUT lleva solo `id` y `localizations`, y todas las traducciones que ya había van idénticas
  (las del doblaje automático de YouTube o las que puso Juan no se tocan nunca). Solo se añaden idiomas
  configurados como `completo`, nunca el idioma original.
- Subtítulos: si la red falla a medias, se vuelve a mirar la lista antes de reintentar (sin duplicar pistas ni
  gastar otras 400 unidades). Nunca se sube una pista de un idioma que ya tiene subtítulos no automáticos.

El audio doblado y las miniaturas por idioma no tienen API: van a Telegram para subirlos a mano en Studio.
"""
import json
import os
import re
import urllib.parse

from . import red, traducir
from .youtube import TOKEN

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
    if "youtube.force-ssl" not in str(j.get("scope", "youtube.force-ssl")):
        raise FalloEdicion("la clave de edición no tiene el permiso youtube.force-ssl")
    return j["access_token"]


def _permitida(metodo, url, yt_id):
    """¿Está en la lista blanca? Solo sobre `yt_id` (11 caracteres de id de YouTube)."""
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
        return uno == {"part": "snippet", "uploadType": "multipart"}
    return False


def _pedir(acceso, metodo, url, yt_id, datos=None, cabeceras=None, timeout=60):
    if not _permitida(metodo, url, yt_id):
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
    return c.split("-")[0]


def leer(acceso, yt_id, conf):
    """(snippet, localizations) del vídeo, solo si es del canal y público; si no, FalloEdicion."""
    r = _pedir(acceso, "GET", f"{API}/videos?part=snippet,status,localizations&id={yt_id}", yt_id, timeout=30)
    if not r.ok:
        raise FalloEdicion(f"no se pudo leer el vídeo ({r.error or r.status})")
    items = r.json().get("items") or []
    if not items:
        raise FalloEdicion("el vídeo no existe")
    v = items[0]
    sn, st = v.get("snippet") or {}, v.get("status") or {}
    if sn.get("channelId") != conf["canal_id"]:
        raise FalloEdicion("el vídeo no es del canal")
    if st.get("privacyStatus") != "public":
        raise FalloEdicion("el vídeo no es público")
    return sn, dict(v.get("localizations") or {})


def publicar_titulos(acceso, yt_id, conf, metadatos, registro=print):
    """Añade los títulos y descripciones de `metadatos` ({idioma: {titulo, descripcion}}) que falten.
    Devuelve ([idiomas añadidos], [avisos])."""
    sn, antes = leer(acceso, yt_id, conf)
    original = normal(sn.get("defaultLanguage"))
    if not sn.get("defaultLanguage"):
        return [], ["el vídeo no tiene idioma del título puesto: en Studio → Detalles → Idioma del título y la "
                    "descripción → Español (España), y pídelo otra vez a mano (títulos sin subir)"]
    # Una traducción que ya existe solo se cambia si es de un idioma `completo` y está mal (p. ej., el «chino» en
    # español): las demás, de YouTube o de Juan, no se tocan nunca
    malas = {}
    for k, d in antes.items():
        c = next((c for c, x in conf["idiomas"].items() if x.get("modo") == "completo"
                  and normal(x.get("yt") or c) == normal(k)), None)
        if c and (metadatos.get(c) or {}).get("titulo") and traducir.motivo_mala(
                c, (d or {}).get("title"), (d or {}).get("description"), sn.get("title"), sn.get("description")):
            malas[k] = c
    hay = {normal(k) for k in antes if k not in malas}
    ya_estaban = [c for c, x in conf["idiomas"].items() if c in metadatos and x.get("modo") == "completo"
                  and normal(x.get("yt") or c) in hay]
    nuevos, avisos = {}, []
    for c, m in metadatos.items():
        x = conf["idiomas"].get(c) or {}
        if x.get("modo") != "completo":
            continue
        yt = next((k for k, cc in malas.items() if cc == c), None) or x.get("yt") or c   # (la misma clave)
        if normal(yt) in hay or normal(yt) == original:
            continue
        t, d = " ".join(str(m.get("titulo") or "").split()), str(m.get("descripcion") or "").strip()
        if not t:                                   # (sin traducción: ya lo avisó procesar)
            continue
        if len(t) > 100 or len(d.encode("utf-8")) > 5000:
            avisos.append(f"{x.get('nombre', c)}: título o descripción no válidos para YouTube (sin subir)")
            continue
        nuevos[yt] = {"title": t, "description": d}
    if not nuevos:
        return ya_estaban, avisos
    cuerpo = {"id": yt_id, "localizations": dict(antes, **nuevos)}
    # Inmutabilidad: todo lo que ya había va tal cual; solo se suman claves nuevas
    if set(cuerpo) != {"id", "localizations"} or cuerpo["id"] != yt_id:
        raise FalloEdicion("cuerpo de la petición no permitido")
    for k, v in antes.items():
        if k not in malas and cuerpo["localizations"].get(k) != v:
            raise FalloEdicion("se iba a cambiar una traducción que ya existía: no subo nada")
    if malas:
        registro(f"[youtube] rehago traducciones que estaban mal: {', '.join(sorted(malas.values()))}")
    r = _pedir(acceso, "PUT", f"{API}/videos?part=localizations", yt_id, datos=cuerpo,
               cabeceras={"Content-Type": "application/json; charset=utf-8"}, timeout=60)
    if not r.ok:
        motivo = ""
        try:
            motivo = ((r.json().get("error") or {}).get("errors") or [{}])[0].get("reason") or ""
        except (ValueError, AttributeError, IndexError):
            pass
        raise FalloEdicion(f"YouTube no aceptó los títulos ({motivo or r.error or r.status})")
    # Lo que dice YouTube que ha quedado: la respuesta del PUT (volver a leer justo después a veces da lo de antes)
    try:
        despues = dict((r.json() or {}).get("localizations") or {})
    except ValueError:
        despues = {}
    if not despues:
        despues = dict(antes, **nuevos)
    faltan = [k for k in antes if k not in malas and despues.get(k) != antes[k]]
    if faltan:                                      # (no debería pasar nunca: avisar fuerte)
        avisos.append(f"OJO: tras subir, cambiaron traducciones que ya había ({', '.join(faltan)}). Revísalo en Studio")
    ya = {normal(k) for k in despues}
    puestos = [c for c, x in conf["idiomas"].items() if (x.get("yt") or c) in nuevos and normal(x.get("yt") or c) in ya]
    registro(f"[youtube] títulos y descripciones subidos: {', '.join(puestos) or 'ninguno'}")
    return ya_estaban + puestos, avisos


def _pistas(acceso, yt_id):
    r = _pedir(acceso, "GET", f"{API}/captions?part=snippet&videoId={yt_id}", yt_id, timeout=30)
    if not r.ok:
        raise FalloEdicion(f"no se pudieron leer los subtítulos ({r.error or r.status})")
    return [((i.get("snippet") or {}).get("language", ""), (i.get("snippet") or {}).get("trackKind", ""))
            for i in r.json().get("items") or []]


def _tiene(pistas, yt):
    return any(normal(lang) == normal(yt) and str(kind).lower() != "asr" for lang, kind in pistas)


def publicar_subtitulo(acceso, yt_id, yt, ruta_srt, pistas=None, registro=print):
    """Sube un .srt como pista de `yt` (si no la hay ya). True si la pista está (subida ahora o de antes)."""
    pistas = _pistas(acceso, yt_id) if pistas is None else pistas
    if _tiene(pistas, yt):
        return True
    with open(ruta_srt, "rb") as f:
        srt = f.read()
    limite = "----idiomas" + os.urandom(12).hex()
    meta = json.dumps({"snippet": {"videoId": yt_id, "language": yt, "name": "", "isDraft": False}}).encode()
    cuerpo = (f"--{limite}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode() + meta
              + f"\r\n--{limite}\r\nContent-Type: application/octet-stream\r\n\r\n".encode() + srt
              + f"\r\n--{limite}--\r\n".encode())
    url = f"{SUBIR}/captions?part=snippet&uploadType=multipart"
    for intento in range(2):
        r = _pedir(acceso, "POST", url, yt_id, datos=cuerpo,
                   cabeceras={"Content-Type": f"multipart/related; boundary={limite}"}, timeout=180)
        if r.ok or r.status == 409:                 # (409 captionExists: ya estaba)
            return True
        if r.status == 0 and intento == 0:          # ¿entró aunque la red cortara? Mirar antes de repetir
            if _tiene(_pistas(acceso, yt_id), yt):
                return True
            continue
        motivo = ""
        try:
            motivo = ((r.json().get("error") or {}).get("errors") or [{}])[0].get("reason") or ""
        except (ValueError, AttributeError, IndexError):
            pass
        raise FalloEdicion(f"YouTube no aceptó los subtítulos {yt} ({motivo or r.error or r.status})")
    return False


def publicar(conf, yt_id, salida, idiomas, registro=print):
    """Títulos, descripciones y subtítulos de `idiomas` (los `completo`) que haya en `salida`.
    Devuelve ({"titulos": [...], "subtitulos": [...]}, [avisos]). Nunca lanza: lo que falla va a los avisos."""
    hecho, avisos = {"titulos": [], "subtitulos": []}, []
    nombres = {c: x.get("nombre", c) for c, x in conf["idiomas"].items()}
    try:
        acceso = token_acceso()
        ruta = os.path.join(salida, "titulos_y_descripciones.json")
        meta = {}
        if os.path.exists(ruta):
            with open(ruta, encoding="utf-8") as f:
                meta = {c: m for c, m in json.load(f).items() if c in idiomas}
        for c in idiomas:                           # (sin texto nuevo porque ya lo tenía: también se comprueba)
            meta.setdefault(c, {})
        try:
            hecho["titulos"], av = publicar_titulos(acceso, yt_id, conf, meta, registro)
            avisos += av
        except FalloEdicion as ex:
            avisos.append(f"Títulos y descripciones sin subir: {red.sin_urls(ex)[:120]}")
        leer(acceso, yt_id, conf)                   # (sigue siendo público y del canal antes de cada escritura)
        pistas = _pistas(acceso, yt_id)
        for c in idiomas:
            x = conf["idiomas"].get(c) or {}
            srt = os.path.join(salida, f"subtitulos_{c}.srt")
            if x.get("modo") != "completo" or not os.path.exists(srt):
                continue
            try:
                if publicar_subtitulo(acceso, yt_id, x.get("yt") or c, srt, pistas, registro):
                    hecho["subtitulos"].append(c)
            except FalloEdicion as ex:
                avisos.append(f"{nombres[c]}: subtítulos sin subir ({red.sin_urls(ex)[:100]})")
        registro(f"[youtube] subtítulos: {', '.join(hecho['subtitulos']) or 'ninguno'}")
    except FalloEdicion as ex:
        avisos.append(f"No he podido subir nada a YouTube: {red.sin_urls(ex)[:140]}")
    return hecho, avisos
