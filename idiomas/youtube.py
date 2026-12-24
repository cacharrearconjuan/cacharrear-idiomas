"""YouTube, solo lectura (youtube.readonly), con la clave del canal principal (YT_REFRESH_TOKEN_PRINCIPAL).

Lo que se sube (títulos, descripciones y subtítulos) va aparte, en youtube_edicion.py, con otra clave.
"""
import os
import re

from . import red

TOKEN = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
DIRECTO_MIN_S = 45 * 60          # un «estreno» corto es un vídeo; un directo de verdad dura más


class FalloYouTube(Exception):
    pass


def credenciales():
    c = {k: os.environ.get(k, "").strip() for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET")}
    c["YT_REFRESH_TOKEN"] = os.environ.get("YT_REFRESH_TOKEN_PRINCIPAL", "").strip()
    return c if all(c.values()) else None


def token_acceso():
    cred = credenciales()
    if not cred:
        raise FalloYouTube("faltan los secretos YT_CLIENT_ID, YT_CLIENT_SECRET o YT_REFRESH_TOKEN_PRINCIPAL")
    r = red.pedir(TOKEN, form={"client_id": cred["YT_CLIENT_ID"], "client_secret": cred["YT_CLIENT_SECRET"],
                               "refresh_token": cred["YT_REFRESH_TOKEN"], "grant_type": "refresh_token"},
                  metodo="POST", timeout=30)
    try:
        j = r.json()
    except ValueError:
        j = {}
    if not r.ok or not j.get("access_token"):
        raise FalloYouTube(f"no se pudo renovar el acceso ({j.get('error') or r.error or r.status})")
    return j["access_token"]


def _segundos(dur):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", dur or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def _video(v):
    sn, st, cd = v.get("snippet") or {}, v.get("status") or {}, v.get("contentDetails") or {}
    seg = _segundos(cd.get("duration"))
    return {"id": v["id"], "titulo": sn.get("title", ""), "descripcion": sn.get("description", ""),
            "canal": sn.get("channelId", ""), "privacidad": st.get("privacyStatus", ""),
            "emision": sn.get("liveBroadcastContent", "none"), "segundos": seg,
            "directo": bool(v.get("liveStreamingDetails")) and seg >= DIRECTO_MIN_S,
            "publicado": sn.get("publishedAt", ""), "publish_at": st.get("publishAt", "")}


def motivo_http(r):
    """Por qué falló una petición a la API: el «reason» de YouTube («quotaExceeded»…) o, si no lo da, el código."""
    try:
        motivo = ((r.json().get("error") or {}).get("errors") or [{}])[0].get("reason") or ""
    except (ValueError, AttributeError, IndexError, TypeError):
        motivo = ""
    return motivo or r.error or r.status


def sin_cuota(error):
    """¿Falló porque se agotó la cuota diaria de la API de YouTube?"""
    return "quotaExceeded" in str(error) or "dailyLimitExceeded" in str(error)


def videos(acceso, ids):
    """Datos de esos vídeos (1 unidad de cuota por cada 50)."""
    out = []
    for k in range(0, len(ids), 50):
        r = red.pedir(f"{API}/videos?part=snippet,status,contentDetails,liveStreamingDetails&id={','.join(ids[k:k + 50])}",
                      cabeceras={"Authorization": "Bearer " + acceso}, timeout=30)
        if not r.ok:
            raise FalloYouTube(f"no se pudieron leer los vídeos ({motivo_http(r)})")
        out += [_video(v) for v in r.json().get("items") or []]
    return out


def localizaciones(acceso, yt_id, conf, permitir_oculto=False, permitir_privado=False):
    """Solo lectura (1 unidad): idioma por defecto y qué traducciones de título y descripción tiene el vídeo.
    None si no existe, no es del canal o no es público (u oculto con `permitir_oculto`, o privado con
    `permitir_privado`): entonces no se dice nada más de él."""
    r = red.pedir(f"{API}/videos?part=snippet,status,localizations&id={yt_id}",
                  cabeceras={"Authorization": "Bearer " + acceso}, timeout=30)
    if not r.ok:
        raise FalloYouTube(f"no se pudo leer el vídeo ({motivo_http(r)})")
    items = r.json().get("items") or []
    if not items:
        return None
    v = items[0]
    sn, st = v.get("snippet") or {}, v.get("status") or {}
    validos = ("public", "unlisted", "private") if permitir_privado else (
        ("public", "unlisted") if permitir_oculto else ("public",))
    if sn.get("channelId") != conf["canal_id"] or st.get("privacyStatus") not in validos:
        return None
    return {"default_language": sn.get("defaultLanguage") or "",
            "default_audio_language": sn.get("defaultAudioLanguage") or "",
            "localizations": {c: {"titulo": bool((d or {}).get("title")), "descripcion": bool((d or {}).get("description")),
                                  "len_titulo": len((d or {}).get("title") or "")}
                              for c, d in (v.get("localizations") or {}).items()},
            # (los textos, solo para comprobar si una traducción está mal; nunca se imprimen)
            "_textos": {c: {"title": (d or {}).get("title") or "", "description": (d or {}).get("description") or ""}
                        for c, d in (v.get("localizations") or {}).items()}}


def subidas(acceso, n=15):
    """Las últimas subidas del canal de la clave (3 unidades de cuota)."""
    cab = {"Authorization": "Bearer " + acceso}
    r = red.pedir(f"{API}/channels?part=id,contentDetails&mine=true", cabeceras=cab, timeout=30)
    if not r.ok or not (r.json().get("items")):
        raise FalloYouTube(f"no se pudo leer el canal ({motivo_http(r)})")
    item = r.json()["items"][0]
    lista = item["contentDetails"]["relatedPlaylists"]["uploads"]
    r = red.pedir(f"{API}/playlistItems?part=snippet&maxResults={n}&playlistId={lista}", cabeceras=cab, timeout=30)
    if not r.ok:
        raise FalloYouTube(f"no se pudieron leer las subidas ({motivo_http(r)})")
    ids = [((it.get("snippet") or {}).get("resourceId") or {}).get("videoId") for it in r.json().get("items") or []]
    return item["id"], videos(acceso, [i for i in ids if i])


def motivo_no_vale(v, conf, a_mano=False, permitir_oculto=False, solo_titulos=False):
    """"" si el vídeo se puede procesar; si no, por qué (sin dar su título: el registro es público). Un vídeo
    oculto solo vale pedido a mano (`a_mano` y `permitir_oculto`: modo discreto). Un vídeo privado o estreno
    programado (`upcoming`) solo vale con `a_mano=True` y `solo_titulos=True` (solo API de títulos y descripciones,
    sin bajar audio ni usar cookies)."""
    if not v:
        return "no existe o no se puede leer"
    if v["canal"] != conf["canal_id"]:
        return "no es de Cacharrear con Juan"
    priv_ok = bool(a_mano and solo_titulos)
    if v["privacidad"] == "private" and not priv_ok:
        return ("es privado o está programado (ponlo en Oculto, pídelo y, cuando acabe, prográmalo; "
                "o marca solo_titulos para traducir título y descripción sin bajar audio)" if a_mano
                else "no es público")
    if v["privacidad"] == "unlisted" and not (a_mano and (permitir_oculto or priv_ok)):
        return "no es público"
    if v["privacidad"] not in ("public", "unlisted", "private"):
        return "no es público"
    if v["emision"] != "none":
        if not (priv_ok and v["emision"] == "upcoming"):
            return "es un estreno o un directo que aún no ha terminado"
    if v["segundos"] < conf.get("min_segundos", 181):
        return "es un Short"
    if v["directo"]:
        return "es un directo"
    if v["segundos"] > conf.get("max_segundos_a_mano", 5400):   # (ni a mano: no cabría en un trabajo)
        return f"dura más de {conf.get('max_segundos_a_mano', 5400) // 60} min"
    if v["segundos"] > conf.get("max_segundos", 2700) and not a_mano:
        return f"dura más de {conf.get('max_segundos', 2700) // 60} min (pídelo a mano si lo quieres)"
    return ""


def id_de(texto):
    """El id de un vídeo a partir de su enlace o del propio id."""
    t = str(texto or "").strip()
    m = re.search(r"(?:v=|youtu\.be/|shorts/|live/|embed/)([A-Za-z0-9_-]{11})", t)
    if m:
        return m.group(1)
    return t if re.fullmatch(r"[A-Za-z0-9_-]{11}", t) else ""
