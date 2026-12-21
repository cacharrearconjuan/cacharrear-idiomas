"""Traducción con Gemini: título y descripción (para buscar en cada idioma) y los subtítulos frase a frase,
ajustados a los segundos que dura cada frase (isócronos: el doblaje tiene que caber), y los .srt."""
import re

from . import ia

NOMBRES = {"en": "English (United States)", "pt-BR": "Brazilian Portuguese", "ar": "Modern Standard Arabic",
           "fr": "French (France)", "zh-CN": "Simplified Chinese (Mainland China)", "hi": "Hindi (Devanagari script)",
           "id": "Indonesian", "ru": "Russian"}
URL = re.compile(r"https?://[^\s<>\"'«»（）\[\]{}]+")
CAPITULO = re.compile(r"^\s*\(?(\d{1,2}:)?\d{1,2}:\d{2}\)?", re.M)


# Letras propias de cada escritura: una traducción al chino, al hindi o al árabe tiene que llevarlas
ESCRITURA = {"zh-CN": r"[\u3400-\u9fff]", "hi": r"[\u0900-\u097f]", "ar": r"[\u0600-\u06ff]",
             "ru": r"[\u0400-\u04ff]"}


def _limpio(t):
    """Sin enlaces, hashtags ni marcas de capítulo (lo que se queda igual en cualquier idioma)."""
    t = URL.sub(" ", str(t or ""))
    t = re.sub(r"#\w+", " ", t)
    return CAPITULO.sub(" ", t)


def en_su_idioma(idioma, texto, original=""):
    """¿Está `texto` de verdad en `idioma`? En chino, hindi y árabe, al menos un 20 % de sus letras son de su
    escritura (los nombres como «AtlasOS» o «Windows 11» se quedan en latino); en los demás, no es el original."""
    t = _limpio(texto)
    letras = re.findall(r"[^\W\d_]", t)
    if idioma in ESCRITURA:
        propias = len(re.findall(ESCRITURA[idioma], t))
        return propias >= 2 and propias >= 0.2 * len(letras)
    return " ".join(t.lower().split()) != " ".join(_limpio(original).lower().split())


def frases_sin_traducir(traduccion, original, minimo=30):
    """Frases del original (de `minimo` letras o más, sin enlaces ni hashtags) que siguen tal cual en la traducción:
    Gemini a veces deja en español el primer párrafo y traduce el resto."""
    out = []
    for linea in _limpio(original).splitlines():
        for frase in re.split(r"(?<=[.!?¡¿…])\s+", linea):
            f = " ".join(frase.split()).strip(" -–—·•✅👉🔥🚀💻")
            if len(re.findall(r"[^\W\d_]", f)) >= minimo and f in " ".join(str(traduccion or "").split()):
                out.append(f)
    return out


def motivo_mala(idioma, titulo, descripcion, titulo_es, descripcion_es):
    """"" si el título y la descripción están bien traducidos; si no, por qué (para repetir o rehacer)."""
    if not en_su_idioma(idioma, titulo, titulo_es):
        return "el título no está traducido"
    if descripcion_es and len(re.findall(r"[^\W\d_]", _limpio(descripcion_es))) >= 40:
        if not en_su_idioma(idioma, descripcion, descripcion_es):
            return "la descripción no está traducida"
        if frases_sin_traducir(descripcion, descripcion_es):
            return "la descripción tiene frases en español"
    return ""


def _glosario(conf):
    return ", ".join(conf.get("glosario_no_traducir") or [])


def _urls(texto):
    """Los enlaces del texto, sin la puntuación que se les pega al final («…/x.», «…/x)», «…/x。»)."""
    out = set()
    for u in URL.findall(texto or ""):
        while True:
            v = u.rstrip(".,;:!?…。，、；：！？")
            if v.endswith(")") and v.count(")") > v.count("("):   # «(https://…)»: el paréntesis no es del enlace
                v = v[:-1]
            if v == u:
                break
            u = v
        out.add(u)
    return out


def metadatos(conf, titulo, descripcion, idiomas, registro=print):
    """{idioma: {"titulo", "descripcion"}}: un título natural y con gancho en cada idioma (≤ 100 caracteres) y la
    descripción entera (≤ 5000 bytes, el límite de YouTube), con los enlaces, los capítulos (00:00) y los hashtags
    intactos. Una llamada por idioma: con los 6 juntos, la respuesta podía llegar cortada. El idioma que falle se
    queda fuera (con su aviso) y los demás siguen."""
    out = {}
    for c in idiomas:
        try:
            out[c] = _metadatos_uno(conf, titulo, descripcion, c, registro)
        except ia.FalloIA as ex:
            registro(f"[traducir] título y descripción en {c}: {ex}")
    return out


