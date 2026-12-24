"""Generación automática de capítulos de YouTube en español a partir de la transcripción."""
import re

from . import ia

BLOQUE_S = 35
MAX_CHARS_TRANSCRIPCION = 18000
MAX_TITULO = 65
MIN_CAPITULOS = 3
MAX_CAPITULOS = 12

_RE_LINEA_CAP = re.compile(
    r"^\s*(?:[-*•]\s*|\d+\.\s*)?\*{0,2}\[?\(?((?:\d{1,2}:)?\d{1,2}:\d{2})\)?\]?\*{0,2}\s*(?:[-–—:|]\s*)?(.*)$"
)
_RE_INICIO_CERO = re.compile(r"^\s*(?:\(?\[?0?0:00(?::00)?\]?\)?)(?:\s|[-–—:|]|$)")
_RE_MARCA_INICIO = re.compile(r"^\s*(?:\(?\[?((?:\d{1,2}:)?\d{1,2}:\d{2})\]?\)?)(?:\s|[-–—:|]|$)")


def _a_segundos(marca):
    """Convierte 'MM:SS' o 'H:MM:SS' en segundos, o None si los campos no son válidos."""
    partes = str(marca or "").strip().split(":")
    try:
        nums = [int(p) for p in partes]
    except ValueError:
        return None
    if len(nums) == 2:
        m, s = nums
        if m < 0 or not (0 <= s < 60):
            return None
        return m * 60 + s
    if len(nums) == 3:
        h, m, s = nums
        if h < 0 or not (0 <= m < 60) or not (0 <= s < 60):
            return None
        return h * 3600 + m * 60 + s
    return None


def _formatear_marca(segundos, con_horas):
    segundos = max(0, int(segundos))
    if con_horas:
        h, rem = divmod(segundos, 3600)
        m, s = divmod(rem, 60)
        return f"{h}:{m:02d}:{s:02d}"
    m, s = divmod(segundos, 60)
    return f"{m:02d}:{s:02d}"


def tiene_capitulos(descripcion):
    """True si la descripción ya tiene un bloque de capítulos de YouTube (0:00/00:00/0:00:00 y >= 3 marcas)."""
    if not descripcion:
        return False
    con_cero, total = False, 0
    for linea in str(descripcion).splitlines():
        m = _RE_MARCA_INICIO.match(linea)
        if not m:
            continue
        seg = _a_segundos(m.group(1))
        if seg is None:
            continue
        total += 1
        if seg == 0 and _RE_INICIO_CERO.match(linea):
            con_cero = True
    return con_cero and total >= 3


def _normalizar_segmento(seg):
    if isinstance(seg, dict):
        ini = float(seg.get("ini") or 0.0)
        texto = str(seg.get("texto") or "").strip()
    elif isinstance(seg, (tuple, list)) and len(seg) >= 3:
        ini = float(seg[0] or 0.0)
        texto = str(seg[2] or "").strip()
    else:
        return None
    if not texto:
        return None
    return max(0.0, ini), " ".join(texto.split())


