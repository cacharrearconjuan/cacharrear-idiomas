"""Traducción con Gemini: título y descripción (para buscar en cada idioma) y los subtítulos frase a frase,
ajustados a los segundos que dura cada frase (isócronos: el doblaje tiene que caber), y los .srt."""
import difflib
import re
import unicodedata

from . import ia

NOMBRES = {"en": "English (United States)", "pt-BR": "Brazilian Portuguese", "ar": "Modern Standard Arabic",
           "fr": "French (France)", "zh-CN": "Simplified Chinese (Mainland China)", "hi": "Hindi (Devanagari script)",
           "id": "Indonesian", "ru": "Russian"}
URL = re.compile(r"https?://[^\s<>\"'«»（）\[\]{}]+")
CAPITULO = re.compile(r"^\s*\(?(\d{1,2}:)?\d{1,2}:\d{2}\)?", re.M)


# Letras propias de cada escritura: una traducción al chino, al hindi, al árabe o al ruso tiene que llevarlas
ESCRITURA = {"zh-CN": r"[\u3400-\u9fff]", "hi": r"[\u0900-\u097f]", "ar": r"[\u0600-\u06ff]",
             "ru": r"[\u0400-\u04ff]"}
# Palabras que solo son españolas (no inglesas, francesas ni indonesias): tres en un texto de cinco palabras o más en
# inglés, francés o indonesio = se quedó en español aunque cambie un emoji o una letra. («para» es indonesio y «sin»
# inglés: fuera. El portugués se parece demasiado: ahí no se mira)
SOLO_ESPANOL = {"cómo", "desde", "cero", "guía", "paso", "instalar", "mejorar", "vídeo", "archivos", "ahora", "aquí",
                "también", "configurar", "descargar", "nuestro", "nuestra", "puedes", "tienes", "hacer"}
LATINAS_A_MIRAR = ("en", "fr", "id")
# Hashtags del canal (latinos): no cuenta «#1» ni lo que va pegado en otra escritura («#PS5教程» → «#PS5»)
# (delante puede ir un espacio, una puntuación de ancho completo «！、» o una letra china, pero no otra letra latina)
HASHTAG = re.compile(r"(?<![A-Za-z0-9_#&/])(#[A-Za-zÁÉÍÓÚÜÑáéíóúüñ][A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]*)")
PALABRA_LATINA = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+_-]*")
_GLOSARIO = None
# Siglas técnicas que se quedan en latino en cualquier idioma (una palabra española en mayúsculas, «TODO», «COMO»,
# «CERO», no lo es)
SIGLAS_TECNICAS = {"USB", "NAS", "OMV", "APK", "DNS", "BIOS", "UEFI", "SSD", "HDD", "HDMI", "PKG", "FPKG", "PC", "TV",
                   "OS", "ISO", "RAM", "CPU", "GPU", "URL", "VPN", "IP", "SSH", "FPS", "HDR", "SDR", "LAN", "WAN", "LED",
                   "APP", "API", "PDF", "ZIP", "RAR", "EXE", "BAT", "CMD", "PS4", "PS5", "UTF", "SRT", "M4A", "WAV",
                   "ADB", "FTP", "LXC", "SMB", "NFS", "HEN", "IPTV", "VM", "SD", "AMD", "CFW", "ROM", "NAT", "NVME",
                   "WIFI", "LTE", "VPS", "CDN", "TCP", "UDP", "HTTP", "HTTPS", "SSL", "TLS"}
# Palabras de función del español: una frase que no lleva ninguna es un nombre propio o inglés («Grand Theft Auto
# San Andreas», «Special thanks to…»), no español sin traducir
FUNCION_ES = {"el", "la", "los", "las", "de", "del", "que", "con", "para", "por", "en", "y", "un", "una", "tu", "te",
              "os", "es", "lo", "se", "al", "mi", "tus", "sus", "su", "si", "más", "muy", "como", "pero"}
# En portugués de Brasil, solo cuentan palabras que no existen en portugués («para», «de», «que», «como» sí existen)
SOLO_ES_NO_PT = {"el", "la", "los", "las", "del", "con", "y", "en", "un", "una", "es", "al", "muy", "pero"}
# Español colado en una descripción en portugués de Brasil (palabras que en portugués se escriben de otra forma)
MARCADORES_ES_PT = {"también", "después", "ahora", "aquí", "versión", "configuración", "archivo", "archivos",
                    "pantalla", "carpeta", "enlace", "enlaces", "suscríbete", "herramienta", "herramientas",
                    "siguiente"}


