"""Gemini con la clave propia de Google AI Studio (GEMINI_API_KEY, nivel gratis), por su API compatible con
OpenAI. Modelos en cascada (config.json → ia.modelos_texto para las tandas de frases; ia.modelos_titulos, con los
Flash delante, para títulos y revisiones, que son pocas llamadas y donde un Flash-Lite se equivoca más), con:
- separación mínima entre llamadas al mismo modelo (Flash-Lite: 15 por minuto);
- 429 del minuto: una espera (lo que diga Retry-After, entre 20 y 65 s) y un reintento; si vuelve, ese modelo
  se aparta 75 s y se pasa al siguiente;
- 429 del día («PerDay»): ese modelo, fuera hasta que acabe el trabajo;
- 503 (saturado) o 404: al siguiente.
Si fallan todos los de Gemini, respaldo con Groq (GROQ_API_KEY, la misma de Whisper; ia.modelos_respaldo), con
las mismas reglas. Groq gratis da 8000 tokens por minuto y modelo, contando lo que se manda y la salida que se pide: se
pide solo la que cabe, y a quien puede partir su encargo (las tandas de frases) se le dice en qué parte cabe (NoCabe).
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


class NoCabe(FalloIA):
    """El encargo entero no cabe en una llamada al respaldo. `cabe`: la parte que sí (entre 0 y 1)."""
    def __init__(self, texto, cabe):
        super().__init__(texto)
        self.cabe = cabe


MARGEN_TPM = 0.92                                   # (los tokens se calculan a ojo: que sobre algo)
SALIDA_MIN = 400                                    # con menos salida que esto, ni se pide


ESTADO = {"ultima": {}, "agotados": set(), "enfria": {}, "clave_mal": False, "clave_mal_respaldo": False}
# Modelos de Gemini sin cupo hasta mañana (día de California): pasan de una ronda a otra por estado.json
# («cuota_gemini»), para no volver a pedirlos en cada ronda del mismo día
CUOTA = {"dia": None, "agotados": set()}


def reiniciar():
    ESTADO.update(ultima={}, agotados=set(), enfria={}, clave_mal=False, clave_mal_respaldo=False)
    CUOTA.update(dia=None, agotados=set())


def dia_pt(momento=None):
    """El día de las cuotas de Google: se reinician a medianoche de California (las 9:00 en España)."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    return (momento or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat()


def _al_dia(momento=None):
    """Los gastados son de un día de California: si ya es otro, fuera (también de los «agotados» de esta ronda)."""
    hoy = dia_pt(momento)
    if CUOTA["dia"] != hoy:
        if CUOTA["dia"]:
            ESTADO["agotados"].difference_update(CUOTA["agotados"])
            CUOTA["agotados"].clear()
        CUOTA["dia"] = hoy
    return hoy


def cuota_cargar(e, momento=None):
    """Al cargar estado.json: los Gemini que otra ronda ya gastó hoy no se vuelven a pedir."""
    c = (e or {}).get("cuota_gemini") if isinstance(e, dict) else None
    c = c if isinstance(c, dict) else {}
    if c.get("dia_pt") == _al_dia(momento):
        nuevos = {x for x in c.get("agotados") or [] if isinstance(x, str)}
        CUOTA["agotados"].update(nuevos)
        ESTADO["agotados"].update(nuevos)


def cuota_guardar(e, momento=None):
    """Al guardar estado.json: apunta los Gemini gastados hoy (los de otro día se borran solos)."""
    if not isinstance(e, dict):
        return
    hoy = _al_dia(momento)
    c = e.get("cuota_gemini") if isinstance(e.get("cuota_gemini"), dict) else {}
    previos = set(c.get("agotados") or []) if c.get("dia_pt") == hoy else set()
    todos = previos | CUOTA["agotados"]
    if todos:
        e["cuota_gemini"] = {"dia_pt": hoy, "agotados": sorted(todos)}
    elif "cuota_gemini" in e:
        e.pop("cuota_gemini", None)