def _metadatos_uno(conf, titulo, descripcion, c, registro=print):
    sistema = ("You are a professional YouTube localizer for a Spanish tech channel (PS5 scene, Windows, Fire TV, "
               "home servers). Translate the video title and description from Spanish into each requested language. "
               "Rules: the title must sound native and catchy in that language, max 100 characters, keep emojis; "
               "never translate these terms: " + _glosario(conf) + ". In the description keep EVERY URL exactly as "
               "it is, keep the chapter timestamps (00:00) at the start of their lines, keep hashtags as they are, "
               "and translate everything else naturally. The description must stay under 4500 bytes in UTF-8 "
               "(shorten the prose, never the links or chapters, if needed). Reply only with JSON: "
               "{\"titulo\": \"...\", \"descripcion\": \"...\"}")
    contenido = (f"Target language: {NOMBRES.get(c, c)} ({c})\n\n<titulo>\n" + titulo + "\n</titulo>\n\n<descripcion>\n"
                 + (descripcion or "") + "\n</descripcion>")
    x = ia.pedir(conf, sistema, contenido, validar=lambda x: _valida(c, x, titulo, descripcion), max_tokens=12000,
                 registro=registro)
    return {"titulo": " ".join(str(x["titulo"]).split()), "descripcion": str(x["descripcion"]).strip()}


def problema(idioma, x, titulo, descripcion):
    """"" si la traducción {titulo, descripcion} vale para YouTube; si no, el motivo."""
    try:
        _valida(idioma, x, titulo, descripcion)
        return ""
    except ia.FalloIA as ex:
        return str(ex)


def _valida(c, x, titulo, descripcion):
    """Lo que tiene que cumplir cualquier título y descripción traducidos (si no, FalloIA y se pide otra vez)."""
    t = " ".join(str((x or {}).get("titulo") or "").split())
    if not t or len(t) > 100:
        raise ia.FalloIA("título vacío o de más de 100 caracteres")
    desc = str(x.get("descripcion") or "")
    if descripcion and not desc.strip():
        raise ia.FalloIA("descripción vacía")
    if len(desc.strip().encode("utf-8")) > 5000:   # (en chino, hindi o árabe, cada letra son 2-3 bytes)
        raise ia.FalloIA("descripción de más de 5000 bytes")
    urls, d_urls = _urls(descripcion), _urls(desc)
    if d_urls != urls:                          # ni uno de menos ni uno inventado
        raise ia.FalloIA(f"enlaces distintos ({len(urls - d_urls)} faltan, {len(d_urls - urls)} sobran)")
    if _capitulos(desc) != _capitulos(descripcion):   # los mismos capítulos, en el mismo orden
        raise ia.FalloIA("los capítulos no coinciden")
    if _hashtags(desc) != _hashtags(descripcion):   # los hashtags del canal, siempre como en español
        raise ia.FalloIA("hashtags distintos del original")
    mala = motivo_mala(c, t, desc, titulo, descripcion)   # (p. ej., el título en chino… en español)
    if mala:
        raise ia.FalloIA(mala)