def _palabras_glosario(conf=None):
    """Palabras de los nombres técnicos del canal (glosario_no_traducir), en minúsculas. Con `conf`, de ahí (y se
    queda como el de esta ejecución); sin ella, el último que se dio o, si nunca, config.json (pruebas, llamadas
    sueltas)."""
    global _GLOSARIO
    if conf is not None:
        g = conf.get("glosario_no_traducir") or []
        _GLOSARIO = {w.lower() for x in g for w in str(x).split() if len(w) >= 4 or not w.islower()}
        return _GLOSARIO
    if _GLOSARIO is None:
        import json
        import os
        try:
            with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.json"),
                      encoding="utf-8") as f:
                g = json.load(f).get("glosario_no_traducir") or []
        except (OSError, ValueError):
            g = []
        _GLOSARIO = {w.lower() for x in g for w in x.split() if len(w) >= 4 or not w.islower()}
    return _GLOSARIO


def _tecnica(palabra):
    """¿Nombre técnico que se queda en latino en cualquier idioma? (con números, mayúsculas por dentro, siglas
    cortas o del glosario: «PS5», «2.4b18», «GoldHEN», «DNS», «Payload Manager»). Una palabra española normal
    («Cómo», «INSTALAR») no lo es."""
    p = palabra.strip(".+_-")
    if any(ch.isdigit() for ch in p) or p.lower() in _palabras_glosario() or p.upper() in SIGLAS_TECNICAS and p.isupper():
        return True
    return any(ch.isupper() for ch in p[1:]) and any(ch.islower() for ch in p)


def _id_int(val):
    """El id de una frase como entero, o None («²».isdigit() es True y int("²") falla)."""
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    if isinstance(val, str) and val.isascii() and val.isdigit():
        return int(val)
    return None


def _largo_titulo_yt(t):
    """Largo de un título como lo cuenta YouTube (en UTF-16: un emoji son 2)."""
    return len((t or "").encode("utf-16-le")) // 2


class Larga(ia.FalloIA):
    """Título de más de 100 caracteres o descripción de más de 5000 bytes: se puede pedir que la acorte. Con
    `parar`, ia.pedir no prueba otro modelo (se va directo a acortar ese borrador)."""

    def __init__(self, msg, *, parar=False):
        super().__init__(msg)
        self.parar = parar


def _limpio(t):
    """Sin enlaces, hashtags ni marcas de capítulo (lo que se queda igual en cualquier idioma)."""
    t = URL.sub(" ", str(t or ""))
    t = re.sub(r"#\w+", " ", t)
    return CAPITULO.sub(" ", t)


def en_su_idioma(idioma, texto, original="", minimo=0.2):
    """¿Está `texto` de verdad en `idioma`? En chino, hindi, árabe y ruso, al menos un 20 % de sus letras son de su
    escritura (`minimo`; 35 % en descripciones), sin contar las palabras latinas técnicas que ya estaban en el original («PS5», «GoldHEN 2.4b18», «Payload
    Manager»: un título muy técnico no es «sin traducir»). En los demás, no es el original y, en inglés, francés e
    indonesio, no le quedan varias palabras que solo son españolas."""
    t = _limpio(texto)
    if idioma in ESCRITURA:
        # (fuera solo los nombres técnicos que ya estaban en el original: el español sin traducir sí cuenta)
        del_original = {w.lower() for w in PALABRA_LATINA.findall(_limpio(original)) if _tecnica(w)}
        t = PALABRA_LATINA.sub(lambda m: " " if m.group(0).lower() in del_original else m.group(0), t)
        letras = re.findall(r"[^\W\d_]", t)
        propias = len(re.findall(ESCRITURA[idioma], t))
        return propias >= 2 and propias >= minimo * len(letras)
    if " ".join(t.lower().split()) == " ".join(_limpio(original).lower().split()):
        return False
    if idioma in LATINAS_A_MIRAR:
        palabras = re.findall(r"[^\W\d_]+", t.lower())
        if len(palabras) >= 5 and len(SOLO_ESPANOL & set(palabras)) >= 3:
            return False
    return True


