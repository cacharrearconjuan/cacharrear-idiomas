"""Gemini con la clave propia de Google AI Studio (GEMINI_API_KEY, nivel gratis), por su API compatible con
OpenAI. Modelos en cascada (config.json → ia.modelos_texto / modelos_vision), con:
- separación mínima entre llamadas al mismo modelo (Flash-Lite: 15 por minuto);
- 429 del minuto: una espera (lo que diga Retry-After, entre 20 y 65 s) y un reintento; si vuelve, ese modelo
  se aparta 75 s y se pasa al siguiente;
- 429 del día («PerDay»): ese modelo, fuera hasta que acabe el trabajo;
- 503 (saturado) o 404: al siguiente.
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


ESTADO = {"ultima": {}, "agotados": set(), "enfria": {}, "clave_mal": False}


def reiniciar():
    ESTADO.update(ultima={}, agotados=set(), enfria={}, clave_mal=False)


def clave():
    return os.environ.get("GEMINI_API_KEY", "").strip()


def cupo_diario(texto):
    return bool(re.search(r"per[ _]?day|daily|por d[ií]a", str(texto or ""), re.I))


def extraer_json(texto):
    """El primer objeto JSON del texto (aunque venga con ```json … ``` o texto alrededor)."""
    t = str(texto or "")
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


def _espera_429(valor, separacion=0):
    try:
        pide = float(valor or 0)
    except (TypeError, ValueError):
        pide = 0.0
    return min(65.0, max(20.0, pide, float(separacion or 0)))


def _llamar(conf, modelo, mensajes, max_tokens):
    datos = {"model": modelo, "temperature": 0.3, "max_tokens": max_tokens, "messages": mensajes}
    r = red.pedir(conf["ia"]["url"], datos=datos, cabeceras={"Authorization": "Bearer " + clave()},
                  timeout=180, metodo="POST")
    if r.status == 0:
        raise FalloIA("sin respuesta (" + (r.error or "red") + ")")
    if r.status in (401, 403):
        raise FalloIA(f"clave rechazada (HTTP {r.status})")
    if r.status == 429:
        # Google suele decir la espera en el cuerpo («retryDelay": "37s») más que en Retry-After
        m = re.search(r'retryDelay"?\s*:\s*"?(\d+(?:\.\d+)?)s', r.texto)
        raise FalloIA("cupo del día agotado (429)" if cupo_diario(r.texto) else "cupo del minuto (429)",
                      espera=r.cabecera("retry-after") or (m.group(1) if m else None))
    if not r.ok:
        raise FalloIA(f"HTTP {r.status}")
    try:
        msg = r.json()["choices"][0]["message"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise FalloIA("respuesta con formato raro")
    out = extraer_json(msg.get("content") or "")
    if out is None:
        raise FalloIA("respuesta sin JSON")
    return out


def pedir(conf, sistema, contenido, validar=None, vision=False, max_tokens=8000, registro=print):
    """El JSON que devuelva el primer modelo que responda bien. `contenido`: texto o lista (texto + imagen).
    `validar(out)` puede lanzar FalloIA para probar el siguiente modelo."""
    if not clave():
        raise FalloIA("falta GEMINI_API_KEY")
    if ESTADO["clave_mal"]:
        raise FalloIA("Google rechazó la clave")
    modelos = conf["ia"]["modelos_vision" if vision else "modelos_texto"]
    sep = float(conf["ia"].get("separacion_s", 5))
    mensajes = [{"role": "system", "content": sistema}, {"role": "user", "content": contenido}]
    motivos = []
    # Si todos están con el minuto lleno (y ninguno gastado del todo), se espera al primero que se libere en vez
    # de dar el idioma por perdido sin probar (lo vio la revisión)
    vivos = [m for m in modelos if m not in ESTADO["agotados"]]
    if vivos and all(ESTADO["enfria"].get(m, 0) > time.time() for m in vivos):
        falta = min(ESTADO["enfria"][m] for m in vivos) - time.time()
        if falta <= 90:
            registro(f"[ia] todos con el minuto lleno; espero {falta:.0f} s")
            time.sleep(max(0.0, falta))
            for m in vivos:
                ESTADO["enfria"].pop(m, None)
    for m in modelos:
        if m in ESTADO["agotados"] or ESTADO["enfria"].get(m, 0) > time.time():
            continue
        espera = sep - (time.time() - ESTADO["ultima"].get(m, 0))
        if espera > 0:
            time.sleep(espera)
        ESTADO["ultima"][m] = time.time()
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
            if validar:
                validar(out)
            return out
        except FalloIA as e:
            motivos.append(f"{m}: {e}")
            registro(f"[ia] {m}: {e}")
            if str(e).startswith("clave rechazada"):
                ESTADO["clave_mal"] = True
                break
            if str(e).startswith("cupo del día") or "HTTP 404" in str(e):
                ESTADO["agotados"].add(m)
            elif "429" in str(e):
                ESTADO["enfria"][m] = time.time() + 75
    raise FalloIA("; ".join(motivos) or "ningún modelo disponible")