def clave_respaldo():
    return os.environ.get("GROQ_API_KEY", "").strip()


def sin_claves(conf):
    """¿No queda ninguna IA usable? (ni Gemini ni el respaldo de Groq)"""
    gemini = bool(clave()) and not ESTADO["clave_mal"]
    groq = bool(clave_respaldo() and not ESTADO["clave_mal_respaldo"] and conf["ia"].get("modelos_respaldo")
                and conf["ia"].get("respaldo_url"))
    return not gemini and not groq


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


def tokens(texto):
    """Tokens de un texto, a ojo y por lo alto (sin librerías): 3 letras por token en ASCII; en lo demás (tildes, hindi,
    chino, cirílico…), uno por letra, y tres por emoji."""
    t = str(texto or "")
    ascii_ = sum(1 for ch in t if ch < "\x80")
    emojis = sum(1 for ch in t if ch > "\uffff")
    return ascii_ // 3 + 1 + (len(t) - ascii_ - emojis) + 3 * emojis


def presupuesto(conf):
    """Tokens que se pueden gastar en una llamada al respaldo, entre lo que se manda y lo que se pide."""
    return int(float(conf["ia"].get("respaldo_tpm", 8000)) * MARGEN_TPM)


def salida_respaldo(conf, mensajes, max_tokens):
    """El max_tokens de una llamada al respaldo: lo que queda del presupuesto tras lo que se manda."""
    return min(int(max_tokens), presupuesto(conf) - sum(tokens(m.get("content")) + 8 for m in mensajes))


def _espera_429(valor, separacion=0):
    try:
        pide = float(valor or 0)
    except (TypeError, ValueError):
        pide = 0.0
    return min(65.0, max(20.0, pide, float(separacion or 0)))


def _llamar(conf, modelo, mensajes, max_tokens):
    if _es_respaldo(conf, modelo):                 # (Groq: su dirección, su clave y la salida que cabe en el minuto)
        url, llave = conf["ia"]["respaldo_url"], clave_respaldo()
        max_tokens = salida_respaldo(conf, mensajes, max_tokens)
        if max_tokens < SALIDA_MIN:
            raise FalloIA("el texto es demasiado largo para el respaldo")
    else:
        url, llave = conf["ia"]["url"], clave()
    datos = {"model": modelo, "temperature": 0.3, "max_tokens": max_tokens, "messages": mensajes}
    if _es_respaldo(conf, modelo) and "gpt-oss" in modelo:
        datos["reasoning_effort"] = "low"           # (razona poco: más tokens para la respuesta; qwen no lo admite)
    r = red.pedir(url, datos=datos, cabeceras={"Authorization": "Bearer " + llave}, timeout=180, metodo="POST")
    if r.status == 0:
        raise FalloIA("sin respuesta (" + (r.error or "red") + ")")
    if r.status in (401, 403):
        raise FalloIA(f"clave rechazada (HTTP {r.status})")
    if r.status == 429:
        # Google suele decir la espera en el cuerpo («retryDelay": "37s») más que en Retry-After
        # (y Groq, en el mensaje: «Please try again in 32.5s» o «1m2.5s»)
        # Un modelo con cupo 0 en el nivel gratis («limit: 0»): no hay nada que esperar
        sin_cupo = re.search(r'(?:"?limit"?|quota_limit_value)"?\s*[:=]\s*"?0\b', r.texto)
        raise FalloIA("cupo del día agotado (429)" if cupo_diario(r.texto) or sin_cupo else "cupo del minuto (429)",
                      espera=red.segundos_espera(r))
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