def frases_sin_traducir(traduccion, original, idioma="", minimo=20):
    """Frases del original (de `minimo` letras o más y 3 palabras o más que no sean nombres técnicos, sin enlaces,
    capítulos ni hashtags) que siguen tal cual en la traducción: Gemini a veces deja en español el primer párrafo y
    traduce el resto. («Cacharrear con Juan» o «PlayStation 5 Slim» no cuentan: son nombres.)"""
    out = []
    traduccion_n = " " + _norm_es(_limpio(traduccion)) + " "
    for linea in _limpio(original).splitlines():
        for frase in re.split(r"(?<=[.!?¡¿…])\s+", linea):
            f = " ".join(frase.split()).strip(" -–—·•✅👉🔥🚀💻")
            normales = [w for w in re.findall(r"[^\W\d_]+", f) if not _tecnica(w)]
            if len(normales) < 3 or sum(len(w) for w in normales) < minimo:
                continue
            if idioma == "pt-BR":
                marcas = MARCADORES_ES_PT | SOLO_ES_NO_PT
            elif idioma == "fr":                    # (palabras que el francés escribe igual: no cuentan)
                marcas = (FUNCION_ES - {"la", "de", "que", "en", "un", "tu", "te", "se", "si", "y", "es"}) | SOLO_ESPANOL
            else:
                marcas = FUNCION_ES | SOLO_ESPANOL
            if not {w.lower() for w in normales} & marcas:   # (nombres propios, inglés, o igual en portugués)
                continue
            if " " + _norm_es(f) + " " in traduccion_n:
                out.append(f)
    return out


def _espanol_en_pt(texto):
    """¿Una descripción en portugués de Brasil con español colado? (¿ ¡, o dos palabras que solo son españolas)."""
    t = _limpio(texto)
    if "¿" in t or "¡" in t:
        return True
    palabras = set(re.findall(r"[^\W\d_]+", t.lower()))
    return len(palabras & MARCADORES_ES_PT) + (1 if "ñ" in t.lower() else 0) >= 2


def motivo_mala(idioma, titulo, descripcion, titulo_es, descripcion_es):
    """"" si el título y la descripción están bien traducidos; si no, por qué (para repetir o rehacer)."""
    if not en_su_idioma(idioma, titulo, titulo_es):
        return "el título no está traducido"
    if descripcion_es and len(re.findall(r"[^\W\d_]", _limpio(descripcion_es))) >= 40:
        # (en chino cada carácter vale por varias letras latinas: Rufus, Ventoy, Docker… bajan mucho el porcentaje)
        if not en_su_idioma(idioma, descripcion, descripcion_es, minimo=0.20 if idioma == "zh-CN" else 0.35):
            return "la descripción no está traducida"
        if frases_sin_traducir(descripcion, descripcion_es, idioma):
            return "la descripción tiene frases en español"
        if idioma == "pt-BR" and _espanol_en_pt(descripcion):
            return "la descripción tiene español colado"
    return ""


def _prosa(texto):
    """Lo que hay que traducir de una descripción: sin enlaces, capítulos ni hashtags, y sin espacios."""
    return re.sub(r"\s+", "", _limpio(texto))


def recortada(idioma, descripcion, descripcion_es):
    """¿Una descripción a la que le falta casi todo? (la prosa traducida, menos del 35 % de la española; en chino,
    que es mucho más corto, menos del 15 %)."""
    original = _prosa(descripcion_es)
    if len(original) < 120 or len(str(descripcion or "").encode("utf-8")) > 3500:   # (ya va al límite de YouTube)
        return False
    return len(_prosa(descripcion)) < (0.15 if idioma == "zh-CN" else 0.35) * len(original)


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


def metadatos(conf, titulo, descripcion, idiomas, registro=print, motivos=None):
    """{idioma: {"titulo", "descripcion"}}: un título natural y con gancho en cada idioma (≤ 100 caracteres) y la
    descripción entera (≤ 5000 bytes, el límite de YouTube), con los enlaces, los capítulos (00:00) y los hashtags
    intactos. Una llamada por idioma: con varios juntos, la respuesta podía llegar cortada. El idioma que falle se
    queda fuera (con su aviso, y su motivo en `motivos`) y los demás siguen."""
    _palabras_glosario(conf)                        # (el glosario sale de la configuración que ya está cargada)
    out = {}
    for c in idiomas:
        try:
            out[c] = _metadatos_uno(conf, titulo, descripcion, c, registro)
        except ia.FalloIA as ex:
            registro(f"[traducir] título y descripción en {c}: {ex}")
            if motivos is not None:
                motivos[c] = str(ex)
    return out