def compactar_transcripcion(segmentos, max_chars=MAX_CHARS_TRANSCRIPCION, bloque_s=BLOQUE_S):
    """Agrupa segmentos en bloques `[MM:SS] texto` (o `[H:MM:SS]` si >= 1 h).
    Si supera `max_chars`, muestrea uniformemente a lo largo de TODO el vídeo."""
    norm = [x for s in (segmentos or []) if (x := _normalizar_segmento(s)) is not None]
    if not norm:
        return ""
    con_horas = max(ini for ini, _ in norm) >= 3600
    bloques = []
    ini_bloque, trozos = norm[0][0], [norm[0][1]]
    for ini, texto in norm[1:]:
        if ini - ini_bloque >= bloque_s:
            bloques.append((ini_bloque, " ".join(trozos)))
            ini_bloque, trozos = ini, [texto]
        else:
            trozos.append(texto)
    bloques.append((ini_bloque, " ".join(trozos)))
    lineas = [f"[{_formatear_marca(ini, con_horas)}] {txt}" for ini, txt in bloques]
    entero = "\n".join(lineas)
    if len(entero) <= max_chars or len(lineas) <= 2:
        return entero[:max_chars] if len(entero) > max_chars else entero

    def elegir(k):
        if k >= len(lineas):
            return list(lineas)
        if k <= 1:
            return [lineas[0]]
        idxs = sorted({round(i * (len(lineas) - 1) / (k - 1)) for i in range(k)})
        return [lineas[i] for i in idxs]

    # Búsqueda binaria del mayor número de bloques distribuidos uniformemente que cabe en max_chars
    lo, hi, mejor = 2, len(lineas), "\n".join([lineas[0], lineas[-1]])
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = "\n".join(elegir(mid))
        if len(cand) <= max_chars:
            mejor = cand
            lo = mid + 1
        else:
            hi = mid - 1
    if len(mejor) > max_chars:
        mitad = max(1, (max_chars - 3) // 2)
        return lineas[0][:mitad] + "\n…\n" + lineas[-1][:max_chars - mitad - 3]
    return mejor


def _limpiar_titulo(t):
    t = " ".join(str(t or "").split())
    t = re.sub(r"^[-–—:|•*\"'«»\s]+", "", t)
    t = re.sub(r"[\"'«»*_\s]+$", "", t)
    t = t.replace("**", "").replace("__", "").strip()
    if len(t) > MAX_TITULO:
        corte = t[:MAX_TITULO].rsplit(" ", 1)[0]
        t = (corte if len(corte) >= MAX_TITULO // 2 else t[:MAX_TITULO]).rstrip(" ,.;:-–—")
    return t.strip()


def validar_capitulos(texto_ia, duracion_seg):
    """Parsea y valida capítulos según las reglas de YouTube.
    Devuelve lista de `(segundos, titulo)` o `[]` si no supera validación."""
    if not texto_ia:
        return []
    dur = int(duracion_seg or 0)
    tope = max(dur - 5, 1) if dur > 0 else None
    crudos = []
    for linea in str(texto_ia).splitlines():
        m = _RE_LINEA_CAP.match(linea)
        if not m:
            continue
        seg = _a_segundos(m.group(1))
        if seg is None or seg < 0:
            continue
        if tope is not None and seg >= tope:
            continue
        titulo = _limpiar_titulo(m.group(2))
        if not titulo:
            continue
        crudos.append((seg, titulo))
    if not crudos:
        return []
    crudos.sort(key=lambda x: x[0])
    primero_seg, primero_tit = crudos[0]
    if 1 <= primero_seg <= 15:
        crudos[0] = (0, primero_tit)
    elif primero_seg > 15:
        return []
    validos = [crudos[0]]
    for seg, titulo in crudos[1:]:
        if seg - validos[-1][0] >= 10:
            validos.append((seg, titulo))
            if len(validos) >= MAX_CAPITULOS:
                break
    return validos if len(validos) >= MIN_CAPITULOS else []


def formatear_capitulos(capitulos, duracion_seg=0):
    """Formatea `[(segundos, titulo)]` como bloque de capítulos de YouTube."""
    if not capitulos:
        return ""
    con_horas = int(duracion_seg or 0) >= 3600 or any(seg >= 3600 for seg, _ in capitulos)
    return "\n".join(f"{_formatear_marca(seg, con_horas)} {titulo}" for seg, titulo in capitulos)


def _extraer_texto_respuesta(out):
    val = (out or {}).get("capitulos") if isinstance(out, dict) else None
    if isinstance(val, list):
        return "\n".join(str(x) for x in val if str(x).strip())
    return str(val or "")


def generar_capitulos(conf, segmentos, duracion_seg, titulo="", descripcion="", registro=print, oculto=False):
    """Genera capítulos en español con la IA configurada (Gemini → Groq).
    Devuelve el bloque formateado o `""` si no aplica, falla o no supera validación."""
    dur = int(duracion_seg or 0)
    if not segmentos or dur < 120 or tiene_capitulos(descripcion):
        return ""
    if not isinstance(conf, dict) or not conf.get("ia") or ia.sin_claves(conf):
        return ""
    transcripcion = compactar_transcripcion(segmentos)
    if not transcripcion:
        return ""
    sistema = (
        "Eres un editor de YouTube para un canal de tecnología en español. "
        "A partir de la transcripción con marcas de tiempo, crea entre 4 y 10 capítulos claros y útiles "
        "(más en vídeos largos, menos en cortos). Reglas estrictas: "
        "empieza SIEMPRE en 00:00 (o 0:00:00 si el vídeo dura 1 hora o más); "
        "usa únicamente marcas reales que estén en la transcripción y en orden ascendente (mínimo 10 s entre capítulos); "
        "no inventes secciones ni timestamps; títulos concisos y naturales en español (máximo 65 caracteres, sin emojis ni viñetas). "
        'Responde únicamente con JSON: {"capitulos": "00:00 Título\\n01:30 Siguiente tema\\n..."}'
    )
    contenido = (
        (f"<titulo>\n{titulo}\n</titulo>\n\n" if titulo else "")
        + f"<duracion_segundos>{dur}</duracion_segundos>\n\n"
        + f"<transcripcion>\n{transcripcion}\n</transcripcion>"
    )
    resultado = {}

    def validar(out):
        caps = validar_capitulos(_extraer_texto_respuesta(out), dur)
        if not caps:
            raise ia.FalloIA("capítulos inválidos")
        resultado["caps"] = caps

    reg_ia = (lambda *_: None) if oculto else registro
    try:
        ia.pedir(conf, sistema, contenido, validar=validar, max_tokens=2000, registro=reg_ia)
    except Exception:  # noqa: BLE001 (nunca rompe el procesado principal)
        return ""
    return formatear_capitulos(resultado.get("caps") or [], dur)