def pedir(conf, sistema, contenido, validar=None, max_tokens=8000, registro=print, modelos=None, usar_respaldo=True,
          salida=None):
    """El JSON que devuelva el primer modelo que responda bien (de `modelos`, o de ia.modelos_texto; si ninguno, de
    Groq salvo `usar_respaldo=False`). `validar(out)` puede lanzar FalloIA para probar el siguiente modelo.
    `salida`: los tokens que se espera que ocupe la respuesta, si el encargo se puede partir: cuando toca Groq y no
    cabe, NoCabe sin llegar a llamar."""
    modelos = list(modelos or conf["ia"]["modelos_texto"])
    mensajes = [{"role": "system", "content": sistema}, {"role": "user", "content": contenido}]
    motivos = []
    respaldo = list(conf["ia"].get("modelos_respaldo") or [])
    hay_respaldo = bool(usar_respaldo and respaldo and conf["ia"].get("respaldo_url") and clave_respaldo()
                        and not ESTADO["clave_mal_respaldo"])
    # (con Groq libre, no se duerme esperando a un Gemini saturado: se salta a Groq al momento)
    respaldo_listo = hay_respaldo and any(m not in ESTADO["agotados"] and ESTADO["enfria"].get(m, 0) <= time.time()
                                          for m in respaldo)
    if clave() and not ESTADO["clave_mal"]:
        try:
            return _cascada(conf, modelos, mensajes, max_tokens, validar, registro, motivos, "clave_mal",
                            esperar_si_enfriando=not respaldo_listo)
        except FalloIA as e:
            if getattr(e, "parar", False):          # (un borrador largo va a acortarse, no a Groq)
                raise
    else:
        motivos.append("Gemini: " + ("Google rechazó la clave" if ESTADO["clave_mal"] else "falta GEMINI_API_KEY"))
    if hay_respaldo and salida and any(m not in ESTADO["agotados"] for m in respaldo):
        libre = presupuesto(conf) - tokens(sistema) - 16
        if tokens(contenido) + salida > libre:
            raise NoCabe("no cabe de una vez en el respaldo", max(0.0, libre / (tokens(contenido) + salida)))
    if hay_respaldo:
        registro(f"[ia] respaldo Groq: {', '.join(respaldo)}")
        try:
            return _cascada(conf, respaldo, mensajes, max_tokens, validar, registro, motivos, "clave_mal_respaldo")
        except FalloIA as e:
            if getattr(e, "parar", False):
                raise
    raise FalloIA("; ".join(motivos) or "ningún modelo disponible")


def _cascada(conf, modelos, mensajes, max_tokens, validar, registro, motivos, marca_clave, esperar_si_enfriando=True):
    """Prueba `modelos` en orden (las reglas de arriba). FalloIA si ninguno sale; los motivos van a `motivos`.
    Con `esperar_si_enfriando=False` no duerme por modelos saturados (hay otro sitio adonde ir)."""
    # Si todos están con el minuto lleno (y ninguno gastado del todo), se espera al primero que se libere en vez
    # de dar el idioma por perdido sin probar (lo vio la revisión)
    vivos = [m for m in modelos if m not in ESTADO["agotados"]]
    if esperar_si_enfriando and vivos and all(ESTADO["enfria"].get(m, 0) > time.time() for m in vivos):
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
            return _probar(conf, m, mensajes, max_tokens, validar, sep, modelos, registro, esperar_si_enfriando)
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
                if str(e).startswith("cupo del día") and marca_clave == "clave_mal":   # (solo Gemini, y solo el cupo)
                    _al_dia()
                    CUOTA["agotados"].add(m)
            elif "429" in str(e):
                ESTADO["enfria"][m] = time.time() + 75
            elif "HTTP 503" in str(e):              # (saturado: no volver a probarlo en cada idioma)
                ESTADO["enfria"][m] = time.time() + 85
    raise FalloIA("; ".join(motivos) or "ningún modelo disponible")


def _probar(conf, m, mensajes, max_tokens, validar, sep, modelos, registro, esperar_si_enfriando=True):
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
        if otros or not esperar_si_enfriando or not ("HTTP 503" in str(e) or str(e).startswith("sin respuesta")):
            raise
        registro(f"[ia] {m}: {e}; reintento en 15 s (no queda otro modelo)")
        time.sleep(15)
        ESTADO["ultima"][m] = time.time()
        out = _llamar(conf, m, mensajes, max_tokens)
    if validar:
        validar(out)
    return out