def es_de_largo(motivo):
    """¿El idioma falló por pasarse del largo de YouTube (aun acortado)? "titulo", "descripcion" o ""."""
    if "5000 bytes" in str(motivo):
        return "descripcion"
    return "titulo" if "100 caracteres" in str(motivo) else ""


# En estas escrituras cada letra (y cada marca que la acompaña) cuenta como carácter y ocupa 2-3 bytes: el hindi
# se pasaba de los 100 caracteres y los 5000 bytes
CORTO = ("hi", "ar", "ru", "zh-CN")


def _limites(c):
    if c in CORTO:
        return (" For this language aim for a title under 75 characters (combining marks count as characters) and "
                "make the prose about 25-30% shorter, so the description stays well under 4500 bytes in UTF-8.")
    return ""


def _modelos_titulos(conf):
    return conf["ia"].get("modelos_titulos") or None


def _metadatos_uno(conf, titulo, descripcion, c, registro=print):
    sistema = ("You are a professional YouTube localizer for a Spanish tech channel (PS5 scene, Windows, Fire TV, "
               "home servers). Translate the video title and description from Spanish into the requested language. "
               "Rules: the title must sound native and catchy in that language, max 100 characters, keep emojis; "
               "never translate these terms: " + _glosario(conf) + ". In the description keep EVERY URL exactly as "
               "it is, keep the chapter timestamps (00:00) at the start of their lines, keep hashtags exactly as they "
               "are (never translate them), and translate everything else naturally. The description must stay under "
               "4500 bytes in UTF-8 (shorten the prose, never the links or chapters, if needed)." + _limites(c) +
               " Reply only with JSON: {\"titulo\": \"...\", \"descripcion\": \"...\"}")
    contenido = (f"Target language: {NOMBRES.get(c, c)} ({c})\n\n<titulo>\n" + titulo + "\n</titulo>\n\n<descripcion>\n"
                 + (descripcion or "") + "\n</descripcion>")
    largo = {}

    def validar(x):
        try:
            _valida(c, x, titulo, descripcion)
        except Larga as ex:                         # bueno pero largo: directo a acortarlo (sin gastar más modelos)
            largo["x"] = x
            raise Larga(str(ex), parar=True) from None
    try:
        x = ia.pedir(conf, sistema, contenido, validar=validar, max_tokens=12000, registro=registro,
                     modelos=_modelos_titulos(conf))
    except ia.FalloIA:
        if "x" not in largo or ia.sin_claves(conf):
            raise
        x = _acortar(conf, c, largo["x"], titulo, descripcion, registro)
    return {"titulo": " ".join(str(x["titulo"]).split()), "descripcion": str(x["descripcion"]).strip()}


def _acortar(conf, c, borrador, titulo, descripcion, registro=print):
    """Un borrador bueno pero largo: se pide que acorte solo la prosa (con su medida exacta), en vez de repetir a
    ciegas el mismo encargo en otro modelo."""
    t = " ".join(str(borrador.get("titulo") or "").split())
    d = str(borrador.get("descripcion") or "").strip()
    registro(f"[traducir] {c}: el borrador se pasa de largo ({len(t)} caracteres; {len(d.encode('utf-8'))} bytes): "
             "lo acorto")
    meta = 75 if c in CORTO else 90
    sistema = ("You shorten a YouTube title and description that are already translated into " + NOMBRES.get(c, c) +
               ". Too long: the title is " + str(_largo_titulo_yt(t)) + " characters and the description is " +
               str(len(d.encode("utf-8"))) + " bytes in UTF-8. Shorten ONLY the prose so the title is at most " +
               str(meta) + " characters and the description at most 4500 bytes in UTF-8. Keep the same language, "
               "every URL, every chapter timestamp line and every hashtag exactly as they are. Reply only with JSON: "
               "{\"titulo\": \"...\", \"descripcion\": \"...\"}")
    contenido = f"<titulo>\n{t}\n</titulo>\n<descripcion>\n{d}\n</descripcion>"
    try:
        return ia.pedir(conf, sistema, contenido, validar=lambda x: _valida(c, x, titulo, descripcion),
                        max_tokens=12000, registro=registro, modelos=_modelos_titulos(conf))
    except ia.FalloIA as ex:
        if c not in CORTO or "5000 bytes" not in str(ex) or ia.sin_claves(conf):
            raise
    # 2.ª pasada (hindi, árabe, ruso, chino: 2-3 bytes por letra): con el presupuesto exacto que deja lo fijo
    fijos = len("\n".join(sorted(_urls(descripcion)) + [m.group(0) for m in CAPITULO.finditer(descripcion or "")]
                          + _hashtags(descripcion)).encode("utf-8"))
    presupuesto = max(400, 4700 - fijos)
    registro(f"[traducir] {c}: sigue largo; prosa ultrabreve (≤ {presupuesto} bytes)")
    sistema = ("You shorten a YouTube description already translated into " + NOMBRES.get(c, c) + ". The links, "
               "chapter timestamps and hashtags take " + str(fijos) + " bytes; ALL the remaining prose together must "
               "take at most " + str(presupuesto) + " bytes in UTF-8 (very brief: one short sentence per chapter at "
               "most). Keep the same language and every URL, chapter timestamp line and hashtag exactly as they are. "
               "Title at most " + str(meta) + " characters. Reply only with JSON: {\"titulo\": \"...\", "
               "\"descripcion\": \"...\"}")
    return ia.pedir(conf, sistema, contenido, validar=lambda x: _valida(c, x, titulo, descripcion), max_tokens=12000,
                    registro=registro, modelos=_modelos_titulos(conf))


