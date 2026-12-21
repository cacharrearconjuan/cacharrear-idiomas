"""Gemini con la clave propia de Google AI Studio (GEMINI_API_KEY, nivel gratis), por su API compatible con
OpenAI. Modelos en cascada (config.json → ia.modelos_texto para las tandas de frases; ia.modelos_titulos, con los
Flash delante, para títulos y revisiones, que son pocas llamadas y donde un Flash-Lite se equivoca más), con:
- separación mínima entre llamadas al mismo modelo (Flash-Lite: 15 por minuto);
- 429 del minuto: una espera (lo que diga Retry-After, entre 20 y 65 s) y un reintento; si vuelve, ese modelo
  se aparta 75 s y se pasa al siguiente;
- 429 del día («PerDay»): ese modelo, fuera hasta que acabe el trabajo;
- 503 (saturado) o 404: al siguiente.
Si fallan todos los de Gemini, respaldo con Groq (GROQ_API_KEY, la misma de Whisper; ia.modelos_respaldo), con
las mismas reglas.
"""
import json
import os
import re
import time

from . import red


class FalloIA(Exception):
    def __init__(self, texto, espera=None):
        super().__init__(texto)
        self.espera = espera


ESTADO = {"ultima": {}, "agotados": set(), "enfria": {}, "clave_mal": False, "clave_mal_respaldo": False}


def reiniciar():
    ESTADO.update(ultima={}, agotados=set(), enfria={}, clave_mal=False, clave_mal_respaldo=False)


def clave_respaldo():
    return os.environ.get("GROQ_API_KEY", "").strip()


def _es_respaldo(conf, modelo):
    return modelo in (conf["ia"].get("modelos_respaldo") or [])


def clave():
    return os.environ.get("GEMINI_API_KEY", "").strip()


def cupo_diario(texto):
    return bool(re.search(r"per[ _]?day|daily|por d[ií]a", str(texto or ""), re.I))


def extraer_json(texto):
    """El primer objeto JSON del texto (aunque venga con ```json … ``` o texto alrededor)."""
    t = re.sub(r"<think>.*?</think>", "", str(texto or ""), flags=re.S)   # (modelos que razonan en voz alta)
    t = re.sub(r"^```(?:json)?|```$", "", t.strip(), flags=re.M)
    dec = json.JSONDecoder()
    for i, ch in enumerate(t):
        if ch == "{":
            try:
                out, _ = dec.raw_decode(t[i:])
                if isinstance(out, dict):
                    return out
            except ValueError:
                continue
    return None


def separacion(conf, modelo):
    """Segundos entre llamadas al mismo modelo: los Flash-Lite aguantan 15 por minuto (5 s); los Flash, 5 (13 s)."""
    if _es_respaldo(conf, modelo):
        return float(conf["ia"].get("separacion_respaldo_s", 4))
    if "lite" in modelo:
        return float(conf["ia"].get("separacion_s", 5))
    return float(conf["ia"].get("separacion_flash_s", 13))


def _espera_429(valor, separacion=0):
    try:
        pide = float(valor or 0)
    except (TypeError, ValueError):
        pide = 0.0
    return min(65.0, max(20.0, pide, float(separacion or 0)))


