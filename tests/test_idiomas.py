"""Pruebas sin red (la red se simula). Las de ffmpeg y rsvg-convert son de verdad si están instalados."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from idiomas import doblar, entregar, fuente, ia, portada, principal, red, traducir, youtube  # noqa: E402

CONF = principal.cargar_conf()
HAY_FFMPEG = bool(shutil.which("ffmpeg"))
HAY_RSVG = bool(shutil.which("rsvg-convert"))


def resp(status=200, cuerpo=b"", cabeceras=None):
    if not isinstance(cuerpo, (bytes, bytearray)):
        cuerpo = json.dumps(cuerpo).encode()
    return red.Resp(status, cuerpo, "", "" if 200 <= status < 300 else f"HTTP {status}", cabeceras or {})


def gemini(contenido):
    return resp(200, {"choices": [{"message": {"content": json.dumps(contenido, ensure_ascii=False)}}]})


class ConRed(unittest.TestCase):
    def setUp(self):
        self.rutas, self.pedidos = {}, []

        def falso(url, cab, datos, metodo):
            self.pedidos.append((url, datos))
            for patron, r in self.rutas.items():
                if patron in url:
                    return r(url, cab, datos, metodo) if callable(r) else r
            return resp(0)
        red.FALSO = falso
        ia.reiniciar()
        self.sleep = mock.patch("time.sleep", lambda s: None)
        self.sleep.start()
        self.env = mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AQ.prueba"})
        self.env.start()

    def tearDown(self):
        red.FALSO = None
        self.sleep.stop()
        self.env.stop()


def video(**kw):
    v = {"id": "abcdefghijk", "titulo": "Truco PS5", "descripcion": "", "canal": CONF["canal_id"],
         "privacidad": "public", "emision": "none", "segundos": 600, "directo": False, "publicado": "2026-12-20T10:00:00Z"}
    v.update(kw)
    return v


class TestFiltros(unittest.TestCase):
    def test_solo_videos_publicos_largos_del_canal(self):
        self.assertEqual(youtube.motivo_no_vale(video(), CONF), "")
        self.assertIn("público", youtube.motivo_no_vale(video(privacidad="unlisted"), CONF))
        self.assertIn("Cacharrear", youtube.motivo_no_vale(video(canal="UCotro"), CONF))
        self.assertIn("Short", youtube.motivo_no_vale(video(segundos=58), CONF))
        self.assertIn("directo", youtube.motivo_no_vale(video(segundos=3 * 3600, directo=True), CONF))
        self.assertIn("estreno", youtube.motivo_no_vale(video(emision="upcoming"), CONF))
        self.assertIn("a mano", youtube.motivo_no_vale(video(segundos=3000), CONF))
        self.assertEqual(youtube.motivo_no_vale(video(segundos=3000), CONF, a_mano=True), "")

    def test_id_de_un_enlace(self):
        for t in ("https://youtu.be/v583zxT0Kfs", "https://www.youtube.com/watch?v=v583zxT0Kfs&t=3", "v583zxT0Kfs"):
            self.assertEqual(youtube.id_de(t), "v583zxT0Kfs")
        self.assertEqual(youtube.id_de("hola; rm -rf /"), "")


class TestFrasesYSrt(unittest.TestCase):
    def test_agrupar_en_frases_naturales(self):
        segs = [(0.0, 1.5, "Hola a todos,"), (1.6, 3.0, "hoy vamos a ver"), (3.1, 4.0, "el exploit."),
                (4.1, 5.0, "Lo primero"), (6.5, 8.0, "es la consola"), (8.1, 20.0, "y una frase muy larga")]
        fs = fuente.agrupar(segs)
        self.assertEqual([f["texto"] for f in fs], ["Hola a todos, hoy vamos a ver el exploit.", "Lo primero",
                                                   "es la consola", "y una frase muy larga"])
        self.assertEqual([f["id"] for f in fs], [1, 2, 3, 4])

    def test_srt_valido(self):
        fs = [{"id": 1, "ini": 0.0, "fin": 2.5, "texto": "a"}, {"id": 2, "ini": 2.0, "fin": 3999.9996, "texto": "b"}]
        s = traducir.srt(fs, ["Bonjour", ""])
        # (la que no tiene traducción va en español)
        self.assertEqual(s, "1\n00:00:00,000 --> 00:00:01,990\nBonjour\n\n2\n00:00:02,000 --> 01:06:40,000\nb\n")
        pegadas = [{"id": 1, "ini": 0.0, "fin": 0.1, "texto": "a"}, {"id": 2, "ini": 0.15, "fin": 1.0, "texto": "b"}]
        self.assertIn("00:00:00,000 --> 00:00:00,140", traducir.srt(pegadas, ["x", "y"]))   # nunca se pisan
        self.assertEqual(traducir._t(1.9996), "00:00:02,000")
        self.assertEqual(traducir._t(3723.5), "01:02:03,500")

    def test_la_pista_de_whisper_no_cuela(self):
        p = fuente.pista_whisper(CONF["glosario_no_traducir"])
        self.assertTrue(fuente._es_la_pista("PS5, PS4, FPKG, PKG, GoldHEN.", p))
        self.assertTrue(fuente._es_la_pista("PS5, PS4.", p, sin_voz=0.9))      # corta, pero Whisper no oye voz
        self.assertFalse(fuente._es_la_pista("PS5, PS4.", p))
        self.assertFalse(fuente._es_la_pista("Instala el PKG desde el menú", p))
        self.assertFalse(fuente._es_la_pista("PS5 Jailbreak con GoldHEN", p))  # frase de verdad: se queda

    def test_limpiar_quita_solapes_y_restos(self):
        segs = [(5.0, 6.0, "b"), (0.0, 2.0, "a"), (1.5, 3.0, "a2"), (7.0, 7.03, "x")]
        out = fuente.limpiar(segs)
        self.assertEqual([t for _, _, t in out], ["a", "a2", "b"])
        self.assertTrue(all(out[k][1] <= out[k + 1][0] for k in range(len(out) - 1)))

    def test_srt_fin_siempre_despues_de_inicio(self):
        fs = [{"ini": 1.0, "fin": 1.0, "texto": "hola"}, {"ini": 1.02, "fin": 2.0, "texto": "adiós"}]
        bloques = traducir.srt(fs, ["hello", None]).strip().split("\n\n")
        self.assertIn("adiós", bloques[1])                    # la que no salió va en español
        def seg(t):
            h, m, x = t.strip().replace(",", ".").split(":")
            return int(h) * 3600 + int(m) * 60 + float(x)
        for b in bloques:
            ini, fin = (seg(t) for t in b.splitlines()[1].split("-->"))
            self.assertGreater(fin, ini)


class TestGemini(ConRed):
    def test_429_del_minuto_espera_y_del_dia_salta(self):
        esperas, llamadas = [], []

        def g(url, cab, datos, metodo):
            m = json.loads(datos)["model"]
            llamadas.append(m)
            if m == "gemini-3.5-flash-lite":
                return resp(429, {"error": {"message": "GenerateRequestsPerDayPerProjectPerModel"}})
            if m == "gemini-3.1-flash-lite" and llamadas.count(m) == 1:
                return resp(429, {"error": "minuto"}, {"Retry-After": "33"})
            return gemini({"ok": 1})
        self.rutas["generativelanguage"] = g
        with mock.patch("time.sleep", esperas.append):
            self.assertEqual(ia.pedir(CONF, "s", "c"), {"ok": 1})
        self.assertEqual(llamadas, ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.1-flash-lite"])
        self.assertIn(33.0, esperas)
        self.assertIn("gemini-3.5-flash-lite", ia.ESTADO["agotados"])

    def test_503_pasa_al_siguiente_y_clave_mal_para(self):
        self.rutas["generativelanguage"] = lambda u, c, d, m: (resp(503) if "3.5" in json.loads(d)["model"]
                                                              else gemini({"ok": 2}))
        self.assertEqual(ia.pedir(CONF, "s", "c"), {"ok": 2})
        ia.reiniciar()
        self.rutas["generativelanguage"] = resp(401)
        with self.assertRaises(ia.FalloIA):
            ia.pedir(CONF, "s", "c")
        self.assertEqual(len(self.pedidos), 3)                   # (2 de antes + 1: no prueba los demás)

    def test_metadatos_con_enlaces_y_capitulos(self):
        desc = "Descarga: https://github.com/x/y\n00:00 Intro\n01:30 Instalar\n#PS5"
        llamadas = []

        def g(u, c, d, m):
            texto = json.loads(d)["messages"][1]["content"]
            llamadas.append(texto)
            idioma = __import__("re").search(r"\(([\w-]+)\)\n", texto).group(1)
            if len(llamadas) == 1:
                return gemini({"titulo": "T", "descripcion": "sin enlaces"})
            if idioma == "zh-CN":                               # el enlace con su punto chino pegado vale
                return gemini({"titulo": "标题", "descripcion": "下载：https://github.com/x/y。\n00:00 简介\n01:30 安装"})
            if idioma == "hi":                                  # más de 5000 bytes: no vale (cada letra, 3 bytes)
                return gemini({"titulo": "शीर्षक", "descripcion": "https://github.com/x/y 00:00 01:30 " + "क" * 1700})
            return gemini({"titulo": f"Titre {idioma}", "descripcion": "Download: https://github.com/x/y\n00:00 Intro\n"
                                                                     "01:30 Install\n#PS5"})
        self.rutas["generativelanguage"] = g
        out = traducir.metadatos(CONF, "Truco PS5", desc, list(CONF["idiomas"]), lambda *_: None)
        self.assertEqual(out["en"]["titulo"], "Titre en")
        self.assertEqual(out["zh-CN"]["titulo"], "标题")
        self.assertNotIn("hi", out)                             # ese idioma se queda fuera; los demás siguen
        self.assertEqual(traducir._urls("(https://t.me/x) y https://a.b/c."), {"https://t.me/x", "https://a.b/c"})

    def test_frases_por_tandas(self):
        fs = [{"id": k, "ini": k * 3.0, "fin": k * 3.0 + 2.5, "texto": f"frase {k}"} for k in range(1, 91)]
        tandas = []

        def g(url, cab, datos, metodo):
            texto = json.loads(datos)["messages"][1]["content"]
            ids = [int(x.split("]")[0]) for x in texto.split("[")[1:]]
            tandas.append(len(ids))
            return gemini({"frases": [{"id": i, "texto": f"phrase {i}"} for i in ids if i != 50]})
        self.rutas["generativelanguage"] = g
        out = traducir.frases(CONF, fs, "fr", lambda *_: None)
        self.assertEqual(tandas, [65, 25])
        self.assertEqual(out[0], "phrase 1")
        self.assertIsNone(out[49])                              # la que faltó: None (el .srt la pone en español)

    def test_tanda_que_falla_se_parte_en_dos(self):
        fs = [{"id": k, "ini": k * 3.0, "fin": k * 3.0 + 2.5, "texto": f"frase {k}"} for k in range(1, 41)]
        tandas = []

        def g(url, cab, datos, metodo):
            texto = json.loads(datos)["messages"][1]["content"]
            ids = [int(x.split("]")[0]) for x in texto.split("[")[1:]]
            tandas.append(len(ids))
            if len(ids) > 20:
                return gemini({"nada": 1})                      # la tanda grande no sale bien
            return gemini({"frases": [{"id": i, "texto": f"p{i}"} for i in ids]})
        self.rutas["generativelanguage"] = g
        out = traducir.frases(CONF, fs, "fr", lambda *_: None)
        self.assertEqual(out[39], "p40")
        self.assertIn(20, tandas)
        self.assertNotIn(None, out)


class TestFuente(unittest.TestCase):
    def test_sin_proxy_falla_cerrado(self):
        with mock.patch.dict(os.environ, {"YT_PROXY": ""}), mock.patch("shutil.which", lambda x: "/bin/yt-dlp"):
            with self.assertRaises(fuente.FalloFuente):
                fuente.bajar_audio("abcdefghijk", tempfile.mkdtemp())


@unittest.skipUnless(HAY_FFMPEG, "sin ffmpeg")
class TestDoblaje(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

        def tts(texto, voz, ruta):                          # una «voz» de 0,25 s por palabra
            dur = 0.25 * len(texto.split())
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            f"anullsrc=r=24000:cl=mono:d=0.3", "-f", "lavfi", "-i",
                            f"sine=frequency=300:sample_rate=24000:duration={dur}", "-filter_complex",
                            "[0][1]concat=n=2:v=0:a=1", ruta], check=True)
        doblar.TTS = tts

    def tearDown(self):
        doblar.TTS = None
        shutil.rmtree(self.d, ignore_errors=True)

    def test_fondo_solo_en_pausas_largas(self):
        fs = [(0.5, 2.0), (2.3, 4.0), (7.0, 9.0)]
        g = doblar.envolvente_fondo(fs, 10 * 1000, 1000)
        self.assertEqual(g[1000], 0.0)                          # habla Juan
        self.assertEqual(g[2150], 0.0)                          # pausa corta (0,3 s): nada
        self.assertAlmostEqual(float(g[5500]), 0.85)             # pausa de 3 s: el sonido original
        self.assertLess(float(g[4001]), 0.1)                     # con rampa

    def test_fondo_sin_voz_en_espanol(self):
        g = doblar.envolvente_fondo([], 10 * 1000, 1000)        # vídeo sin nada de voz: suena todo el original
        self.assertAlmostEqual(float(g[5000]), 0.85)
        self.assertEqual(doblar.unir([(3, 4), (1, 2), (1.5, 3.5)]), [[1.0, 4.0]])

    def test_el_doblaje_retrasado_no_deja_sonar_el_original(self):
        # Juan calla de 3 a 6 s, pero el doblaje de la 1.ª frase (larga) suena hasta las 5,3: ahí no va el original
        orig = np.full(24000 * 10, 0.3, np.float32)
        clip = os.path.join(self.d, "c.mp3")
        doblar.TTS("a " * 20, "x", clip)                     # 5,3 s de «voz»
        conf = dict(CONF["audio"], atempo_max=1.0)
        fs = [{"ini": 0.0, "fin": 3.0}, {"ini": 6.0, "fin": 8.0}]
        voz, avisos = doblar.mezclar(fs, [clip, None], orig, 24000, conf, lambda *_: None)
        self.assertLess(abs(float(voz[int(5.0 * 24000)])), 0.31)   # solo doblaje (tono), sin sumar el 0,3 de fondo
        self.assertEqual(avisos, [])

    def test_la_voz_que_no_responde_corta_pronto(self):
        llamadas = []
        doblar.TTS = lambda t, v, r: llamadas.append(t) or (_ for _ in ()).throw(RuntimeError("403"))
        with mock.patch("time.sleep", lambda s: None):
            with self.assertRaises(doblar.FalloDoblaje) as cm:
                doblar.sintetizar(["hola"] * 200, "x", self.d, simultaneas=1, registro=lambda *_: None)
        self.assertLess(len(llamadas), 3 * 20)                  # no 600 intentos

    def test_corta_por_fallos_seguidos_aunque_alguna_saliera_bien(self):
        llamadas, buenas = [], 3

        def tts(t, v, r):
            llamadas.append(t)
            if len(llamadas) <= buenas:                         # las 3 primeras bien; luego bloquean la IP
                with open(r, "wb") as f:
                    f.write(b"x" * 500)
                return
            raise RuntimeError("403")
        doblar.TTS = tts
        with mock.patch("time.sleep", lambda s: None):
            with self.assertRaises(doblar.FalloDoblaje):
                doblar.sintetizar(["hola"] * 1000, "x", self.d, simultaneas=1, registro=lambda *_: None, corte=15)
        self.assertLess(len(llamadas), buenas + 3 * 16)          # corta a las 15 seguidas, no a las 1000

    def test_corta_al_pasar_del_cinco_por_ciento(self):
        n = [0]

        def tts(t, v, r):                                        # una de cada dos falla: nunca 15 seguidas
            n[0] += 1
            if n[0] % 6 < 3:
                raise RuntimeError("x")
            with open(r, "wb") as f:
                f.write(b"x" * 500)
        doblar.TTS = tts
        with mock.patch("time.sleep", lambda s: None):
            with self.assertRaises(doblar.FalloDoblaje):
                doblar.sintetizar(["hola"] * 1000, "x", self.d, simultaneas=1, registro=lambda *_: None)
        self.assertLess(n[0], 400)

    def test_doblaje_real_coloca_acelera_y_exporta(self):
        orig = os.path.join(self.d, "orig.wav")
        doblar.escribir_wav(orig, 0.3 * np.sin(np.arange(24000 * 12) * 2 * np.pi * 1000 / 24000), 24000)
        fs = [{"id": 1, "ini": 1.0, "fin": 3.0}, {"id": 2, "ini": 3.5, "fin": 5.0}, {"id": 3, "ini": 5.5, "fin": 7.0}]
        textos = ["una dos tres cuatro", "una frase demasiado larga para caber en su hueco de verdad", "fin"]
        logs = []
        salida = os.path.join(self.d, "audio_fr.m4a")
        _, avisos = doblar.doblar(fs, textos, "fr-FR-HenriNeural", orig, os.path.join(self.d, "voz"), CONF["audio"],
                                  salida, logs.append)
        self.assertEqual(avisos, [])
        p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=sample_rate,codec_name",
                            "-of", "json", salida], capture_output=True, text=True)
        info = json.loads(p.stdout)
        self.assertAlmostEqual(float(info["format"]["duration"]), 12.0, delta=0.15)
        self.assertEqual((info["streams"][0]["codec_name"], info["streams"][0]["sample_rate"]), ("aac", "48000"))
        self.assertIn("1 aceleradas", logs[-1])
        self.assertNotIn("retraso máximo 0.0", logs[-1])       # la 3.ª espera a que acabe la 2.ª
        # Mezcla: el tono de 1 kHz del original (la «voz» en español) no suena donde habla el doblaje
        original, tasa = doblar.leer_wav(orig)
        clips = doblar.sintetizar(textos, "x", os.path.join(self.d, "v2"))
        mezcla, _ = doblar.mezclar(fs, clips, original, tasa, CONF["audio"])
        trozo = mezcla[int(1.4 * tasa):int(1.9 * tasa)]
        espectro = np.abs(np.fft.rfft(trozo))
        f = np.fft.rfftfreq(len(trozo), 1 / tasa)
        self.assertGreater(espectro[np.argmin(abs(f - 300))], 50 * espectro[np.argmin(abs(f - 1000))])
        pausa = mezcla[int(9.5 * tasa):int(11.5 * tasa)]       # pausa larga al final: suena el original
        self.assertGreater(np.abs(pausa).max(), 0.2)

    def test_si_falla_la_voz_en_muchas_frases_avisa(self):
        doblar.TTS = lambda t, v, r: (_ for _ in ()).throw(RuntimeError("sin red"))
        with self.assertRaises(doblar.FalloDoblaje):
            doblar.sintetizar(["a"] * 10, "x", self.d, registro=lambda *_: None)


@unittest.skipUnless(HAY_RSVG and HAY_FFMPEG, "sin rsvg-convert")
class TestPortadas(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        img = np.zeros((720, 1280, 3), np.uint8)
        img[:] = (40, 90, 160)
        import cv2
        cv2.putText(img, "INSTALA YA", (300, 200), cv2.FONT_HERSHEY_SIMPLEX, 4, (0, 255, 255), 12)
        self.base = os.path.join(self.d, "base.jpg")
        cv2.imwrite(self.base, img)
        self.bloques = [{"caja": (280, 90, 1000, 230), "texto_es": "INSTALA YA", "color": "#FFFF00", "borde": "#000000",
                         "mayusculas": True, "traducciones": {"fr": "Installe-le", "zh-CN": "立即安装", "ar": "ثبّته الآن",
                                                             "hi": "अभी इंस्टॉल करें", "en": "Install now",
                                                             "pt-BR": "Instale já"}}]

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def _hay_fuente(self, f):
        p = subprocess.run(["fc-list", ":", "family"], capture_output=True, text=True)
        return f in p.stdout

    def test_borrar_y_pintar_en_varios_idiomas(self):
        import cv2
        limpia = portada.borrar(self.base, self.bloques, os.path.join(self.d, "limpia.jpg"))
        a = cv2.imread(limpia)
        self.assertLess(np.abs(a[150, 640].astype(int) - [40, 90, 160]).max(), 60)   # sin las letras amarillas
        idiomas = ["fr", "en"] + [c for c in ("zh-CN", "ar", "hi") if self._hay_fuente(portada.FUENTES[c])]
        for c in idiomas:
            sal = portada.pintar(limpia, self.bloques, c, c == "ar", os.path.join(self.d, f"portada_{c}.jpg"))
            img = cv2.imread(sal)
            self.assertEqual(img.shape[:2], (720, 1280))
            self.assertLess(os.path.getsize(sal), 2_000_000)
            caja = img[90:230, 280:1000].astype(int)
            amarillo = ((caja[..., 2] > 180) & (caja[..., 1] > 180) & (caja[..., 0] < 100)).mean()
            self.assertGreater(amarillo, 0.03, c)               # el texto traducido está en su caja
            fuera = img[300:700, 0:1280].astype(int)
            self.assertLess(((fuera[..., 2] > 180) & (fuera[..., 1] > 180) & (fuera[..., 0] < 100)).mean(), 0.001)

    def test_mayusculas_y_dos_lineas(self):
        lineas, tam, _, ys = portada.colocar("Instale isto agora mesmo", "pt-BR", (100, 100, 400, 400))
        self.assertEqual(len(lineas), 2)
        self.assertLess(ys[0], ys[1])
        uno, tam1, _, _ = portada.colocar("OK", "en", (100, 100, 400, 160))
        self.assertEqual(uno, ["OK"])

    def test_normalizar_4_3(self):
        import cv2
        ruta = os.path.join(self.d, "sd.jpg")
        cv2.imwrite(ruta, np.full((480, 640, 3), 128, np.uint8))
        out = cv2.imread(portada.normalizar(ruta, os.path.join(self.d, "n.jpg")))
        self.assertEqual(out.shape[:2], (720, 1280))


class TestMirar(ConRed):
    def _yt(self, items):
        self.rutas["oauth2"] = resp(200, {"access_token": "t"})
        self.rutas["channels?"] = resp(200, {"items": [{"id": CONF["canal_id"], "contentDetails": {
            "relatedPlaylists": {"uploads": "UU1"}}}]})
        self.rutas["playlistItems"] = resp(200, {"items": [{"snippet": {"resourceId": {"videoId": x["id"]}}}
                                                           for x in items]})
        self.rutas["/videos?"] = resp(200, {"items": items})

    def _item(self, vid, priv="public", dur="PT10M", emision="none"):
        return {"id": vid, "snippet": {"title": "T " + vid, "channelId": CONF["canal_id"], "liveBroadcastContent": emision,
                                       "publishedAt": "2026-12-20T10:00:00Z"},
                "status": {"privacyStatus": priv}, "contentDetails": {"duration": dur}}

    def test_primera_vez_apunta_y_luego_coge_los_nuevos(self):
        ruta = os.path.join(tempfile.mkdtemp(), "estado.json")
        env = {"YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN_PRINCIPAL": "c"}
        with mock.patch.dict(os.environ, env):
            self._yt([self._item("viejo000001")])
            self.assertEqual(principal.mirar(CONF, ruta, lambda *_: None), "")
            self._yt([self._item("nuevo000001"), self._item("privado0001", priv="private"),
                      self._item("short000001", dur="PT45S"), self._item("viejo000001")])
            self.assertEqual(principal.mirar(CONF, ruta, lambda *_: None), "nuevo000001")
        e = principal.cargar(ruta)
        self.assertNotIn("privado0001", e["vistos"])           # cuando sea público, se verá
        self.assertIn("short000001", e["vistos"])
        self.assertNotIn("short000001", e["videos"])
        self.assertNotIn("T privado0001", json.dumps(e))       # nada de vídeos privados en el estado público


class TestPaqueteEntero(ConRed):
    """Todo el procesado con la red, la voz y yt-dlp simulados."""

    @unittest.skipUnless(HAY_FFMPEG and HAY_RSVG, "sin ffmpeg o rsvg-convert")
    def test_procesar_deja_el_zip_y_avisa(self):
        with mock.patch.dict(CONF, {"portadas": True}):        # (con portadas: el paquete entero)
            self._paquete(True)

    def test_sin_portadas_solo_idiomas_completos_y_audios(self):
        with mock.patch.dict(CONF, {"portadas": False}):
            self._paquete(False)

    def _paquete(self, con_portadas):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        audio = os.path.join(d, "fuente.wav")
        doblar.escribir_wav(audio, 0.2 * np.sin(np.arange(24000 * 20) * 2 * np.pi * 500 / 24000), 24000)
        import cv2
        mini = np.full((720, 1280, 3), 90, np.uint8)
        ok_, buf = cv2.imencode(".jpg", mini)
        locs = {"en": {"title": "Auto title", "description": "https://x.y/z"}}   # (lo que puso el doblaje de YouTube)
        item = {"id": "abcdefghijk", "snippet": {"title": "Truco PS5", "description": "https://x.y/z", "channelId":
                CONF["canal_id"], "liveBroadcastContent": "none", "publishedAt": "2026-12-20T10:00:00Z",
                "defaultLanguage": "es-ES"}, "status": {"privacyStatus": "public"},
                "contentDetails": {"duration": "PT10M"}, "localizations": locs}
        self.rutas["oauth2"] = resp(200, {"access_token": "t"})
        puts, subidas = [], []

        def videos_(url, cab, datos, metodo):
            if metodo == "PUT":
                puts.append(json.loads(datos))
                locs.update(json.loads(datos)["localizations"])
                return resp(200, {"id": "abcdefghijk"})
            return resp(200, {"items": [item]})
        self.rutas["/videos?"] = videos_

        def captions_(url, cab, datos, metodo):
            if metodo == "POST":
                meta = json.loads(datos.split(b"\r\n\r\n", 1)[1].split(b"\r\n--", 1)[0])
                subidas.append(meta["snippet"]["language"])
                return resp(200, {"id": "c"})
            return resp(200, {"items": [{"snippet": {"language": "es", "trackKind": "asr"}}]})
        self.rutas["/captions?"] = captions_
        self.rutas["i.ytimg.com"] = resp(200, buf.tobytes() + b"0" * 6000)
        enviados = []
        textos_tg = []

        def tg(u, c, dat, m):
            enviados.append(u.rsplit("/", 1)[-1])
            if u.endswith("sendMessage"):
                textos_tg.append(json.loads(dat)["text"])
            return resp(200, {"ok": True})
        self.rutas["api.telegram.org"] = tg

        def g(url, cab, datos, metodo):
            m = json.loads(datos)
            texto = m["messages"][1]["content"]
            if isinstance(texto, list):
                return gemini({"bloques": [{"caja": [100, 100, 300, 900], "texto_es": "HOLA", "color_texto": "#FFFFFF",
                                            "color_borde": "#000000", "mayusculas": True,
                                            "traducciones": {c: "HELLO" for c in CONF["idiomas"]}}]})
            escritura = {"zh-CN": " 中文标题", "hi": " हिंदी शीर्षक", "ar": " عنوان", "ru": " Заголовок"}
            sistema = m["messages"][0]["content"]
            if "<actual_titulo>" in texto:                      # (revisión de lo que puso YouTube: está bien)
                return gemini({"errores": []})
            if "proofread" in sistema:                          # (revisión del español: «corrige» una palabra)
                ids = [int(x.split("]")[0]) for x in texto.split("[")[1:]]
                return gemini({"frases": [{"id": i, "texto": f"Frase número {i - 1} del vídeo con bastantes "
                                                               "palabras, revisada."} for i in ids]})
            if "<titulo>" in texto:                             # (un idioma por petición)
                c = __import__("re").search(r"\(([\w-]+)\)\n", texto).group(1)
                return gemini({"titulo": "Title " + c + escritura.get(c, ""), "descripcion": "https://x.y/z"})
            ids = [int(x.split("]")[0]) for x in texto.split("[")[1:]]
            destino = sistema.split(" into ", 1)[1].split(" for dubbing")[0]   # (el sistema cita «French and Hindi»)
            t = ("一二三四五" if "Chinese" in destino else "एक दो तीन चार" if "Hindi" in destino else "раз два три"
                 if "Russian" in destino else "un deux trois")
            return gemini({"frases": [{"id": i, "texto": t} for i in ids]})
        self.rutas["generativelanguage"] = g

        def tts(texto, voz, r):
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            "sine=frequency=300:sample_rate=24000:duration=0.8", r], check=True)
        doblar.TTS = tts
        segs = [(k * 2.0, k * 2.0 + 1.5, f"Frase número {k} del vídeo con bastantes palabras.") for k in range(8)]
        env = {"YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN_PRINCIPAL": "c",
               "TELEGRAM_ORDENES_TOKEN": "x", "TELEGRAM_CHAT_ID": "-1", "YT_PROXY": "http://proxy:8888"}
        try:
            with mock.patch.dict(os.environ, env), mock.patch.object(fuente, "bajar_audio", lambda i, c: audio), \
                    mock.patch.object(fuente, "transcribir", lambda *a, **k: segs):
                ok = principal.procesar(CONF, ruta, "abcdefghijk", os.path.join(d, "trabajo"), registro=lambda *_: None)
        finally:
            doblar.TTS = None
        self.assertTrue(ok)
        self.assertEqual(principal.cargar(ruta)["videos"]["abcdefghijk"]["estado"], "preparado")
        self.assertEqual(enviados, [])                         # procesar ya no manda nada: lo hace publicar
        z = zipfile.ZipFile(os.path.join(d, "trabajo", "salida", "idiomas_abcdefghijk.zip"))
        nombres = set(z.namelist())
        completos = {"fr", "zh-CN", "hi", "id", "ru"}        # (indonesio y ruso: subtítulos, sin doblaje)
        self.assertTrue({"LEEME_SUBIR.txt", "titulos_y_descripciones.json"} | ({"prompts_portadas.txt"} if con_portadas
                                                                                else set()) | {
                         "audio_fr.m4a", "audio_zh-CN.m4a", "audio_hi.m4a"} <= nombres)
        self.assertEqual({x for x in nombres if x.endswith(".srt")},
                         {f"subtitulos_{c}.srt" for c in completos} | {"subtitulos_es.srt"})
        self.assertIn("revisada", z.read("subtitulos_es.srt").decode())   # el español, ya revisado
        self.assertNotIn("audio_id.m4a", nombres)
        self.assertNotIn("audio_en.m4a", nombres)               # inglés, portugués y árabe: YouTube ya los dobla
        self.assertEqual({x for x in nombres if x.startswith("portada_")},
                         {f"portada_{c}.jpg" for c in CONF["idiomas"]} if con_portadas else set())
        meta = json.loads(z.read("titulos_y_descripciones.json"))
        # Todos menos el inglés, que ya tenía título en YouTube y la revisión dio por bueno
        self.assertEqual(set(meta), set(CONF["idiomas"]) - {"en"})
        # Publicar: con la clave de edición
        env2 = {"YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN_IDIOMAS": "e",
                "TELEGRAM_ORDENES_TOKEN": "x", "TELEGRAM_CHAT_ID": "-1"}
        with mock.patch.dict(os.environ, env2):
            self.assertTrue(principal.publicar(CONF, ruta, "abcdefghijk", os.path.join(d, "trabajo"),
                                               registro=lambda *_: None))
        self.assertEqual(len(puts), 1)
        self.assertEqual(set(puts[0]), {"id", "localizations"})
        self.assertEqual(puts[0]["localizations"]["en"], {"title": "Auto title", "description": "https://x.y/z"})   # intacto
        self.assertEqual(set(puts[0]["localizations"]), {"en", "fr", "zh-Hans", "hi", "pt-BR", "ar", "id", "ru"})
        self.assertEqual(subidas[0], "es-ES")                   # 1.º el español revisado
        self.assertEqual(sorted(subidas[1:]), ["fr", "hi", "id", "ru", "zh-Hans"])
        self.assertEqual(enviados[0], "sendMessage")
        self.assertEqual(enviados.count("sendDocument"), 4 if con_portadas else 3)   # (ZIP de miniaturas +) 3 audios
        if not con_portadas:
            self.assertNotIn("Miniatura", textos_tg[0])
            self.assertNotIn("Inglés (EE. UU.): ábrelo", textos_tg[0])   # (nada a mano en inglés)
        self.assertIn("Ya en YouTube, solo", textos_tg[0])
        self.assertIn("Subtítulos en español revisados", textos_tg[0])
        self.assertIn("Te toca en Studio", textos_tg[0])
        self.assertFalse([u for u, _ in self.pedidos if "getUpdates" in u])   # nunca lee mensajes
        x = principal.cargar(ruta)["videos"]["abcdefghijk"]
        self.assertEqual(x["estado"], "hecho")
        self.assertEqual(x["en_youtube"], {"espanol": ["es"], "titulos": sorted(set(CONF["idiomas"])),
                                           "corregidos": [], "subtitulos": ["fr", "hi", "id", "ru", "zh-CN"]})
        shutil.rmtree(d, ignore_errors=True)

    def test_sin_proxy_no_gasta_intento(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        principal.guardar({"videos": {"abcdefghijk": {"estado": "esperando", "intentos": 1}}}, ruta)
        with mock.patch.dict(os.environ, {"YT_PROXY": ""}):
            self.assertFalse(principal.procesar(CONF, ruta, "abcdefghijk", d, registro=lambda *_: None))
        self.assertEqual(principal.cargar(ruta)["videos"]["abcdefghijk"]["intentos"], 1)
        shutil.rmtree(d, ignore_errors=True)


class TestRevision(ConRed):
    """Lo que vio la revisión independiente antes de crear el repo."""

    def test_retry_delay_del_cuerpo_y_espera_si_todos_llenos(self):
        esperas, n = [], [0]

        def g(url, cab, datos, metodo):
            n[0] += 1
            if n[0] == 1:
                return resp(429, {"error": {"details": [{"retryDelay": "37s"}]}})
            return gemini({"ok": 1})
        self.rutas["generativelanguage"] = g
        reloj = [1000.0]

        def dormir(x):
            esperas.append(x)
            reloj[0] += x
        with mock.patch("time.sleep", dormir), mock.patch("time.time", lambda: reloj[0]):
            ia.pedir(CONF, "s", "c")
            self.assertIn(37.0, esperas)
            ia.reiniciar()
            ahora_ = reloj[0]
            for m in CONF["ia"]["modelos_texto"]:
                ia.ESTADO["enfria"][m] = ahora_ + 30
            esperas.clear()
            self.assertEqual(ia.pedir(CONF, "s", "c"), {"ok": 1})   # espera al primero en vez de rendirse
        self.assertTrue(any(25 < x <= 31 for x in esperas))

    def test_procesando_colgado_vuelve_a_tocar(self):
        momento = principal.fecha("2026-12-20T12:00:00Z")
        e = {"videos": {"a": {"estado": "procesando", "actualizado": "2026-12-20T07:00:00Z", "intentos": 1,
                              "publicado": "x"},
                        "b": {"estado": "procesando", "actualizado": "2026-12-20T11:00:00Z", "intentos": 1}}}
        self.assertEqual(principal.siguiente(e, CONF, momento), "a")

    def test_toca_lee_el_evento_y_no_deja_pasar_un_oculto(self):
        from idiomas import __main__ as cli
        d = tempfile.mkdtemp()
        evento, salida = os.path.join(d, "ev.json"), os.path.join(d, "out")
        with open(evento, "w") as f:
            json.dump({"inputs": {"modo": "procesar", "video": "https://youtu.be/oculto00001"}}, f)
        self.rutas["oauth2"] = resp(200, {"access_token": "t"})
        self.rutas["/videos?"] = resp(200, {"items": [{"id": "oculto00001", "snippet": {
            "title": "secreto", "channelId": CONF["canal_id"], "liveBroadcastContent": "none"},
            "status": {"privacyStatus": "unlisted"}, "contentDetails": {"duration": "PT10M"}}]})
        mensajes = []
        env = {"GITHUB_EVENT_PATH": evento, "GITHUB_OUTPUT": salida, "YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b",
               "YT_REFRESH_TOKEN_PRINCIPAL": "c"}
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", ["idiomas", "toca"]), \
                mock.patch.object(entregar, "mandar", mensajes.append):
            cli.main()
        self.assertEqual(open(salida).read(), "video=\na_mano=\n")      # nada para los pasos siguientes
        self.assertIn("no es público", mensajes[0])
        shutil.rmtree(d, ignore_errors=True)

    @unittest.skipUnless(HAY_RSVG, "sin rsvg-convert")
    def test_dos_lineas_caben_en_su_caja(self):
        import cv2
        caja = (100, 100, 700, 260)
        lineas, tam, x, ys = portada.colocar("Instale agora mesmo no seu console", "pt-BR", caja)
        d = tempfile.mkdtemp()
        base = os.path.join(d, "b.jpg")
        cv2.imwrite(base, np.zeros((720, 1280, 3), np.uint8))
        b = [{"caja": caja, "texto_es": "x", "color": "#FFFFFF", "borde": "#000000", "mayusculas": False,
              "traducciones": {"pt-BR": "Instale agora mesmo no seu console"}}]
        img = cv2.imread(portada.pintar(base, b, "pt-BR", False, os.path.join(d, "p.jpg")))
        filas = np.nonzero((img.max(axis=2) > 120).any(axis=1))[0]
        self.assertGreaterEqual(filas.min(), caja[1] - 8)
        self.assertLessEqual(filas.max(), caja[3] + 8)
        shutil.rmtree(d, ignore_errors=True)

    def test_chino_se_parte_por_caracteres(self):
        ops = list(portada._opciones("PS5 越狱教程完整版本", "zh-CN"))
        self.assertEqual(len(ops), 2)
        self.assertGreater(min(len(x) for x in ops[1]), 3)       # no «PS5» / todo lo demás


if __name__ == "__main__":
    unittest.main()


class TestCorrecciones(unittest.TestCase):
    """Lo que pidió Gemini en su auditoría del repo."""

    def test_mezclar_no_deshace_un_hecho(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "herramientas"))
        import mezclar
        base = {"videos": {"a": {"estado": "procesando", "intentos": 1}}}
        mio = {"videos": {"a": {"estado": "hecho", "intentos": 1, "actualizado": "2026-12-20T10:00:00Z"}}}
        suyo = {"videos": {"a": {"estado": "esperando", "intentos": 2, "error": "x", "reintentar_en": "z",
                                 "actualizado": "2026-12-20T11:00:00Z"}}}
        for m, s_ in ((mio, suyo), (suyo, mio)):
            out = mezclar.mezclar(base, m, s_)["videos"]["a"]
            self.assertEqual(out["estado"], "hecho")
            self.assertNotIn("error", out)
            self.assertNotIn("reintentar_en", out)

    def test_portada_limpia_solo_de_internet(self):
        for url in ("http://example.com/a.jpg", "https://localhost/a.jpg", "https://127.0.0.1/a.jpg",
                    "https://100.101.102.103/a.jpg", "https://192.168.1.10/a.jpg", "https://10.0.0.5/x.png",
                    "https://[::1]/a.png", "file:///etc/passwd", ""):
            self.assertFalse(principal.url_segura(url), url)
        with mock.patch("socket.getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("100.64.0.9", 443))]):
            self.assertFalse(principal.url_segura("https://casa.ejemplo.com/a.jpg"))   # DNS que apunta a la tailnet
        with mock.patch("socket.getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("142.250.184.14", 443))]):
            self.assertTrue(principal.url_segura("https://i.ytimg.com/vi/x/maxresdefault.jpg"))

    def test_chino_no_parte_palabras_latinas(self):
        texto = "破解PS5越狱GoldHEN教程"
        for lineas in portada._opciones(texto, "zh-CN"):
            if len(lineas) == 2:
                for pal in ("PS5", "GoldHEN"):
                    self.assertTrue(pal in lineas[0] or pal in lineas[1], lineas)

    def test_idioma_desconocido_avisa(self):
        avisos = []
        with mock.patch.object(entregar, "mandar", avisos.append):
            self.assertFalse(principal.procesar(CONF, "/nada.json", "abcdefghijk", "/tmp", ["fr", "klingon"],
                                                registro=lambda *_: None))
        self.assertIn("klingon", avisos[0])

    def test_tope_de_duracion_tambien_a_mano(self):
        self.assertIn("90 min", youtube.motivo_no_vale(video(segundos=6000), CONF, a_mano=True))
        self.assertFalse(youtube.motivo_no_vale(video(segundos=4000), CONF, a_mano=True))


class TestAuditoria2(ConRed):
    """Segunda auditoría de Gemini (sobre 0279697)."""

    def test_guardar_ya_recarga_lo_del_otro_trabajo(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        principal.guardar({"vistos": ["a"], "videos": {}}, ruta)

        def otro_trabajo(e, r):                                  # estado.sh mezcló lo que guardó otro trabajo
            principal.guardar(e, r)
            e2 = principal.cargar(r)
            e2["vistos"].append("del_otro")
            e2["videos"]["otro0000001"] = {"estado": "hecho"}
            principal.guardar(e2, r)
        v = video()
        self.rutas["oauth2"] = resp(200, {"access_token": "t"})
        with mock.patch.object(principal, "_guardar_ya", otro_trabajo), \
                mock.patch.object(youtube, "videos", lambda a, ids: [v]), \
                mock.patch.object(fuente, "bajar_audio", lambda *a: (_ for _ in ()).throw(fuente.FalloFuente("x"))), \
                mock.patch.dict(os.environ, {"YT_PROXY": "http://p:1", "YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b",
                                             "YT_REFRESH_TOKEN_PRINCIPAL": "c"}):
            self.assertFalse(principal.procesar(CONF, ruta, v["id"], d, registro=lambda *_: None))
        e = principal.cargar(ruta)
        self.assertIn("del_otro", e["vistos"])                  # _fallo no lo pisa
        self.assertIn("otro0000001", e["videos"])
        self.assertEqual(e["videos"][v["id"]]["estado"], "esperando")
        shutil.rmtree(d, ignore_errors=True)

    def test_si_otro_trabajo_ya_lo_termino_no_lo_repite(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        v = video()

        def otro(e, r):
            e["videos"][v["id"]]["estado"] = "hecho"
            principal.guardar(e, r)
        with mock.patch.object(principal, "_guardar_ya", otro), mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "videos", lambda a, ids: [v]), mock.patch.dict(os.environ, {"YT_PROXY": "x"}):
            self.assertIsNone(principal.procesar(CONF, ruta, v["id"], d, registro=lambda *_: None))
        shutil.rmtree(d, ignore_errors=True)

    def test_mezclar_une_idiomas_de_dos_trabajos(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "herramientas"))
        import mezclar
        base = {"videos": {"a": {"idiomas": [], "doblados": [], "publicado": {"titulos": [], "subtitulos": []}}}}
        mio = {"videos": {"a": {"idiomas": ["fr"], "doblados": ["fr"], "publicado": {"titulos": ["fr"],
                                                                                     "subtitulos": ["fr"]}}}}
        suyo = {"videos": {"a": {"idiomas": ["hi"], "doblados": ["hi"], "publicado": {"titulos": ["hi"],
                                                                                      "subtitulos": []}}}}
        out = mezclar.mezclar(base, mio, suyo)["videos"]["a"]
        self.assertEqual(sorted(out["idiomas"]), ["fr", "hi"])
        self.assertEqual(sorted(out["doblados"]), ["fr", "hi"])
        self.assertEqual(sorted(out["publicado"]["titulos"]), ["fr", "hi"])
        self.assertEqual(out["publicado"]["subtitulos"], ["fr"])

    def test_separacion_por_modelo(self):
        self.assertEqual(ia.separacion(CONF, "gemini-3.5-flash-lite"), 5)
        self.assertEqual(ia.separacion(CONF, "gemini-3.1-flash-lite"), 5)
        self.assertEqual(ia.separacion(CONF, "gemini-3.8-flash"), 13)
        self.assertEqual(ia.separacion(CONF, "gemini-helium"), 13)
        esperas = []
        reloj = [1000.0]

        def dormir(x):
            esperas.append(x)
            reloj[0] += x
        conf = json.loads(json.dumps(CONF))
        conf["ia"]["modelos_texto"] = ["gemini-3.8-flash"]
        self.rutas["generativelanguage"] = gemini({"ok": 1})
        with mock.patch("time.sleep", dormir), mock.patch("time.time", lambda: reloj[0]):
            ia.pedir(conf, "s", "c")
            ia.pedir(conf, "s", "c")
        self.assertTrue(any(12.5 < x <= 13 for x in esperas))

    def test_bloque_raro_de_vision_prueba_el_siguiente_modelo(self):
        llamadas = []

        def g(url, cab, datos, metodo):
            m = json.loads(datos)["model"]
            llamadas.append(m)
            if len(llamadas) == 1:
                return gemini({"bloques": ["texto suelto"]})
            return gemini({"bloques": []})
        self.rutas["generativelanguage"] = g
        import cv2
        ruta = os.path.join(tempfile.mkdtemp(), "m.jpg")
        cv2.imwrite(ruta, np.full((72, 128, 3), 90, np.uint8))
        self.assertEqual(portada.detectar(CONF, ruta, ["fr"], lambda *_: None), [])
        self.assertEqual(len(set(llamadas)), 2)

    def test_url_segura_solo_puerto_443(self):
        with mock.patch("socket.getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("142.250.184.14", 443))]):
            self.assertTrue(principal.url_segura("https://example.com/a.jpg"))
            self.assertTrue(principal.url_segura("https://example.com:443/a.jpg"))
            self.assertFalse(principal.url_segura("https://example.com:8443/a.jpg"))
            self.assertFalse(principal.url_segura("https://example.com:99999/a.jpg"))

    def test_sin_proxy_la_ronda_sale_en_verde_y_a_mano_en_rojo(self):
        from idiomas import __main__ as cli
        for a_mano, codigo in ((False, 0), (True, 1)):
            argv = ["idiomas", "procesar", "--video", "abcdefghijk"] + (["--a-mano"] if a_mano else [])
            with mock.patch.dict(os.environ, {"YT_PROXY": "", "GITHUB_EVENT_PATH": ""}), \
                    mock.patch.object(sys, "argv", argv), mock.patch.object(entregar, "mandar", lambda *a: True):
                with self.assertRaises(SystemExit) as cm:
                    cli.main()
            self.assertEqual(cm.exception.code, codigo, a_mano)

    def test_localizaciones_solo_de_publicos_del_canal(self):
        def item(canal, priv):
            return resp(200, {"items": [{"id": "abcdefghijk", "snippet": {"channelId": canal, "defaultLanguage": "es-ES"},
                                         "status": {"privacyStatus": priv},
                                         "localizations": {"en": {"title": "T", "description": "D"},
                                                           "pt-BR": {"title": "T2", "description": ""}}}]})
        self.rutas["/videos?"] = item(CONF["canal_id"], "public")
        info = youtube.localizaciones("t", "abcdefghijk", CONF)
        self.assertEqual(info["default_language"], "es-ES")
        self.assertEqual(sorted(info["localizations"]), ["en", "pt-BR"])
        self.assertFalse(info["localizations"]["pt-BR"]["descripcion"])
        visible = {k: v for k, v in info.items() if not k.startswith("_")}   # (lo que imprime el diagnóstico)
        self.assertNotIn("T2", json.dumps(visible))              # solo códigos y longitudes, no los textos
        self.rutas["/videos?"] = item(CONF["canal_id"], "unlisted")
        self.assertIsNone(youtube.localizaciones("t", "abcdefghijk", CONF))
        self.rutas["/videos?"] = item("UCotro", "public")
        self.assertIsNone(youtube.localizaciones("t", "abcdefghijk", CONF))


class TestEdicionYouTube(ConRed):
    """La clave que puede editar: solo lo que está en la lista blanca, y sin tocar lo que ya había."""
    from idiomas import youtube_edicion as ye

    def test_lista_blanca(self):
        ye, i = self.ye, "abcdefghijk"
        self.assertTrue(ye._permitida("GET", f"{ye.API}/videos?part=snippet,status,localizations&id={i}", i))
        self.assertTrue(ye._permitida("PUT", f"{ye.API}/videos?part=localizations", i))
        self.assertTrue(ye._permitida("POST", f"{ye.SUBIR}/captions?part=snippet&uploadType=multipart", i))
        for metodo, url in (("DELETE", f"{ye.API}/videos?id={i}"), ("PUT", f"{ye.API}/videos?part=snippet"),
                            ("PUT", f"{ye.API}/videos?part=localizations,status"),
                            ("PUT", f"{ye.API}/captions?part=snippet"), ("DELETE", f"{ye.API}/captions?id=x"),
                            ("GET", f"{ye.API}/videos?part=snippet,status,localizations&id=otrovideo01"),
                            ("POST", f"{ye.API}/thumbnails/set?videoId={i}"),
                            ("PUT", f"{ye.API}/videos?part=localizations&part=snippet")):
            self.assertFalse(ye._permitida(metodo, url, i), (metodo, url))
        with self.assertRaises(ye.FalloEdicion):
            ye._pedir("t", "DELETE", f"{ye.API}/videos?id={i}", i)
        self.assertFalse(self.pedidos)                           # ni llegó a salir

    def test_codigos_de_idioma(self):
        n = self.ye.normal
        self.assertEqual(n("zh-CN"), n("zh-Hans"))
        self.assertNotEqual(n("zh-Hans"), n("zh-TW"))
        self.assertEqual(n("en-US"), "en")
        self.assertEqual(n("pt-BR"), "pt")

    def _video(self, locs, default="es-ES", canal=None, priv="public"):
        return resp(200, {"items": [{"id": "abcdefghijk", "snippet": {"channelId": canal or CONF["canal_id"],
                                                                      "defaultLanguage": default},
                                     "status": {"privacyStatus": priv}, "localizations": locs}]})

    def test_no_toca_lo_que_ya_hay_ni_idiomas_solo_portada(self):
        locs = {"en-US": {"title": "A", "description": "B"}, "zh-CN": {"title": "已有的标题", "description": "x"}}
        puts = []

        def v(url, cab, datos, metodo):
            if metodo == "PUT":
                puts.append(json.loads(datos))
                return resp(200, {})
            return self._video(locs)
        self.rutas["/videos?"] = v
        meta = {c: {"titulo": t, "descripcion": "D"} for c, t in (("fr", "T fr"), ("zh-CN", "新标题"), ("en", "T en"),
                                                                ("hi", "नया शीर्षक"))}
        puestos, corr, _ = self.ye.publicar_titulos("t", "abcdefghijk", CONF, meta, lambda *_: None)
        self.assertEqual(set(puts[0]["localizations"]), {"en-US", "zh-CN", "fr", "hi"})   # en y zh ya estaban
        self.assertEqual(puts[0]["localizations"]["en-US"], {"title": "A", "description": "B"})
        self.assertEqual(corr, [])
        self.assertEqual(puts[0]["localizations"]["zh-CN"], {"title": "已有的标题", "description": "x"})

    def test_rehace_solo_la_traduccion_mala_de_un_idioma_completo(self):
        # El «chino» que subió una versión anterior… en español. El inglés (de YouTube) no se toca
        locs = {"en-US": {"title": "Auto", "description": "auto"},
                "zh-Hans": {"title": "Cómo INSTALAR AtlasOS", "description": "x"}}
        puts = []

        def v(url, cab, datos, metodo):
            if metodo == "PUT":
                puts.append(json.loads(datos))
                return resp(200, {"localizations": json.loads(datos)["localizations"]})
            return resp(200, {"items": [{"id": "abcdefghijk", "snippet": {
                "channelId": CONF["canal_id"], "defaultLanguage": "es-ES", "title": "Cómo INSTALAR AtlasOS",
                "description": ""}, "status": {"privacyStatus": "public"}, "localizations": locs}]})
        self.rutas["/videos?"] = v
        nuevo = {"zh-CN": {"titulo": "如何安装 AtlasOS", "descripcion": ""}}
        # Sin la huella de la revisión, no se toca
        puestos, corr, _ = self.ye.publicar_titulos("t", "abcdefghijk", CONF, nuevo, lambda *_: None)
        self.assertEqual((puts, corr), ([], []))
        # Con una huella de otra versión (alguien la cambió en Studio), tampoco
        puestos, corr, av = self.ye.publicar_titulos("t", "abcdefghijk", CONF, nuevo, lambda *_: None,
                                                     {"zh-CN": "0000000000000000"})
        self.assertEqual((puts, corr), ([], []))
        self.assertIn("cambió", av[0])
        # Con la huella de lo que se revisó: se corrige, y el inglés sigue intacto
        puestos, corr, _ = self.ye.publicar_titulos("t", "abcdefghijk", CONF, nuevo, lambda *_: None,
                                                    {"zh-CN": self.ye.huella(locs["zh-Hans"])})
        self.assertEqual(puts[0]["localizations"]["zh-Hans"]["title"], "如何安装 AtlasOS")
        self.assertEqual(puts[0]["localizations"]["en-US"], {"title": "Auto", "description": "auto"})
        self.assertEqual(corr, ["zh-CN"])

    def test_nunca_toca_el_espanol(self):
        locs = {"es-ES": {"title": "Original", "description": "x"}}
        puts = []
        self.rutas["/videos?"] = lambda u, c, d, m: (puts.append(1) or resp(200, {})) if m == "PUT" else self._video(locs)
        conf = json.loads(json.dumps(CONF))
        conf["idiomas"]["es"] = {"nombre": "Español", "modo": "titulos", "yt": "es-ES"}
        _, corr, _ = self.ye.publicar_titulos("t", "abcdefghijk", conf, {"es": {"titulo": "Otro", "descripcion": ""}},
                                              lambda *_: None, {"es": self.ye.huella(locs["es-ES"])})
        self.assertEqual((puts, corr), ([], []))

    def test_deteccion_de_idioma(self):
        es = "¿Quieres exprimir al máximo tu PC con un Windows 11 mucho más rápido, limpio y ligero? 🚀"
        self.assertTrue(traducir.motivo_mala("zh-CN", "Cómo INSTALAR AtlasOS", "", "Cómo INSTALAR AtlasOS", ""))
        self.assertTrue(traducir.motivo_mala("zh-CN", "如何安装 AtlasOS", es + " 在这个保姆级教程中，我将教你如何使用全新的官方方法",
                                             "x", es + " En este tutorial paso a paso te enseño"))
        self.assertEqual(traducir.motivo_mala("zh-CN", "如何从零开始在 Windows 11 上安装 AtlasOS | Atlas Manager",
                                              "想让你的电脑更快吗？在这个教程中我教你安装 AtlasOS。", "Cómo INSTALAR AtlasOS",
                                              es), "")
        self.assertTrue(traducir.motivo_mala("fr", "Cómo INSTALAR AtlasOS", "", "Cómo INSTALAR AtlasOS", ""))
        self.assertEqual(traducir.motivo_mala("hi", "AtlasOS कैसे इंस्टॉल करें", "", "Cómo INSTALAR AtlasOS", ""), "")

    def test_sin_idioma_por_defecto_no_escribe(self):
        self.rutas["/videos?"] = self._video({}, default="")
        puestos, _, avisos = self.ye.publicar_titulos("t", "abcdefghijk", CONF,
                                                      {"fr": {"titulo": "T", "descripcion": ""}}, lambda *_: None)
        self.assertEqual(puestos, [])
        self.assertIn("idioma del título", avisos[0])
        self.assertFalse([p for p in self.pedidos if p[1]])     # ningún PUT

    def test_no_escribe_en_videos_ajenos_o_no_publicos(self):
        for r in (self._video({}, canal="UCotro"), self._video({}, priv="unlisted")):
            self.rutas["/videos?"] = r
            with self.assertRaises(self.ye.FalloEdicion):
                self.ye.publicar_titulos("t", "abcdefghijk", CONF, {"fr": {"titulo": "T", "descripcion": ""}})

    def test_subtitulo_con_corte_de_red_mira_antes_de_repetir(self):
        posts, listas = [], [0]
        srt = os.path.join(tempfile.mkdtemp(), "s.srt")
        with open(srt, "w") as f:
            f.write("1\n00:00:00,000 --> 00:00:01,000\nhola\n")

        def c(url, cab, datos, metodo):
            if metodo == "POST":
                posts.append(1)
                return resp(0)                                  # se cortó: ¿entró o no?
            listas[0] += 1
            items = [{"snippet": {"language": "fr", "trackKind": "standard"}}] if posts else []
            return resp(200, {"items": items})
        self.rutas["/captions?"] = c
        self.assertTrue(self.ye.publicar_subtitulo("t", "abcdefghijk", "fr", srt, registro=lambda *_: None))
        self.assertEqual(len(posts), 1)                         # entró: no se repite
        self.assertEqual(listas[0], 2)

    def test_no_sube_si_ya_hay_pista_propia(self):
        self.rutas["/captions?"] = lambda u, c, d, m: resp(200, {"items": [{"snippet": {"language": "hi",
                                                                                        "trackKind": "standard"}}]})
        self.assertTrue(self.ye.publicar_subtitulo("t", "abcdefghijk", "hi", "/no/existe.srt"))
        self.assertFalse([p for p in self.pedidos if "upload" in p[0]])


class TestVoces(unittest.TestCase):
    def test_voz_retirada_usa_otra_del_mismo_idioma(self):
        lista = [{"ShortName": "fr-FR-DeniseNeural", "Locale": "fr-FR", "Gender": "Female"},
                 {"ShortName": "fr-FR-RemyMultilingualNeural", "Locale": "fr-FR", "Gender": "Male"},
                 {"ShortName": "fr-CA-JeanNeural", "Locale": "fr-CA", "Gender": "Male"},
                 {"ShortName": "hi-IN-MadhurNeural", "Locale": "hi-IN", "Gender": "Male"}]
        with mock.patch.object(doblar, "_VOCES", lista):
            self.assertEqual(doblar.elegir_voz("fr-FR-HenriNeural", lambda *_: None), "fr-FR-RemyMultilingualNeural")
            self.assertEqual(doblar.elegir_voz("hi-IN-MadhurNeural"), "hi-IN-MadhurNeural")
            with self.assertRaises(doblar.FalloDoblaje):
                doblar.elegir_voz("zh-CN-YunxiNeural")


class TestSegundaPasada(unittest.TestCase):
    def test_recupera_las_frases_que_corto_microsoft(self):
        d = tempfile.mkdtemp()
        veces = {}

        def tts(t, v, r):
            veces[t] = veces.get(t, 0) + 1
            if t == "frase 3" and veces[t] <= 3:                # falla sus 3 intentos de la primera pasada
                raise RuntimeError("ConnectionClosedBeforeAudio")
            with open(r, "wb") as f:
                f.write(b"x" * 500)
        doblar.TTS = tts
        try:
            with mock.patch("time.sleep", lambda s: None):
                rutas = doblar.sintetizar([f"frase {k}" for k in range(40)], "x", d, simultaneas=4,
                                          registro=lambda *_: None)
        finally:
            doblar.TTS = None
        self.assertTrue(all(rutas))
        self.assertEqual(veces["frase 3"], 4)


class TestMensajeTelegram(unittest.TestCase):
    def test_titulos_que_ya_estaban_cuentan_y_se_abre_el_idioma(self):
        d = tempfile.mkdtemp()
        for c in ("fr", "en"):
            open(os.path.join(d, f"portada_{c}.jpg"), "wb").write(b"x")
        open(os.path.join(d, "audio_fr.m4a"), "wb").write(b"x")
        textos = []
        with mock.patch.object(entregar, "mandar", lambda t: textos.append(t) or True), \
                mock.patch.object(entregar, "mandar_archivo", lambda *a: True):
            entregar.enviar({"id": "abcdefghijk", "titulo": "T", "idiomas": ["fr", "en"], "completos": ["fr"],
                             "doblados": ["fr"], "portadas": ["fr", "en"]}, CONF, d,
                            {"titulos": ["fr"], "subtitulos": ["fr"]})
        self.assertIn("Títulos y descripciones: Francés", textos[0])
        self.assertIn("Francés: ábrelo (ya está en la lista)", textos[0])
        self.assertNotIn("Añadir idioma", textos[0])


class TestRevisarTraducciones(ConRed):
    def test_revision_bien_mal_y_rota(self):
        llamadas = []

        def g(url, cab, datos, metodo):
            texto = json.loads(datos)["messages"][1]["content"]
            llamadas.append(texto)
            if "<actual_titulo>\nBuen" in texto:
                return gemini({"errores": []})
            if "<actual_titulo>" in texto:
                return gemini({"errores": ["«Atlas Manager» traducido"], "titulo": "Install AtlasOS with Atlas Manager",
                               "descripcion": "Guide https://x.y/z"})
            return gemini({"titulo": "Fresh title", "descripcion": "New https://x.y/z"})
        self.rutas["generativelanguage"] = g
        es_t, es_d = "Instalar AtlasOS con Atlas Manager", "Guía https://x.y/z"
        self.assertIsNone(traducir.revisar(CONF, "en", es_t, es_d, {"title": "Buen título",
                                                                     "description": "Guide https://x.y/z"}))
        r = traducir.revisar(CONF, "en", es_t, es_d, {"title": "Install AtlasOS with Atlas Director",
                                                       "description": "Guide https://x.y/z"})
        self.assertEqual(r["titulo"], "Install AtlasOS with Atlas Manager")
        # Rota de verdad (sin el enlace): ni se revisa, se traduce de nuevo
        r = traducir.revisar(CONF, "en", es_t, es_d, {"title": "Install AtlasOS", "description": "Guide"})
        self.assertEqual(r["titulo"], "Fresh title")
        self.assertNotIn("<actual_titulo>", llamadas[-1])

    def test_espanol_revisado_sin_cambiar_de_frase(self):
        def g(url, cab, datos, metodo):
            ids = [int(x.split("]")[0]) for x in json.loads(datos)["messages"][1]["content"].split("[")[1:]]
            return gemini({"frases": [{"id": i, "texto": "Instala Atlas Manager en el PC." if i == 1 else
                                       "Esto es otra cosa completamente distinta y mucho mucho más larga que antes."}
                                      for i in ids]})
        self.rutas["generativelanguage"] = g
        fs = [{"id": 1, "ini": 0, "fin": 2, "texto": "instala atlas manayer en el pc"},
              {"id": 2, "ini": 2, "fin": 4, "texto": "vale"}]
        out = traducir.corregir_espanol(CONF, fs, lambda *_: None)
        self.assertEqual(out[0]["texto"], "Instala Atlas Manager en el PC.")
        self.assertEqual(out[1]["texto"], "vale")                 # (una «corrección» que es otra frase: fuera)