def problema(idioma, x, titulo, descripcion):
    """"" si la traducción {titulo, descripcion} vale para YouTube; si no, el motivo."""
    try:
        _valida(idioma, x, titulo, descripcion)
    except ia.FalloIA as ex:
        return str(ex)
    if recortada(idioma, (x or {}).get("descripcion"), descripcion):
        return "la descripción está recortada (le falta casi todo)"
    return ""


def _valida(c, x, titulo, descripcion):
    """Lo que tiene que cumplir cualquier título y descripción traducidos (si no, FalloIA y se pide otra vez)."""
    t = " ".join(str((x or {}).get("titulo") or "").split())
    if not t:
        raise ia.FalloIA("título vacío")
    desc = str(x.get("descripcion") or "")
    if descripcion and not desc.strip():
        raise ia.FalloIA("descripción vacía")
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
    # El largo, lo último: así «bueno pero largo» (que se puede acortar) es de verdad bueno en todo lo demás
    if _largo_titulo_yt(t) > 100:
        raise Larga("título de más de 100 caracteres")
    if len(desc.strip().encode("utf-8")) > 5000:   # (en chino, hindi o árabe, cada letra son 2-3 bytes)
        raise Larga("descripción de más de 5000 bytes")


def _normal_cita(t):
    t = unicodedata.normalize("NFC", str(t or "")).lower()
    for a, b in (("«", '"'), ("»", '"'), ("“", '"'), ("”", '"'), ("‘", "'"), ("’", "'")):
        t = t.replace(a, b)
    return " ".join(t.split())


def _errores_con_cita(errores, actual):
    """Solo los errores que citan un trozo que está de verdad en el título o la descripción de YouTube: un error
    sin cita real es una alucinación del revisor (y no se cambia nada por él)."""
    texto = _normal_cita(f"{actual.get('title') or ''}\n{actual.get('description') or ''}")
    out = []
    for e in errores or []:
        if not isinstance(e, dict):
            continue
        cita = _normal_cita(e.get("cita"))
        # (una cita de «de» o «the» siempre está: en latino, 4 letras como poco; en chino, hindi o árabe, 2)
        minimo = 2 if re.search(r"[\u0400-\u04ff\u0600-\u06ff\u0900-\u097f\u3400-\u9fff]", cita) else 4
        if len(cita) >= minimo and cita in texto:
            out.append(f"«{str(e.get('cita')).strip()[:60]}»: {str(e.get('motivo') or '').strip()[:120]}")
    return out


