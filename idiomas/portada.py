"""Portadas traducidas (1280×720, < 2 MB): Gemini dice dónde está cada texto de la miniatura y cómo se dice en
cada idioma; el texto en español se borra (inpainting de OpenCV, en CPU) y se pinta el traducido con las fuentes
Noto (rsvg-convert, que da forma de verdad al árabe, al chino y al hindi), del tamaño justo para su caja.

Los modelos de imagen de Google (Nano Banana) no están en el nivel gratis de la API: por eso, además, se deja un
prompts_portadas.txt para rehacer en la app de Gemini la que no quede bien. Con una portada limpia (sin texto),
el resultado es mucho mejor: no hay nada que borrar.
"""
import base64
import html
import os
import re
import subprocess
import tempfile

import cv2
import numpy as np

from . import ia

FUENTES = {"zh-CN": "Noto Sans CJK SC", "ar": "Noto Sans Arabic", "hi": "Noto Sans Devanagari"}
LATINAS = {"en", "pt-BR", "fr", "es"}
DETECTAR = (
    "This is a YouTube thumbnail of a Spanish tech channel. List every block of overlaid Spanish TEXT that should "
    "be translated (big titles, labels, arrows with words). Do NOT include: the channel logo «Cacharrear con Juan», "
    "brand or product logos (PS5, PlayStation, Windows, AtlasOS…), or text that is part of a screenshot. For each "
    "block give: \"caja\": [ymin, xmin, ymax, xmax] normalized 0-1000 tightly around the letters; \"texto_es\"; "
    "\"color_texto\" and \"color_borde\" as #RRGGBB; \"mayusculas\": true/false; \"traducciones\": short punchy "
    "thumbnail text (1-4 words, never longer than the Spanish) for {idiomas}. Keep these terms untranslated: "
    "{glosario}. Reply only with JSON: {{\"bloques\": [...]}}. If there is no text to translate: {{\"bloques\": []}}.")


class FalloPortada(Exception):
    pass


def normalizar(ruta, salida, ancho=1280, alto=720):
    """La miniatura a 1280×720 (las sddefault vienen en 4:3 con bandas: se recorta el centro 16:9)."""
    img = cv2.imread(ruta)
    if img is None:
        raise FalloPortada("no se puede leer la miniatura")
    h, w = img.shape[:2]
    if abs(w / h - ancho / alto) > 0.02:
        nh = int(round(w * alto / ancho))
        if nh <= h:
            y = (h - nh) // 2
            img = img[y:y + nh]
        else:
            nw = int(round(h * ancho / alto))
            x = (w - nw) // 2
            img = img[:, x:x + nw]
    img = cv2.resize(img, (ancho, alto), interpolation=cv2.INTER_AREA if w > ancho else cv2.INTER_CUBIC)
    cv2.imwrite(salida, img, [cv2.IMWRITE_JPEG_QUALITY, 95])
    return salida