def revisar(conf, idioma, titulo, descripcion, actual, registro=print):
    """Revisa una traducción que ya está en YouTube (la de su doblaje automático, o una anterior). None si está
    bien; si tiene errores de verdad, {titulo, descripcion} corregidos. Si ni la revisión sale, None (no se toca)."""
    mal = problema(idioma, {"titulo": actual.get("title"), "descripcion": actual.get("description")}, titulo,
                   descripcion)
    if mal:                                     # (otro idioma, enlaces o capítulos rotos…): traducción nueva
        registro(f"[traducir] {idioma}: la de YouTube no vale ({mal}): la rehago")
        return dict(_metadatos_uno(conf, titulo, descripcion, idioma, registro), errores=[f"rehecha: {mal}"])
    sistema = ("You are a strict reviewer of YouTube title and description translations for a Spanish tech channel "
               "(PS5 scene, Windows, Fire TV, home servers). Compare the Spanish original with the current " +
               NOMBRES.get(idioma, idioma) + " translation. Report ONLY real errors: wrong meaning, missing or added "
               "content, untranslated Spanish text, technical names that were translated or misspelled (keep: " +
               _glosario(conf) + "), unnatural or machine-sounding phrasing that a native viewer would notice, or a "
               "title that is not catchy at all. Hashtags must stay EXACTLY as in the Spanish original (never translate them, a Spanish hashtag is NOT an error). Style preferences are NOT errors. If there are no real errors, "
               "reply {\"errores\": []}. Otherwise reply with the corrected full translation, keeping every URL, "
               "chapter timestamp and hashtag exactly as in the original, title max 100 characters: "
               "{\"errores\": [\"...\"], \"titulo\": \"...\", \"descripcion\": \"...\"}. Reply only with JSON.")
    contenido = (f"Language: {NOMBRES.get(idioma, idioma)} ({idioma})\n\n<original_titulo>\n{titulo}\n"
                 f"</original_titulo>\n<original_descripcion>\n{descripcion or ''}\n</original_descripcion>\n\n"
                 f"<actual_titulo>\n{actual.get('title') or ''}\n</actual_titulo>\n<actual_descripcion>\n"
                 f"{actual.get('description') or ''}\n</actual_descripcion>")

    def validar(x):
        if not isinstance((x or {}).get("errores"), list):
            raise ia.FalloIA("sin «errores»")
        if x["errores"]:
            _valida(idioma, x, titulo, descripcion)
    try:
        x = ia.pedir(conf, sistema, contenido, validar=validar, max_tokens=12000, registro=registro)
    except ia.FalloIA as ex:
        registro(f"[traducir] {idioma}: no se pudo revisar ({str(ex)[:80]}): se deja como está")
        return None
    if not x["errores"]:
        return None
    registro(f"[traducir] {idioma}: {len(x['errores'])} error(es) en la traducción de YouTube: la corrijo")
    return {"titulo": " ".join(str(x["titulo"]).split()), "descripcion": str(x["descripcion"]).strip(),
            "errores": [str(e)[:200] for e in x["errores"]][:5]}


def corregir_espanol(conf, lista, registro=print):
    """La transcripción en español, revisada antes de nada (ortografía, tildes, puntuación, nombres técnicos): es la
    base de los subtítulos en español, de las traducciones y, en YouTube, de su doblaje automático. Devuelve la lista
    con los textos corregidos; lo que no sale bien se queda como estaba (nunca falla)."""
    sistema = ("You proofread the automatic Spanish (Spain) transcription of a tech YouTube video (PS5 scene, Windows, "
               "Fire TV, home servers). For each line fix ONLY: spelling, accents, punctuation, capitalization and "
               "misheard technical names (correct spellings: " + _glosario(conf) + "). Never change the meaning, never "
               "summarize, merge or split lines, never translate, keep colloquial Spanish as spoken. Reply only with "
               "JSON: {\"frases\": [{\"id\": 1, \"texto\": \"...\"}]} with every id.")
    tam = int(conf["ia"].get("frases_por_tanda", 65))
    nuevo = {}
    for k in range(0, len(lista), tam):
        fs = lista[k:k + tam]
        contenido = "\n".join(f"[{f['id']}] {f['texto']}" for f in fs)

        def validar(o):
            if not isinstance((o or {}).get("frases"), list):
                raise ia.FalloIA("sin «frases»")
        try:
            o = ia.pedir(conf, sistema, contenido, validar=validar, max_tokens=16000, registro=registro)
        except ia.FalloIA as ex:
            registro(f"[español] {len(fs)} frases sin revisar ({str(ex)[:80]})")
            continue
        orig = {f["id"]: f["texto"] for f in fs}
        for x in o["frases"]:
            if not isinstance(x, dict) or not str(x.get("id", "")).isdigit() or int(x["id"]) not in orig:
                continue
            t = " ".join(str(x.get("texto") or "").split())
            o_t = orig[int(x["id"])]
            # Una corrección, no otra frase: longitud parecida y sigue siendo español (no traducida)
            if t and 0.6 <= len(t) / max(1, len(o_t)) <= 1.6:
                nuevo[int(x["id"])] = t
    cambiadas = sum(1 for f in lista if nuevo.get(f["id"], f["texto"]) != f["texto"])
    registro(f"[español] transcripción revisada: {cambiadas} de {len(lista)} frases corregidas")
    return [dict(f, texto=nuevo.get(f["id"], f["texto"])) for f in lista]


def _hashtags(texto):
    return sorted(set(re.findall(r"#\w+", URL.sub(" ", texto or ""))))


def _capitulos(texto):
    return [m.group(0).strip("() ") for m in CAPITULO.finditer(texto or "")]