def revisar(conf, idioma, titulo, descripcion, actual, registro=print):
    """Revisa una traducción que ya está en YouTube (la de su doblaje automático, o una anterior). None si está
    bien o si la revisión no sale (no se toca); si tiene errores de verdad (cada uno con el trozo exacto que falla),
    {titulo, descripcion, errores} corregidos. Nunca lanza: un idioma que falla no tumba los demás."""
    _palabras_glosario(conf)
    mal = problema(idioma, {"titulo": actual.get("title"), "descripcion": actual.get("description")}, titulo,
                   descripcion)
    if mal:                                     # (otro idioma, enlaces o capítulos rotos…): traducción nueva
        registro(f"[traducir] {idioma}: la de YouTube no vale ({mal}): la rehago")
        try:
            return dict(_metadatos_uno(conf, titulo, descripcion, idioma, registro), errores=[f"rehecha: {mal}"])
        except ia.FalloIA as ex:
            registro(f"[traducir] {idioma}: no se pudo rehacer ({str(ex)[:80]}): se deja como está")
            return None
    sistema = ("You are a strict reviewer of YouTube title and description translations for a Spanish tech channel "
               "(PS5 scene, Windows, Fire TV, home servers). Compare the Spanish original with the current " +
               NOMBRES.get(idioma, idioma) + " translation. Report ONLY objective errors: wrong meaning, missing or "
               "added content, untranslated Spanish text, a cut-off title, technical names that were translated or "
               "misspelled (keep: " + _glosario(conf) + "), or grammar mistakes a native viewer would notice. "
               "Hashtags must stay EXACTLY as in the Spanish original (never translate them; a Spanish hashtag is NOT "
               "an error). Style, word choice and how catchy the title is are NOT errors. Each error must quote the "
               "exact fragment of the CURRENT translation that is wrong. If there are no real errors, reply "
               "{\"errores\": []}. Otherwise reply with the corrected full translation, keeping every URL, chapter "
               "timestamp and hashtag exactly as in the original, title max 100 characters:" + _limites(idioma) +
               " {\"errores\": [{\"cita\": \"exact wrong fragment of the current translation\", \"motivo\": \"short "
               "reason\"}], \"titulo\": \"...\", \"descripcion\": \"...\"}. Reply only with JSON.")
    contenido = (f"Language: {NOMBRES.get(idioma, idioma)} ({idioma})\n\n<original_titulo>\n{titulo}\n"
                 f"</original_titulo>\n<original_descripcion>\n{descripcion or ''}\n</original_descripcion>\n\n"
                 f"<actual_titulo>\n{actual.get('title') or ''}\n</actual_titulo>\n<actual_descripcion>\n"
                 f"{actual.get('description') or ''}\n</actual_descripcion>")
    largo = {}

    def validar(x):
        if not isinstance((x or {}).get("errores"), list):
            raise ia.FalloIA("sin «errores»")
        if _errores_con_cita(x["errores"], actual):
            try:
                _valida(idioma, x, titulo, descripcion)
            except Larga as ex:                     # (que un modelo menor no lo dé luego por bueno con «[]»)
                largo["x"] = x
                raise Larga(str(ex), parar=True) from None
    try:
        x = ia.pedir(conf, sistema, contenido, validar=validar, max_tokens=12000, registro=registro,
                     modelos=_modelos_titulos(conf))
    except ia.FalloIA as ex:
        if "x" not in largo or ia.sin_claves(conf):
            registro(f"[traducir] {idioma}: no se pudo revisar ({str(ex)[:80]}): se deja como está")
            return None
        try:
            x = dict(_acortar(conf, idioma, largo["x"], titulo, descripcion, registro), errores=largo["x"]["errores"])
        except ia.FalloIA as ex2:
            registro(f"[traducir] {idioma}: no se pudo revisar ({str(ex2)[:80]}): se deja como está")
            return None
    errores = _errores_con_cita(x["errores"], actual)
    if not errores:
        if x["errores"]:
            registro(f"[traducir] {idioma}: el revisor dio {len(x['errores'])} error(es) sin citar un trozo real: "
                     "no cambio nada")
        return None
    registro(f"[traducir] {idioma}: {len(errores)} error(es) en la traducción de YouTube: la corrijo")
    return {"titulo": " ".join(str(x["titulo"]).split()), "descripcion": str(x["descripcion"]).strip(),
            "errores": errores[:5]}


def _norm_es(t):
    """Minúsculas, sin tildes ni puntuación (para comparar una frase con su corrección)."""
    t = unicodedata.normalize("NFD", str(t or "").lower())
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Mn")
    return " ".join(re.sub(r"[^\w\s]", " ", t).split())