def _color(c, defecto):
    return c if isinstance(c, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", c) else defecto


def detectar(conf, ruta, idiomas, registro=print):
    """[{caja (px: x0, y0, x1, y1), texto_es, color, borde, mayusculas, traducciones}] de la miniatura."""
    with open(ruta, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    pregunta = DETECTAR.format(idiomas=", ".join(idiomas), glosario=", ".join(conf.get("glosario_no_traducir") or []))
    contenido = [{"type": "text", "text": pregunta},
                 {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}}]
    W, H = conf["portada"]["ancho"], conf["portada"]["alto"]

    def validar(out):
        bs = (out or {}).get("bloques")
        if not isinstance(bs, list):
            raise ia.FalloIA("sin «bloques»")
        for b in bs:
            if not isinstance(b, dict):
                raise ia.FalloIA("bloque mal formado")
            caja = b.get("caja")
            if not (isinstance(caja, list) and len(caja) == 4 and all(isinstance(x, (int, float)) for x in caja)):
                raise ia.FalloIA("caja mal formada")
            if not all(str(((b.get("traducciones") or {}).get(c)) or "").strip() for c in idiomas):
                raise ia.FalloIA("faltan traducciones de algún bloque")
    out = ia.pedir(conf, "You locate and translate text in images. JSON only.", contenido, validar=validar,
                   vision=True, max_tokens=6000, registro=registro)
    bloques = []
    for b in out["bloques"]:
        y0, x0, y1, x1 = (max(0.0, min(1000.0, float(v))) for v in b["caja"])
        x0, x1 = sorted((x0, x1))
        y0, y1 = sorted((y0, y1))
        caja = (int(x0 * W / 1000), int(y0 * H / 1000), int(x1 * W / 1000), int(y1 * H / 1000))
        if caja[2] - caja[0] < 12 or caja[3] - caja[1] < 8:
            continue
        if (caja[2] - caja[0]) * (caja[3] - caja[1]) > 0.85 * W * H:
            continue                                # (una «caja» que es casi toda la imagen: borraría la portada)
        bloques.append({"caja": caja, "texto_es": str(b.get("texto_es") or ""),
                        "color": _color(b.get("color_texto"), "#FFFFFF"), "borde": _color(b.get("color_borde"), "#000000"),
                        "mayusculas": bool(b.get("mayusculas")),
                        "traducciones": {c: " ".join(str(b["traducciones"][c]).split()) for c in idiomas}})
    registro(f"[portada] {len(bloques)} bloque(s) de texto: " + " | ".join(b["texto_es"][:30] for b in bloques))
    return bloques


def borrar(ruta, bloques, salida, margen=10):
    """La miniatura sin los textos en español: máscara de las cajas (ampliada un 15 % de su alto, para que no
    queden los bordes y el brillo de las letras) e inpainting de Navier-Stokes, que en fondos con degradado deja
    menos manchas que Telea (probado)."""
    img = cv2.imread(ruta)
    mask = np.zeros(img.shape[:2], np.uint8)
    for b in bloques:
        x0, y0, x1, y1 = b["caja"]
        m = max(margen, int(0.15 * (y1 - y0)))
        cv2.rectangle(mask, (max(0, x0 - m), max(0, y0 - m)), (x1 + m, y1 + m), 255, -1)
    if mask.any():
        img = cv2.inpaint(img, mask, 7, cv2.INPAINT_NS)
    cv2.imwrite(salida, img)                        # (PNG: sin perder calidad antes de pintar encima)
    return salida


def _svg_texto(lineas, fuente, tam, rtl, ancho, alto, x, ys, color="#FFFFFF", borde="#000000", trazo=0.0):
    t = "".join(
        f'<text x="{x:.1f}" y="{y:.1f}" font-family="{fuente}, Noto Sans, DejaVu Sans, sans-serif" font-weight="900" '
        f'font-size="{tam:.1f}" text-anchor="middle" fill="{color}" stroke="{borde}" stroke-width="{trazo:.1f}" '
        f'stroke-linejoin="round" paint-order="stroke"{" direction=" + chr(34) + "rtl" + chr(34) if rtl else ""}>'
        f"{html.escape(linea)}</text>" for linea, y in zip(lineas, ys))
    return t


def _rsvg(svg, salida):
    fd, tmp = tempfile.mkstemp(suffix=".svg")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(svg)
    try:
        p = subprocess.run(["rsvg-convert", "-o", salida, tmp], capture_output=True, text=True, timeout=120)
    finally:
        os.remove(tmp)
    if p.returncode or not os.path.exists(salida):
        raise FalloPortada("rsvg-convert falló: " + (p.stderr or "")[-160:])
    return salida


_MEDIDAS = {}


def medir(linea, fuente, rtl):
    """(ancho, ascenso, descenso) de la tinta de la línea con font-size 100, medidos pintándola de verdad."""
    k = (linea, fuente, rtl)
    if k not in _MEDIDAS:
        W, H, base = 6000, 400, 260
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}">'
               + _svg_texto([linea], fuente, 100, rtl, W, H, W / 2, [base]) + "</svg>")
        fd, png = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            _rsvg(svg, png)
            a = cv2.imread(png, cv2.IMREAD_UNCHANGED)
        finally:
            os.remove(png)
        alfa = a[..., 3] if a is not None and a.ndim == 3 and a.shape[2] == 4 else None
        if alfa is None or not alfa.any():
            _MEDIDAS[k] = (len(linea) * 55.0, 72.0, 20.0)
        else:
            ys, xs = np.nonzero(alfa > 40)
            _MEDIDAS[k] = (float(xs.max() - xs.min() + 1), float(base - ys.min()), float(ys.max() - base + 1))
    return _MEDIDAS[k]