def _llamar(conf, modelo, mensajes, max_tokens):
    if _es_respaldo(conf, modelo):                 # (Groq: su dirección, su clave y como mucho 8000 de salida)
        url, llave, max_tokens = conf["ia"]["respaldo_url"], clave_respaldo(), min(max_tokens, 8000)
    else:
        url, llave = conf["ia"]["url"], clave()
    datos = {"model": modelo, "temperature": 0.3, "max_tokens": max_tokens, "messages": mensajes}
    r = red.pedir(url, datos=datos, cabeceras={"Authorization": "Bearer " + llave}, timeout=180, metodo="POST")
    if r.status == 0:
        raise FalloIA("sin respuesta (" + (r.error or "red") + ")")
    if r.status in (401, 403):
        raise FalloIA(f"clave rechazada (HTTP {r.status})")
    if r.status == 429:
        # Google suele decir la espera en el cuerpo («retryDelay": "37s») más que en Retry-After
        m = re.search(r'retryDelay"?\s*:\s*"?(\d+(?:\.\d+)?)s', r.texto)
        # Un modelo con cupo 0 en el nivel gratis («limit: 0»): no hay nada que esperar
        sin_cupo = re.search(r'(?:"?limit"?|quota_limit_value)"?\s*[:=]\s*"?0\b', r.texto)
        raise FalloIA("cupo del día agotado (429)" if cupo_diario(r.texto) or sin_cupo else "cupo del minuto (429)",
                      espera=r.cabecera("retry-after") or (m.group(1) if m else None))
    if not r.ok:
        detalle = ""
        if _es_respaldo(conf, modelo):             # (Groq dice el porqué en el cuerpo; sin claves ni direcciones)
            try:
                detalle = str((r.json().get("error") or {}).get("message") or "")
            except (ValueError, AttributeError):
                detalle = (r.texto or "")[:200]
            detalle = re.sub(r"\s+", " ", red.sin_urls(detalle))[:160]
        raise FalloIA(f"HTTP {r.status}" + (f" ({detalle})" if detalle else ""))
    try:
        eleccion = r.json()["choices"][0]
        msg = eleccion["message"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise FalloIA("respuesta con formato raro")
    if eleccion.get("finish_reason") == "length":
        raise FalloIA("respuesta cortada (se acabaron los tokens)")
    out = extraer_json(msg.get("content") or "")
    if out is None:
        raise FalloIA("respuesta sin JSON")
    return out


def pedir(conf, sistema, contenido, validar=None, max_tokens=8000, registro=print, modelos=None):
    """El JSON que devuelva el primer modelo que responda bien (de `modelos`, o de ia.modelos_texto).
    `validar(out)` puede lanzar FalloIA para probar el siguiente modelo."""
    modelos = list(modelos or conf["ia"]["modelos_texto"])
    mensajes = [{"role": "system", "content": sistema}, {"role": "user", "content": contenido}]
    motivos = []
    if clave() and not ESTADO["clave_mal"]:
        try:
            return _cascada(conf, modelos, mensajes, max_tokens, validar, registro, motivos, "clave_mal")
        except FalloIA as e:
            if getattr(e, "parar", False):          # (un borrador largo va a acortarse, no a Groq)
                raise
    else:
        motivos.append("Gemini: " + ("Google rechazó la clave" if ESTADO["clave_mal"] else "falta GEMINI_API_KEY"))
    respaldo = list(conf["ia"].get("modelos_respaldo") or [])
    if respaldo and conf["ia"].get("respaldo_url") and clave_respaldo() and not ESTADO["clave_mal_respaldo"]:
        registro(f"[ia] respaldo Groq: {', '.join(respaldo)}")
        try:
            return _cascada(conf, respaldo, mensajes, max_tokens, validar, registro, motivos, "clave_mal_respaldo")
        except FalloIA as e:
            if getattr(e, "parar", False):
                raise
    raise FalloIA("; ".join(motivos) or "ningún modelo disponible")


def _cascada(conf, modelos, mensajes, max_tokens, validar, registro, motivos, marca_clave):
    """Prueba `modelos` en orden (las reglas de arriba). FalloIA si ninguno sale; los motivos van a `motivos`."""
    # Si todos están con el minuto lleno (y ninguno gastado del todo), se espera al primero que se libere en vez
    # de dar el idioma por perdido sin probar (lo vio la revisión)
    vivos = [m for m in modelos if m not in ESTADO["agotados"]]
    if vivos and all(ESTADO["enfria"].get(m, 0) > time.time() for m in vivos):
        falta = min(ESTADO["enfria"][m] for m in vivos) - time.time()
        if falta <= 90:
            registro(f"[ia] todos con el minuto lleno; espero {falta:.0f} s")
            time.sleep(max(0.0, falta))
            for m in vivos:                         # (solo los que ya cumplieron su espera)
                if ESTADO["enfria"].get(m, 0) <= time.time():
                    ESTADO["enfria"].pop(m, None)
    for m in modelos:
        if m in ESTADO["agotados"] or ESTADO["enfria"].get(m, 0) > time.time():
            continue
        sep = separacion(conf, m)
        espera = sep - (time.time() - ESTADO["ultima"].get(m, 0))
        if espera > 0:
            time.sleep(espera)
        ESTADO["ultima"][m] = time.time()
        try:
            return _probar(conf, m, mensajes, max_tokens, validar, sep, modelos, registro)
        except FalloIA as e:
            motivos.append(f"{m}: {e}")
            registro(f"[ia] {m}: {e}")
            if getattr(e, "parar", False):          # (p. ej., un borrador bueno pero largo: se acorta ese)
                raise
            if str(e).startswith("clave rechazada"):
                ESTADO[marca_clave] = True
                break
            if str(e).startswith("cupo del día") or "HTTP 404" in str(e):
                ESTADO["agotados"].add(m)
            elif "429" in str(e):
                ESTADO["enfria"][m] = time.time() + 75
            elif "HTTP 503" in str(e):              # (saturado: no volver a probarlo en cada idioma)
                ESTADO["enfria"][m] = time.time() + 85
    raise FalloIA("; ".join(motivos) or "ningún modelo disponible")


def _probar(conf, m, mensajes, max_tokens, validar, sep, modelos, registro):
    """Una llamada a un modelo, con su reintento tras un 429 del minuto y, si es el último que queda vivo, un
    reintento corto tras un 503 o un fallo de red."""
    try:
        try:
            out = _llamar(conf, m, mensajes, max_tokens)
        except FalloIA as e:
            if "minuto" not in str(e):
                raise
            s = _espera_429(e.espera, sep)
            registro(f"[ia] {m}: cupo del minuto lleno; espero {s:.0f} s")
            time.sleep(s)
            ESTADO["ultima"][m] = time.time()
            out = _llamar(conf, m, mensajes, max_tokens)
    except FalloIA as e:
        otros = [x for x in modelos[modelos.index(m) + 1:] if x not in ESTADO["agotados"]
                 and ESTADO["enfria"].get(x, 0) <= time.time()]
        if otros or not ("HTTP 503" in str(e) or str(e).startswith("sin respuesta")):
            raise
        registro(f"[ia] {m}: {e}; reintento en 15 s (no queda otro modelo)")
        time.sleep(15)
        ESTADO["ultima"][m] = time.time()
        out = _llamar(conf, m, mensajes, max_tokens)
    if validar:
        validar(out)
    return out