def _es_correccion(original, corregida, glosario):
    """¿`corregida` es la misma frase arreglada (ortografía, tildes, nombres técnicos) y no otra (desplazada de id,
    traducida o reescrita)?"""
    if not corregida or not 0.6 <= len(corregida) / max(1, len(original)) <= 1.6:
        return False
    a, b = _norm_es(original), _norm_es(corregida)
    parecido = difflib.SequenceMatcher(None, a, b).ratio()
    if len(original) < 20:                      # (corta: basta un parecido menor, o que traiga un nombre técnico)
        return parecido >= 0.45 or bool((set(b.split()) - set(a.split())) & glosario)
    if parecido < 0.55:
        return False
    largas = [w for w in b.split() if len(w) >= 4]
    if not largas:
        return True
    del_original = set(a.split())
    return sum(1 for w in largas if w in del_original or w in glosario) >= 0.5 * len(largas)


def _puede_partir(conf, err):
    """¿Vale la pena partir una tanda que no salió? No si no queda ningún modelo o Google está saturado."""
    msg = str(err)
    if "ningún modelo disponible" in msg or ia.sin_claves(conf):
        return False
    # (el mensaje junta lo de cada modelo: solo no se parte si TODOS fallaron por saturación o cupo, no por tamaño)
    partes = [p for p in msg.split("; ") if p.strip()]
    if partes and all(any(k in p for k in ("HTTP 503", "cupo del día", "sin respuesta")) for p in partes):
        return False
    agotados = ia.ESTADO.get("agotados", set())
    vivos = list(conf["ia"]["modelos_texto"]) if ia.clave() and not ia.ESTADO["clave_mal"] else []
    if ia.clave_respaldo() and not ia.ESTADO.get("clave_mal_respaldo"):
        vivos += list(conf["ia"].get("modelos_respaldo") or [])
    return any(m not in agotados for m in vivos)


def _salida(fs, factor):
    """Tokens que ocupará la respuesta a una tanda de frases: su texto (`factor`: cuánto crece) y el JSON de cada una."""
    return int(sum(ia.tokens(f["texto"]) * factor + 16 for f in fs)) + 300


def _en_trozos(fs, cabe):
    """La tanda, en trozos que quepan en el respaldo (siempre más pequeños que ella)."""
    n = min(len(fs) - 1, max(1, int(len(fs) * cabe * 0.95)))
    return [fs[k:k + n] for k in range(0, len(fs), n)]