def _opciones(texto, idioma):
    """Maneras de repartir el texto: en una línea o en dos (por palabras; en chino, por caracteres)."""
    yield [texto]
    cjk = len(re.findall(r"[\u4e00-\u9fff]", texto))
    if idioma == "zh-CN" and cjk >= 4 and cjk >= len(texto.replace(" ", "")) / 2:
        # En chino se parte por caracteres (cerca de la mitad, mejor en un espacio si lo hay)
        m = len(texto) // 2
        esp = [i for i, ch in enumerate(texto) if ch == " " and abs(i - m) <= 2]

        def parte_palabra(i):                       # «PS5», «GoldHEN», «4K»: nunca se cortan por la mitad
            return 0 < i < len(texto) and re.match(r"[A-Za-z0-9]", texto[i - 1]) and re.match(r"[A-Za-z0-9]", texto[i])
        sitios = sorted((i for i in range(1, len(texto)) if not parte_palabra(i)), key=lambda i: abs(i - m))
        k = esp[0] if esp else (sitios[0] if sitios else m)
        yield [texto[:k].strip(), texto[k:].strip()]
        return
    pal = texto.split()
    if len(pal) >= 2:
        mejor = min(range(1, len(pal)), key=lambda i: abs(len(" ".join(pal[:i])) - len(" ".join(pal[i:]))))
        yield [" ".join(pal[:mejor]), " ".join(pal[mejor:])]


def colocar(texto, idioma, caja, rtl=False):
    """(líneas, tamaño, x, [y de la línea base]) para que el texto llene su caja sin salirse."""
    fuente = FUENTES.get(idioma, "Noto Sans")
    x0, y0, x1, y1 = caja
    bw, bh = x1 - x0, y1 - y0
    mejor = None
    for lineas in _opciones(texto, idioma):
        ms = [medir(li, fuente, rtl) for li in lineas]
        alto_linea = max(a + d for _, a, d in ms)
        # (+14: el borde, de un 14 % del tamaño, asoma 7 por cada lado)
        tam = 100 * min(bw * 0.94 / (max(w for w, _, _ in ms) + 14),
                        bh * 0.92 / ((alto_linea + 14) * (1 + 1.12 * (len(lineas) - 1))))   # (n líneas: 1 + 1,12·(n-1))
        if not mejor or tam > mejor[1] * 1.08:     # dos líneas solo si de verdad ganan tamaño
            mejor = (lineas, tam, ms)
    lineas, tam, ms = mejor
    esc = tam / 100
    alto_linea = max(a + d for _, a, d in ms) * esc
    salto = alto_linea * 1.12
    total = alto_linea + salto * (len(lineas) - 1)
    arriba = y0 + (bh - total) / 2
    ys = [arriba + k * salto + ms[k][1] * esc for k in range(len(lineas))]
    return lineas, tam, (x0 + x1) / 2, ys


def pintar(base, bloques, idioma, rtl, salida, ancho=1280, alto=720, max_bytes=2_000_000):
    """La portada en `idioma` (JPG < max_bytes)."""
    with open(base, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    tipo = "image/png" if base.lower().endswith(".png") else "image/jpeg"
    partes = [f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
              f'width="{ancho}" height="{alto}"><image width="{ancho}" height="{alto}" '
              f'xlink:href="data:{tipo};base64,{b64}"/>']
    fuente = FUENTES.get(idioma, "Noto Sans")
    for b in bloques:
        texto = b["traducciones"].get(idioma) or ""
        if b.get("mayusculas") and idioma in LATINAS:
            texto = texto.upper()
        if not texto:
            continue
        lineas, tam, x, ys = colocar(texto, idioma, b["caja"], rtl)
        partes.append(_svg_texto(lineas, fuente, tam, rtl, ancho, alto, x, ys, b["color"], b["borde"],
                                 max(2.0, tam * 0.14)))
    partes.append("</svg>")
    png = salida + ".png"
    _rsvg("".join(partes), png)
    img = cv2.imread(png)
    os.remove(png)
    for calidad in (92, 85, 78, 70):
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, calidad])
        if ok and len(buf) < max_bytes:
            with open(salida, "wb") as f:
                f.write(buf.tobytes())
            return salida
    raise FalloPortada("la portada no baja de 2 MB")


def prompts(bloques, idiomas, nombres):
    """Texto para rehacer cada portada en la app de Gemini (pegando la miniatura original)."""
    out = []
    for c in idiomas:
        cambios = "; ".join(f"«{b['texto_es']}» → «{b['traducciones'][c]}»" for b in bloques)
        out.append(f"== {nombres.get(c, c)} ({c}) ==\nMantén exactamente la misma composición, personas, fondo, colores "
                   f"y estilo de letra de esta miniatura de YouTube y cambia únicamente el texto en español por este "
                   f"en {nombres.get(c, c)}: {cambios}. Mismo tamaño y posición del texto, 1280×720.\n")
    return "\n".join(out)