def frases(conf, lista, idioma, registro=print):
    """[texto traducido] en el mismo orden que `lista` (las frases de fuente.agrupar), en tandas de unas 40.
    Cada frase lleva su duración: se pide que, dicha en voz alta, quepa en esos segundos."""
    sistema = ("You translate Spanish voice-over lines of a tech tutorial into " + NOMBRES.get(idioma, idioma) + " for "
               "dubbing. Each line has an id and the seconds it lasts. Rules: natural spoken language, same meaning, "
               "and SHORT enough to be said aloud at a normal pace within those seconds (be concise: French and "
               "Hindi tend to run long). Never translate: " + _glosario(conf) + ". Keep numbers, versions and "
               "button names. Reply only with JSON: {\"frases\": [{\"id\": 1, \"texto\": \"...\"}]}")
    tam = int(conf["ia"].get("frases_por_tanda", 65))
    out = {}

    def tanda(fs):
        ids = {f["id"] for f in fs}
        contenido = "\n".join(f"[{f['id']}] ({f['fin'] - f['ini']:.1f}s) {f['texto']}" for f in fs)

        def validar(o):
            xs = (o or {}).get("frases")
            if not isinstance(xs, list):
                raise ia.FalloIA("sin «frases»")
            vistos = {int(x.get("id")) for x in xs if isinstance(x, dict) and str(x.get("id", "")).isdigit()
                      and str(x.get("texto") or "").strip()}
            if len(ids - vistos) > max(1, len(ids) // 10):
                raise ia.FalloIA(f"faltan {len(ids - vistos)} de {len(ids)} frases")
            # Que estén de verdad en su idioma (una frase corta como «PS5» puede quedarse igual)
            orig = {f["id"]: f["texto"] for f in fs}
            malas = [x for x in xs if isinstance(x, dict) and str(x.get("id", "")).isdigit()
                     and int(x["id"]) in orig and len(re.findall(r"[^\W\d_]", orig[int(x["id"])])) >= 12
                     and not en_su_idioma(idioma, str(x.get("texto") or ""), orig[int(x["id"])])]
            if len(malas) > max(1, len(fs) // 5):
                raise ia.FalloIA(f"{len(malas)} frases sin traducir a {idioma}")
        try:
            o = ia.pedir(conf, sistema, contenido, validar=validar, max_tokens=16000, registro=registro)
        except ia.FalloIA as ex:
            # Una tanda que no sale (cortada, JSON roto…) se parte en dos antes de rendirse; una pequeña que aun así
            # no sale se queda sin traducir (solo esas frases) y el idioma sigue
            if ia.ESTADO["clave_mal"]:
                raise
            if len(fs) > 8:
                registro(f"[traducir] {idioma}: la tanda de {len(fs)} no salió ({str(ex)[:80]}); la parto en dos")
                tanda(fs[:len(fs) // 2])
                tanda(fs[len(fs) // 2:])
                return
            registro(f"[traducir] {idioma}: {len(fs)} frases sin traducir ({str(ex)[:80]})")
            return
        for x in o["frases"]:
            t = " ".join(str((x or {}).get("texto") or "").split()) if isinstance(x, dict) else ""
            if t and str(x.get("id", "")).isdigit():
                out[int(x["id"])] = t
    for k in range(0, len(lista), tam):
        tanda(lista[k:k + tam])
    if lista and not out:
        raise ia.FalloIA(f"no salió ninguna frase en {idioma}")
    # Las que se quedaron sin traducir: None. En el .srt van en español; en el doblaje se quedan en silencio (ni voz
    # extranjera leyendo español ni la voz de Juan por debajo)
    return [out.get(f["id"]) or None for f in lista]


def _t(s):
    ms = int(round(max(0.0, float(s)) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def srt(lista, textos):
    """Un .srt válido: numerado desde 1, tiempos hh:mm:ss,mmm que no se pisan y sin líneas vacías (una frase sin
    traducir va en español)."""
    bloques, n = [], 0
    for k, (f, t) in enumerate(zip(lista, textos)):
        t = " ".join(str(t or f.get("texto") or "").split())
        if not t:
            continue
        fin = f["fin"]
        if k + 1 < len(lista):
            fin = min(fin, lista[k + 1]["ini"] - 0.01)
        fin = max(fin, f["ini"] + 0.3)
        if k + 1 < len(lista):
            fin = min(fin, lista[k + 1]["ini"] - 0.01)
        fin = max(fin, f["ini"] + 0.1)                 # nunca un final antes del principio
        n += 1
        bloques.append(f"{n}\n{_t(f['ini'])} --> {_t(fin)}\n{t}\n")
    return "\n".join(bloques)