def corregir_espanol(conf, lista, registro=print, resumen=None):
    """La transcripción en español, revisada antes de nada (ortografía, tildes, puntuación, nombres técnicos): es la
    base de los subtítulos en español, de las traducciones y, en YouTube, de su doblaje automático. Devuelve la lista
    con los textos corregidos; lo que no sale bien se queda como estaba (nunca falla). En `resumen` (dict), cuántas
    tandas salieron y cuántas no ("ok", "fallo")."""
    _palabras_glosario(conf)
    sistema = ("You proofread the automatic Spanish (Spain) transcription of a tech YouTube video (PS5 scene, Windows, "
               "Fire TV, home servers). For each line fix ONLY: spelling, accents, punctuation, capitalization and "
               "misheard technical names (correct spellings: " + _glosario(conf) + "). Never change the meaning, never "
               "summarize, merge or split lines, never translate, keep colloquial Spanish as spoken. Reply only with "
               "JSON: {\"frases\": [{\"id\": 1, \"texto\": \"...\"}]} with every id.")
    glosario = {w for g in conf.get("glosario_no_traducir") or [] for w in _norm_es(g).split()} - FUNCION_ES
    tam = int(conf["ia"].get("frases_por_tanda", 65))
    nuevo = {}
    cuenta = resumen if resumen is not None else {}
    cuenta.update(ok=0, fallo=0)

    def tanda(fs):
        ids = {f["id"] for f in fs}
        contenido = "\n".join(f"[{f['id']}] {f['texto']}" for f in fs)

        def validar(o):
            xs = (o or {}).get("frases")
            if not isinstance(xs, list):
                raise ia.FalloIA("sin «frases»")
            vistos = {_id_int(x.get("id")) for x in xs if isinstance(x, dict) and str(x.get("texto") or "").strip()}
            if len(ids & vistos) < 0.8 * len(ids):
                raise ia.FalloIA(f"faltan {len(ids - vistos)} de {len(ids)} frases")
        try:
            o = ia.pedir(conf, sistema, contenido, validar=validar, max_tokens=16000, registro=registro,
                         salida=_salida(fs, 1.1))
        except ia.FalloIA as ex:
            if isinstance(ex, ia.NoCabe) and len(fs) > 1:
                trozos = _en_trozos(fs, ex.cabe)
                registro(f"[español] respaldo: la tanda de {len(fs)} va en {len(trozos)}")
                for t in trozos:
                    tanda(t)
                return
            if len(fs) > 8 and _puede_partir(conf, ex):
                registro(f"[español] la tanda de {len(fs)} no salió ({str(ex)[:80]}); la parto en dos")
                tanda(fs[:len(fs) // 2])
                tanda(fs[len(fs) // 2:])
                return
            registro(f"[español] {len(fs)} frases sin revisar ({str(ex)[:80]})")
            cuenta["fallo"] += 1
            return
        cuenta["ok"] += 1
        orig = {f["id"]: f["texto"] for f in fs}
        for x in o["frases"]:
            i = _id_int(x.get("id")) if isinstance(x, dict) else None
            if i not in orig:
                continue
            t = " ".join(str(x.get("texto") or "").split())
            # Una corrección, no otra frase: parecida en largo y en letras, y sigue siendo español (no traducida)
            if _es_correccion(orig[i], t, glosario):
                nuevo[i] = t
    for k in range(0, len(lista), tam):
        tanda(lista[k:k + tam])
    cambiadas = sum(1 for f in lista if nuevo.get(f["id"], f["texto"]) != f["texto"])
    registro(f"[español] transcripción revisada: {cambiadas} de {len(lista)} frases corregidas")
    return [dict(f, texto=nuevo.get(f["id"], f["texto"])) for f in lista]


def _hashtags(texto):
    return sorted(set(HASHTAG.findall(URL.sub(" ", texto or ""))))


def _capitulos(texto):
    return [m.group(0).strip("() ") for m in CAPITULO.finditer(texto or "")]


def frases(conf, lista, idioma, registro=print):
    """[texto traducido] en el mismo orden que `lista` (las frases de fuente.agrupar), en tandas
    (config.json → ia.frases_por_tanda).
    Cada frase lleva su duración: se pide que, dicha en voz alta, quepa en esos segundos."""
    _palabras_glosario(conf)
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
            vistos = {_id_int(x.get("id")) for x in xs if isinstance(x, dict) and str(x.get("texto") or "").strip()}
            if len(ids - vistos) > max(1, len(ids) // 10):
                raise ia.FalloIA(f"faltan {len(ids - vistos)} de {len(ids)} frases")
            # Que estén de verdad en su idioma (una frase corta como «PS5» puede quedarse igual)
            orig = {f["id"]: f["texto"] for f in fs}
            malas = [x for x in xs if isinstance(x, dict) and _id_int(x.get("id")) in orig
                     and len(re.findall(r"[^\W\d_]", orig[_id_int(x["id"])])) >= 12
                     and not en_su_idioma(idioma, str(x.get("texto") or ""), orig[_id_int(x["id"])])]
            if len(malas) > max(1, len(fs) // 5):
                raise ia.FalloIA(f"{len(malas)} frases sin traducir a {idioma}")
        try:
            o = ia.pedir(conf, sistema, contenido, validar=validar, max_tokens=16000, registro=registro,
                         salida=_salida(fs, 2.0 if idioma in CORTO else 1.3))
        except ia.FalloIA as ex:
            if isinstance(ex, ia.NoCabe) and len(fs) > 1:
                trozos = _en_trozos(fs, ex.cabe)
                registro(f"[traducir] {idioma}: respaldo: la tanda de {len(fs)} va en {len(trozos)}")
                for t in trozos:
                    tanda(t)
                return
            # Una tanda que no sale (cortada, JSON roto…) se parte en dos antes de rendirse; una pequeña que aun así
            # no sale se queda sin traducir (solo esas frases) y el idioma sigue
            if ia.sin_claves(conf):
                raise
            if len(fs) > 8 and _puede_partir(conf, ex):
                registro(f"[traducir] {idioma}: la tanda de {len(fs)} no salió ({str(ex)[:80]}); la parto en dos")
                tanda(fs[:len(fs) // 2])
                tanda(fs[len(fs) // 2:])
                return
            registro(f"[traducir] {idioma}: {len(fs)} frases sin traducir ({str(ex)[:80]})")
            return
        for x in o["frases"]:
            t = " ".join(str((x or {}).get("texto") or "").split()) if isinstance(x, dict) else ""
            if t and _id_int(x.get("id")) is not None:
                out[_id_int(x["id"])] = t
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
