"""Pruebas sin red (la red se simula). Las de ffmpeg son de verdad si está instalado."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from idiomas import doblar, entregar, fuente, ia, principal, red, traducir, youtube, youtube_edicion  # noqa: E402

ESCOPOS = "https://www.googleapis.com/auth/youtube.readonly https://www.googleapis.com/auth/youtube.force-ssl"

CONF = principal.cargar_conf()
HAY_FFMPEG = bool(shutil.which("ffmpeg"))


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
            if "You shorten" in json.loads(d)["messages"][0]["content"]:   # (el hindi, largo: se pide acortar)
                return gemini({"titulo": "शीर्षक", "descripcion": "https://github.com/x/y\n00:00 परिचय\n01:30 स्थापना\n#PS5"})
            idioma = __import__("re").search(r"\(([\w-]+)\)\n", texto).group(1)
            if len(llamadas) == 1:
                return gemini({"titulo": "T", "descripcion": "sin enlaces"})
            if idioma == "zh-CN":                               # el enlace con su punto chino pegado vale
                return gemini({"titulo": "标题", "descripcion": "下载：https://github.com/x/y。\n00:00 简介\n01:30 安装\n#PS5"})
            if idioma == "hi":                                  # más de 5000 bytes: no vale (cada letra, 3 bytes)
                return gemini({"titulo": "शीर्षक", "descripcion": "https://github.com/x/y\n00:00 a\n01:30 b\n#PS5 "
                                                                    + "क" * 1700})
            return gemini({"titulo": f"Titre {idioma}", "descripcion": "Download: https://github.com/x/y\n00:00 Intro\n"
                                                                     "01:30 Install\n#PS5"})
        self.rutas["generativelanguage"] = g
        out = traducir.metadatos(CONF, "Truco PS5", desc, list(CONF["idiomas"]), lambda *_: None)
        self.assertEqual(out["en"]["titulo"], "Titre en")
        self.assertEqual(out["zh-CN"]["titulo"], "标题")
        # El hindi se pasaba de 5000 bytes: en vez de rendirse, se pide que lo acorte (con su medida)
        self.assertEqual(out["hi"]["descripcion"].splitlines()[1], "00:00 परिचय")
        # Los hashtags del canal se quedan como en español: uno traducido no vale
        self.assertIn("hashtags", traducir.problema("fr", {"titulo": "T", "descripcion": "https://github.com/x/y\n"
                                                           "00:00 a\n01:30 b\n#PS5Francais"}, "Truco PS5", desc))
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




class TestMirar(ConRed):
    def _yt(self, items):
        self.rutas["oauth2"] = resp(200, {"access_token": "t", "scope": ESCOPOS})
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

    @unittest.skipUnless(HAY_FFMPEG, "sin ffmpeg")
    def test_procesar_y_publicar_paquete_entero(self):
        self._paquete()

    def _paquete(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        audio = os.path.join(d, "fuente.wav")
        doblar.escribir_wav(audio, 0.2 * np.sin(np.arange(24000 * 20) * 2 * np.pi * 500 / 24000), 24000)
        locs = {"en": {"title": "Auto title", "description": "https://x.y/z"}}   # (lo que puso el doblaje de YouTube)
        item = {"id": "abcdefghijk", "snippet": {"title": "Truco PS5", "description": "https://x.y/z", "channelId":
                CONF["canal_id"], "liveBroadcastContent": "none", "publishedAt": "2026-12-20T10:00:00Z",
                "defaultLanguage": "es-ES"}, "status": {"privacyStatus": "public"},
                "contentDetails": {"duration": "PT10M"}, "localizations": locs}
        self.rutas["oauth2"] = resp(200, {"access_token": "t", "scope": ESCOPOS})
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
        carpeta = os.path.join(d, "trabajo", "salida", "abcdefghijk")
        nombres = set(os.listdir(carpeta)) - {"publicar.json"}
        self.assertFalse([x for x in os.listdir(os.path.join(d, "trabajo", "salida")) if x.endswith(".zip")])

        class Z:                                                # (lo que antes iba en el ZIP, leído de la carpeta)
            read = staticmethod(lambda x: open(os.path.join(carpeta, x), "rb").read())
        z = Z()
        completos = {"fr", "zh-CN", "hi", "id", "ru"}        # (indonesio y ruso: subtítulos, sin doblaje)
        self.assertTrue({"LEEME_SUBIR.txt", "titulos_y_descripciones.json"} | {
                         "audio_fr.m4a", "audio_zh-CN.m4a", "audio_hi.m4a"} <= nombres)
        self.assertEqual({x for x in nombres if x.endswith(".srt")},
                         {f"subtitulos_{c}.srt" for c in completos} | {"subtitulos_es.srt"})
        self.assertIn("revisada", z.read("subtitulos_es.srt").decode())   # el español, ya revisado
        self.assertNotIn("audio_id.m4a", nombres)
        self.assertNotIn("audio_en.m4a", nombres)               # inglés, portugués y árabe: YouTube ya los dobla
        self.assertFalse([x for x in nombres if x.startswith("portada_") or x.endswith(".jpg")])   # sin miniaturas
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
        self.assertEqual(enviados.count("sendDocument"), 1)    # un solo ZIP con los 3 audios
        self.assertNotIn("Miniatura", textos_tg[0])
        self.assertNotIn("Inglés (EE. UU.): ábrelo", textos_tg[0])   # (nada a mano en inglés)
        self.assertIn("Ya en YouTube, solo", textos_tg[0])
        self.assertIn("Subtítulos en español revisados", textos_tg[0])
        self.assertIn("Te toca en Studio", textos_tg[0])
        self.assertFalse([u for u, _ in self.pedidos if "getUpdates" in u])   # nunca lee mensajes
        x = principal.cargar(ruta)["videos"]["abcdefghijk"]
        self.assertEqual(x["estado"], "hecho")
        self.assertEqual(x["en_youtube"], {"espanol": ["es"], "titulos": sorted(set(CONF["idiomas"]) - {"en"}),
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

    def test_toca_lee_el_evento_y_un_oculto_va_en_modo_discreto(self):
        from idiomas import __main__ as cli
        d = tempfile.mkdtemp()
        evento, salida = os.path.join(d, "ev.json"), os.path.join(d, "out")
        with open(evento, "w") as f:
            json.dump({"inputs": {"modo": "procesar", "video": "https://youtu.be/oculto00001"}}, f)
        self.rutas["oauth2"] = resp(200, {"access_token": "t", "scope": ESCOPOS})
        self.rutas["/videos?"] = resp(200, {"items": [{"id": "oculto00001", "snippet": {
            "title": "secreto", "channelId": CONF["canal_id"], "liveBroadcastContent": "none"},
            "status": {"privacyStatus": "unlisted"}, "contentDetails": {"duration": "PT10M"}}]})
        mensajes = []
        env = {"GITHUB_EVENT_PATH": evento, "GITHUB_OUTPUT": salida, "YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b",
               "YT_REFRESH_TOKEN_PRINCIPAL": "c"}
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", ["idiomas", "toca"]), \
                mock.patch.object(entregar, "mandar", mensajes.append):
            cli.main()
        # Oculto pedido a mano: modo discreto (ni el id llega a los pasos siguientes)
        self.assertEqual(open(salida).read(), "video=_oculto\na_mano=1\noculto=1\nsolo_titulos=\n")
        self.assertEqual(mensajes, [])
        # Privado (o programado): no vale, con el aviso de ponerlo en Oculto
        os.remove(salida)
        self.rutas["/videos?"] = resp(200, {"items": [{"id": "oculto00001", "snippet": {
            "title": "secreto", "channelId": CONF["canal_id"], "liveBroadcastContent": "none"},
            "status": {"privacyStatus": "private"}, "contentDetails": {"duration": "PT10M"}}]})
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", ["idiomas", "toca"]), \
                mock.patch.object(entregar, "mandar", mensajes.append):
            cli.main()
        self.assertEqual(open(salida).read(), "video=\na_mano=\noculto=0\nsolo_titulos=\n")
        self.assertIn("ponlo en Oculto", mensajes[0])
        shutil.rmtree(d, ignore_errors=True)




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
        self.rutas["oauth2"] = resp(200, {"access_token": "t", "scope": ESCOPOS})
        with mock.patch.object(principal, "_guardar_ya", otro_trabajo), \
                mock.patch.object(youtube, "videos", lambda a, ids: [v]), \
                mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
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
        self.assertTrue(ye._permitida("POST", f"{ye.SUBIR}/captions?part=snippet&uploadType=multipart", i, "public"))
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

    def test_no_toca_lo_que_ya_hay_sin_revision(self):
        locs = {"en-US": {"title": "A", "description": "B"}, "zh-CN": {"title": "已有的标题", "description": "x"}}
        puts = []

        def v(url, cab, datos, metodo):
            if metodo == "PUT":                                 # (la respuesta sin localizations: se vuelve a leer)
                puts.append(json.loads(datos))
                locs.update(json.loads(datos)["localizations"])
                return resp(200, {})
            return self._video(locs)
        self.rutas["/videos?"] = v
        meta = {c: {"titulo": t, "descripcion": "D"} for c, t in (("fr", "T fr"), ("zh-CN", "新标题"), ("en", "T en"),
                                                                ("hi", "नया शीर्षक"))}
        puestos, corr, _, ya = self.ye.publicar_titulos("t", "abcdefghijk", CONF, meta, lambda *_: None)
        self.assertEqual(sorted(ya), ["en", "zh-CN"])
        self.assertEqual(sorted(puestos), ["fr", "hi"])
        self.assertEqual(set(puts[0]["localizations"]), {"en-US", "zh-CN", "fr", "hi"})   # en y zh ya estaban
        self.assertEqual(puts[0]["localizations"]["en-US"], {"title": "A", "description": "B"})
        self.assertEqual(corr, [])
        self.assertEqual(len([p for p in self.pedidos if "/videos?" in p[0]]), 3)   # leer, PUT y comprobar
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
        puestos, corr, _, _ = self.ye.publicar_titulos("t", "abcdefghijk", CONF, nuevo, lambda *_: None)
        self.assertEqual((puts, corr), ([], []))
        # Con una huella de otra versión (alguien la cambió en Studio), tampoco
        puestos, corr, av, _ = self.ye.publicar_titulos("t", "abcdefghijk", CONF, nuevo, lambda *_: None,
                                                        {"zh-CN": "0000000000000000"})
        self.assertEqual((puts, corr), ([], []))
        self.assertIn("cambió", av[0])
        # Con la huella de lo que se revisó: se corrige, y el inglés sigue intacto
        puestos, corr, _, _ = self.ye.publicar_titulos("t", "abcdefghijk", CONF, nuevo, lambda *_: None,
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
        _, corr, _, _ = self.ye.publicar_titulos("t", "abcdefghijk", conf, {"es": {"titulo": "Otro", "descripcion": ""}},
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
        puestos, _, avisos, _ = self.ye.publicar_titulos("t", "abcdefghijk", CONF,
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
        self.assertTrue(self.ye.publicar_subtitulo("t", "abcdefghijk", "fr", srt, registro=lambda *_: None,
                                                   privacidad="public"))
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
        open(os.path.join(d, "audio_fr.m4a"), "wb").write(b"x")
        textos = []
        with mock.patch.object(entregar, "mandar", lambda t: textos.append(t) or True), \
                mock.patch.object(entregar, "mandar_archivo", lambda *a: True):
            entregar.enviar({"id": "abcdefghijk", "titulo": "T", "idiomas": ["fr", "en"], "completos": ["fr"],
                             "doblados": ["fr"]}, CONF, d,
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
                return gemini({"errores": [{"cita": "Atlas Director", "motivo": "«Atlas Manager» traducido"}],
                               "titulo": "Install AtlasOS with Atlas Manager", "descripcion": "Guide https://x.y/z"})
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


class TestRehacer(ConRed):
    def test_rehacer_un_hecho_que_falla_se_queda_hecho(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        v = video()
        principal.guardar({"videos": {v["id"]: {"estado": "hecho", "intentos": 4}}}, ruta)
        avisos = []
        with mock.patch.object(principal, "_guardar_ya", principal.guardar), \
                mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "videos", lambda a, ids: [v]), \
                mock.patch.object(entregar, "mandar", avisos.append), \
                mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                mock.patch.object(fuente, "bajar_audio", lambda *a: (_ for _ in ()).throw(fuente.FalloFuente(
                    "ERROR: Sign in to confirm you're not a bot"))), \
                mock.patch.dict(os.environ, {"YT_PROXY": "x"}):
            self.assertFalse(principal.procesar(CONF, ruta, v["id"], d, a_mano=True, registro=lambda *_: None))
        x = principal.cargar(ruta)["videos"][v["id"]]
        self.assertEqual((x["estado"], x["intentos"]), ("hecho", 1))
        self.assertNotIn("rehaciendo", x)
        self.assertIn("no es un robot", avisos[-1])
        self.assertIn("sigue igual", avisos[-1])



class TestAuditoria3(ConRed):
    """Lo que encontró Gemini en la auditoría de 9225423."""

    def test_revisar_con_traduccion_rota_y_gemini_caido_no_lanza(self):
        self.rutas["generativelanguage"] = resp(503)
        r = traducir.revisar(CONF, "fr", "Instalar AtlasOS", "Guía https://x.y/z", {"title": "Instalar AtlasOS",
                                                                                     "description": "x"},
                             lambda *_: None)
        self.assertIsNone(r)

    def test_segunda_pasada_justo_en_el_tope_no_da_fallo_falso(self):
        d = tempfile.mkdtemp()
        veces = {}                                              # 40 frases: tope 2. Fallan 2 en la 1.ª pasada;
                                                                # en la 2.ª, la 3 sigue fallando y la 7 sale

        def tts(t, v, r):
            veces[t] = veces.get(t, 0) + 1
            if t == "frase 3" or (t == "frase 7" and veces[t] <= 3):
                raise RuntimeError("ConnectionClosedBeforeAudio")
            with open(r, "wb") as f:
                f.write(b"x" * 500)
        doblar.TTS = tts
        try:
            with mock.patch("time.sleep", lambda s: None):
                rutas = doblar.sintetizar([f"frase {k}" for k in range(40)], "x", d, simultaneas=1,
                                          registro=lambda *_: None)
        finally:
            doblar.TTS = None
        self.assertIsNone(rutas[3])                             # la que sigue fallando: silencio, no FalloDoblaje
        self.assertEqual(sum(1 for r in rutas if r), 39)

    def _publicar(self, x, hecho, ok_tg, conf=CONF):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        principal.guardar({"videos": {"abcdefghijk": x}}, ruta)
        sal = os.path.join(d, "trabajo", "salida", "abcdefghijk")
        os.makedirs(sal)
        with open(os.path.join(sal, "publicar.json"), "w") as f:
            json.dump({"id": "abcdefghijk", "titulo": "T", "idiomas": ["fr"], "completos": ["fr"]}, f)
        from idiomas import youtube_edicion
        with mock.patch.object(youtube_edicion, "publicar", lambda *a, **k: (hecho, [])), \
                mock.patch.object(entregar, "enviar", lambda *a, **k: ok_tg):
            principal.publicar(conf, ruta, "abcdefghijk", os.path.join(d, "trabajo"), registro=lambda *_: None)
        return principal.cargar(ruta)["videos"]["abcdefghijk"]

    def test_publicar_sin_youtube_y_con_telegram_caido(self):
        conf = json.loads(json.dumps(CONF))
        conf["publicar_en_youtube"] = False                     # (antes: KeyError 'espanol')
        x = self._publicar({"estado": "preparado", "intentos": 1}, None, True, conf)
        self.assertEqual(x["estado"], "hecho")
        vacio = {"espanol": [], "titulos": [], "corregidos": [], "subtitulos": [], "ya_estaban": []}
        # Rehaciendo un vídeo ya hecho y Telegram cae: se queda hecho
        x = self._publicar({"estado": "preparado", "intentos": 1, "rehaciendo": True}, vacio, False)
        self.assertEqual(x["estado"], "hecho")
        self.assertNotIn("rehaciendo", x)
        # Subido bien a YouTube y Telegram cae: hecho (no se repite todo en 1 h)
        x = self._publicar({"estado": "preparado", "intentos": 1}, dict(vacio, titulos=["fr"]), False)
        self.assertEqual(x["estado"], "hecho")
        self.assertIn("Telegram", x["error"])
        # Nada subido y Telegram cae: espera
        x = self._publicar({"estado": "preparado", "intentos": 1}, vacio, False)
        self.assertEqual(x["estado"], "esperando")

    def test_espanol_rechaza_desplazadas_y_traducidas_y_parte_tandas(self):
        fs = [{"id": k, "ini": k, "fin": k + 1, "texto": f"esta es la frase número {k} que dice juan en el vídeo"}
              for k in range(1, 21)]
        fs[4]["texto"] = "ahora vamos a instalar el programa desde cero"
        tandas = []

        def g(url, cab, datos, metodo):
            texto = json.loads(datos)["messages"][1]["content"]
            ids = [int(x.split("]")[0]) for x in texto.split("[")[1:]]
            tandas.append(len(ids))
            if len(ids) > 10:
                return gemini({"frases": []})                   # (vacía: antes se aceptaba)
            out = []
            for i in ids:
                if i == 5:
                    t = "now we are going to install the program from zero"     # traducida al inglés
                elif i == 6:
                    t = "Ahora vamos a instalar el programa desde cero."       # la 5, desplazada a la 6
                else:
                    t = f"Esta es la frase número {i} que dice Juan en el vídeo."
                out.append({"id": i, "texto": t})
            return gemini({"frases": out})
        self.rutas["generativelanguage"] = g
        out = traducir.corregir_espanol(CONF, fs, lambda *_: None)
        self.assertEqual(tandas[0], 20)
        self.assertIn(10, tandas)                               # se partió en dos
        self.assertEqual(out[4]["texto"], fs[4]["texto"])       # la traducida, fuera
        self.assertEqual(out[5]["texto"], fs[5]["texto"])       # la desplazada, fuera
        self.assertEqual(out[0]["texto"], "Esta es la frase número 1 que dice Juan en el vídeo.")

    def test_revisor_sin_cita_real_no_cambia_nada(self):
        es_t, es_d = "Instalar AtlasOS con Atlas Manager", "Guía https://x.y/z"
        actual = {"title": "Install AtlasOS with Atlas Manager", "description": "Guide https://x.y/z"}
        self.rutas["generativelanguage"] = gemini({"errores": [{"cita": "frase que no está", "motivo": "x"}],
                                                   "titulo": "Otro título", "descripcion": "Guide https://x.y/z"})
        self.assertIsNone(traducir.revisar(CONF, "en", es_t, es_d, actual, lambda *_: None))
        self.rutas["generativelanguage"] = gemini({"errores": [{"cita": "with ATLAS manager", "motivo": "y"}],
                                                   "titulo": "Install AtlasOS using Atlas Manager",
                                                   "descripcion": "Guide https://x.y/z"})
        r = traducir.revisar(CONF, "en", es_t, es_d, actual, lambda *_: None)
        self.assertEqual(r["titulo"], "Install AtlasOS using Atlas Manager")
        self.assertIn("with ATLAS manager", r["errores"][0])

    def test_un_idioma_ya_corregido_no_se_revisa_otra_vez(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        principal.guardar({"videos": {"abcdefghijk": {"estado": "hecho", "intentos": 1, "en_youtube": {
            "espanol": ["es"], "corregidos": ["en"]}}}}, ruta)
        v = video(descripcion="Guía https://x.y/z")
        self.rutas["oauth2"] = resp(200, {"access_token": "t", "scope": ESCOPOS})
        self.rutas["/videos?part=snippet,status,localizations"] = resp(200, {"items": [{"id": v["id"], "snippet": {
            "channelId": CONF["canal_id"]}, "status": {"privacyStatus": "public"},
            "localizations": {"en": {"title": "PS5 trick", "description": "Guide https://x.y/z"}}}]})
        self.rutas["generativelanguage"] = gemini({"errores": []})
        env = {"YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN_PRINCIPAL": "c", "YT_PROXY": ""}
        with mock.patch.dict(os.environ, env), mock.patch.object(youtube, "videos", lambda a, ids: [v]), \
                mock.patch.object(principal, "_guardar_ya", principal.guardar), \
                mock.patch.object(fuente, "bajar_audio", lambda *a: self.fail("solo títulos: sin bajar audio")):
            ok = principal.procesar(CONF, ruta, v["id"], os.path.join(d, "t"), ["en"], a_mano=True,
                                    registro=lambda *_: None)
        self.assertTrue(ok)                                     # (sin proxy: solo títulos no lo necesita)
        self.assertFalse([u for u, _ in self.pedidos if "generativelanguage" in u])   # ni una revisión

    def test_idioma_tecnico_y_espanol_colado_y_hashtags(self):
        orig = "Cómo instalar GoldHEN 2.4b18 en PS5 con etaHEN y Payload Manager"
        self.assertTrue(traducir.en_su_idioma("zh-CN", "PS5 GoldHEN 2.4b18 + etaHEN + Payload Manager 教程", orig))
        self.assertTrue(traducir.en_su_idioma("ru", "GoldHEN 2.4b18 на PS5: etaHEN и Payload Manager", orig))
        es = "Cómo instalar AtlasOS desde cero y mejorar tu PC ahora"
        self.assertFalse(traducir.en_su_idioma("id", es.replace("tu PC", "PC kamu"), es))
        self.assertFalse(traducir.en_su_idioma("fr", es + " 🚀", es))
        self.assertTrue(traducir.en_su_idioma("id", "Cara install AtlasOS dari nol untuk para pengguna PC", es))
        self.assertEqual(traducir._hashtags("Paso #1 y #PS5 #Cacharrear\n#PS5教程 https://x.y/#ancla"),
                         ["#Cacharrear", "#PS5"])

    def test_cuota_agotada_corta_y_comparacion_tolerante(self):
        from idiomas import youtube_edicion as ye
        d = tempfile.mkdtemp()
        for c in ("fr", "hi", "zh-CN"):
            open(os.path.join(d, f"subtitulos_{c}.srt"), "w").write("1\n00:00:00,000 --> 00:00:01,000\nx\n")
        posts = []
        self.rutas["oauth2"] = resp(200, {"access_token": "t", "scope": "https://www.googleapis.com/auth/youtube.force-ssl"})
        self.rutas["/videos?"] = resp(200, {"items": [{"id": "abcdefghijk", "snippet": {
            "channelId": CONF["canal_id"], "defaultLanguage": "es-ES"}, "status": {"privacyStatus": "public"}}]})

        def cap(url, cab, datos, metodo):
            if metodo == "POST":
                posts.append(1)
                return resp(403, {"error": {"errors": [{"reason": "quotaExceeded"}]}})
            return resp(200, {"items": []})
        self.rutas["/captions?"] = cap
        with mock.patch.dict(os.environ, {"YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN_IDIOMAS": "e"}):
            hecho, avisos = ye.publicar(CONF, "abcdefghijk", d, ["fr", "hi", "zh-CN"], lambda *_: None)
        self.assertEqual(len(posts), 1)                         # ni una más sabiendo que fallan
        self.assertTrue(any("Cuota" in a for a in avisos))
        # La respuesta del PUT con \r\n, espacios y la clave normalizada: no es «cambiaron traducciones»
        antes = {"zh-CN": {"title": "标题", "description": "a\nb"}}

        def v(url, cab, datos, metodo):
            if metodo == "PUT":
                return resp(200, {"localizations": {"zh-Hans": {"title": "标题 ", "description": "a\r\nb"},
                                                    "fr": {"title": "Titre", "description": "D\r\n"}}})
            return resp(200, {"items": [{"id": "abcdefghijk", "snippet": {"channelId": CONF["canal_id"],
                                         "defaultLanguage": "es-ES"}, "status": {"privacyStatus": "public"},
                                         "localizations": antes}]})
        self.rutas["/videos?"] = v
        puestos, _, avisos, ya = ye.publicar_titulos("t", "abcdefghijk", CONF, {"fr": {"titulo": "Titre",
                                                                                     "descripcion": "D"}})
        self.assertEqual((puestos, avisos), (["fr"], []))

    def test_rescate_con_el_espanol_si_no_se_subio(self):
        d = tempfile.mkdtemp()
        sal = os.path.join(d, "abcdefghijk")
        os.makedirs(sal)
        open(os.path.join(sal, "subtitulos_es.srt"), "w").write("1\n00:00:00,000 --> 00:00:01,000\nhola\n")
        archivos, textos = [], []
        with mock.patch.object(entregar, "mandar", lambda t: textos.append(t) or True), \
                mock.patch.object(entregar, "mandar_archivo",
                                  lambda r, p="": archivos.append(zipfile.ZipFile(r).namelist()) or True):
            entregar.enviar({"id": "abcdefghijk", "titulo": "T", "idiomas": [], "completos": [], "espanol": True},
                            CONF, sal, {"espanol": []})
        self.assertIn("subtitulos_es.srt", archivos[0])
        self.assertIn("Español", textos[0])

    def test_bitrate_y_espera_por_robot(self):
        self.assertEqual(doblar.bitrate_para(1800, CONF["audio"]), "64k")
        self.assertEqual(doblar.bitrate_para(3700, CONF["audio"]), "48k")
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        principal.guardar({"videos": {"abcdefghijk": {"estado": "procesando", "intentos": 1}}}, ruta)
        with mock.patch.object(entregar, "mandar", lambda t: True):
            principal._fallo("abcdefghijk", ruta, "ERROR: Sign in to confirm you're not a bot", CONF, lambda *_: None)
        x = principal.cargar(ruta)["videos"]["abcdefghijk"]
        espera = principal.fecha(x["reintentar_en"]) - principal.fecha(x["actualizado"])
        self.assertEqual(espera.total_seconds(), CONF["pausa_robot_h"] * 3600)


class TestModoOculto(ConRed):
    """Un vídeo en Oculto, pedido a mano: nada de él en el estado, el registro ni GitHub."""

    def test_que_vale_y_que_no(self):
        oc, pr = video(privacidad="unlisted"), video(privacidad="private")
        self.assertEqual(youtube.motivo_no_vale(oc, CONF), "no es público")
        self.assertEqual(youtube.motivo_no_vale(oc, CONF, a_mano=True), "no es público")
        self.assertEqual(youtube.motivo_no_vale(oc, CONF, a_mano=True, permitir_oculto=True), "")
        self.assertIn("ponlo en Oculto", youtube.motivo_no_vale(pr, CONF, a_mano=True, permitir_oculto=True))

    def test_leer_rechaza_oculto_por_defecto_y_privado_siempre(self):
        from idiomas import youtube_edicion as ye
        for priv, permitir, vale in (("unlisted", False, False), ("unlisted", True, True), ("private", True, False)):
            self.rutas["/videos?"] = resp(200, {"items": [{"id": "abcdefghijk", "snippet": {
                "channelId": CONF["canal_id"]}, "status": {"privacyStatus": priv}}]})
            if vale:
                ye.leer("t", "abcdefghijk", CONF, permitir)
            else:
                with self.assertRaises(ye.FalloEdicion):
                    ye.leer("t", "abcdefghijk", CONF, permitir)

    def test_mirar_no_repite_lo_preparado_en_oculto(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        principal.guardar({"desde": "2026-12-01T00:00:00Z", "vistos": [principal.huella_id("abcdefghijk")],
                           "videos": {}}, ruta)
        with mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "subidas", lambda a, n: (CONF["canal_id"], [video()])):
            self.assertEqual(principal.mirar(CONF, ruta, lambda *_: None), "")
        self.assertNotIn("abcdefghijk", json.dumps(principal.cargar(ruta)))

    def test_toca_enmascara_el_oculto(self):
        from idiomas import __main__ as cli
        d = tempfile.mkdtemp()
        evento, salida = os.path.join(d, "ev.json"), os.path.join(d, "out")
        json.dump({"inputs": {"modo": "procesar", "video": "https://youtu.be/oculto00001"}}, open(evento, "w"))
        self.rutas["oauth2"] = resp(200, {"access_token": "t", "scope": ESCOPOS})
        self.rutas["/videos?"] = resp(200, {"items": [{"id": "oculto00001", "snippet": {
            "title": "Título secreto del vídeo", "channelId": CONF["canal_id"], "liveBroadcastContent": "none"},
            "status": {"privacyStatus": "unlisted"}, "contentDetails": {"duration": "PT10M"}}]})
        env = {"GITHUB_EVENT_PATH": evento, "GITHUB_OUTPUT": salida, "GITHUB_ACTIONS": "true", "YT_CLIENT_ID": "a",
               "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN_PRINCIPAL": "c"}
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", ["idiomas", "toca"]), redirect_stdout(buf):
            cli.main()
        self.assertNotIn("oculto00001", open(salida).read())
        self.assertIn("::add-mask::oculto00001", buf.getvalue())
        self.assertIn("::add-mask::Título secreto del vídeo", buf.getvalue())
        # Fuera de los ::add-mask::, ni el id ni el título
        resto = "\n".join(x for x in buf.getvalue().splitlines() if not x.startswith("::add-mask::"))
        self.assertNotIn("oculto00001", resto)
        self.assertNotIn("secreto", resto)

    def test_procesar_y_publicar_un_oculto(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        trabajo = os.path.join(d, "trabajo")
        principal.guardar({"desde": "2026-12-01T00:00:00Z", "vistos": [], "videos": {}}, ruta)
        vid, titulo = "oculto00001", "Título secreto del vídeo"
        locs = {}
        item = {"id": vid, "snippet": {"title": titulo, "description": "https://x.y/z", "channelId": CONF["canal_id"],
                                       "liveBroadcastContent": "none", "publishedAt": "2026-12-20T10:00:00Z",
                                       "defaultLanguage": "es-ES"}, "status": {"privacyStatus": "unlisted"},
                "contentDetails": {"duration": "PT10M"}, "localizations": locs}
        self.rutas["oauth2"] = resp(200, {"access_token": "t", "scope": ESCOPOS})
        puts = []

        def videos_(url, cab, datos, metodo):
            if metodo == "PUT":
                puts.append(json.loads(datos))
                locs.update(json.loads(datos)["localizations"])
                return resp(200, {"localizations": locs})
            return resp(200, {"items": [item]})
        self.rutas["/videos?"] = videos_
        self.rutas["/captions?"] = lambda u, c, dat, m: resp(200, {"id": "c"}) if m == "POST" else resp(200, {"items": []})

        def g(url, cab, datos, metodo):
            m = json.loads(datos)
            texto, sistema = m["messages"][1]["content"], m["messages"][0]["content"]
            if "proofread" in sistema or " for dubbing" in sistema:
                ids = [int(x.split("]")[0]) for x in texto.split("[")[1:]]
                destino = sistema.split(" into ", 1)[1].split(" for dubbing")[0] if " for dubbing" in sistema else ""
                t = ("一二三四五" if "Chinese" in destino else "एक दो तीन चार" if "Hindi" in destino else "раз два три"
                     if "Russian" in destino else "un deux trois" if destino else None)
                return gemini({"frases": [{"id": i, "texto": t or f"Frase número {i - 1} del vídeo con bastantes "
                                                                   "palabras."} for i in ids]})
            c = __import__("re").search(r"\(([\w-]+)\)\n", texto).group(1)
            esc = {"zh-CN": " 中文标题", "hi": " हिंदी शीर्षक", "ar": " عنوان", "ru": " Заголовок"}
            return gemini({"titulo": "Title " + c + esc.get(c, ""), "descripcion": "https://x.y/z"})
        self.rutas["generativelanguage"] = g
        textos_tg = []

        def tg(u, c, dat, m):
            if u.endswith("sendMessage"):
                textos_tg.append(json.loads(dat)["text"])
            return resp(200, {"ok": True})
        self.rutas["api.telegram.org"] = tg

        def doblar_falso(frases, textos, voz, wav, carpeta, conf_audio, salida, registro=print):
            open(salida, "wb").write(b"m4a")
            return salida, []
        segs = [(k * 2.0, k * 2.0 + 1.5, f"Frase número {k} del vídeo con bastantes palabras.") for k in range(8)]
        logs = []
        env = {"YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN_PRINCIPAL": "c",
               "YT_REFRESH_TOKEN_IDIOMAS": "e", "TELEGRAM_ORDENES_TOKEN": "x", "TELEGRAM_CHAT_ID": "-1",
               "YT_PROXY": "http://proxy:8888", "GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "a/b",
               "GITHUB_RUN_ID": "1", "GITHUB_ACTIONS": "true"}
        import io
        from contextlib import redirect_stdout
        salida_std = io.StringIO()
        with mock.patch.dict(os.environ, env), redirect_stdout(salida_std), \
                mock.patch.object(fuente, "bajar_audio", lambda i, c: (logs.append(f"yt-dlp {i}") or "a.m4a")), \
                mock.patch.object(fuente, "a_wav", lambda *a: "o.wav"), \
                mock.patch.object(fuente, "transcribir", lambda *a, **k: segs), \
                mock.patch.object(doblar, "doblar", doblar_falso), \
                mock.patch.object(principal, "_guardar_ya", lambda *a: self.fail("nada al estado")):
            self.assertTrue(principal.procesar(CONF, ruta, vid, trabajo, a_mano=True, oculto=True,
                                               registro=logs.append))
            self.assertTrue(os.path.exists(os.path.join(trabajo, "salida", "_oculto", "publicar.json")))
            self.assertFalse(os.path.exists(os.path.join(trabajo, "salida", vid)))
            self.assertTrue(principal.publicar(CONF, ruta, vid, trabajo, registro=logs.append, oculto=True))
            huella = principal.huella_id(vid)
        self.assertNotEqual(huella, principal.huella_id(vid))   # (con clave: sin YT_CLIENT_SECRET sale otra)
        e = principal.cargar(ruta)
        self.assertEqual(e["videos"], {})
        self.assertEqual(e["vistos"], [huella])
        std = salida_std.getvalue()
        self.assertIn(f"::add-mask::{vid}", std)
        resto = "\n".join(x for x in std.splitlines() if not x.startswith("::add-mask::"))
        self.assertNotIn(vid, resto)
        self.assertNotIn("secreto", resto)
        self.assertNotIn(vid, json.dumps(e))
        registro = "\n".join(str(x) for x in logs if not str(x).startswith("yt-dlp "))
        self.assertNotIn(vid, registro)
        self.assertNotIn("secreto", registro)
        self.assertIn("(oculto)", registro)
        self.assertFalse(os.path.exists(os.path.join(trabajo, "salida", "_oculto")))   # borrado al acabar
        self.assertEqual(len(puts), 1)                          # (subido aunque esté en Oculto)
        self.assertIn(titulo, textos_tg[0])                     # al grupo privado, sí con su título
        self.assertIn("pasarlo a Programado", textos_tg[0])
        self.assertNotIn("actions/runs", textos_tg[0])          # sin enlace al paquete de GitHub

    def test_procesar_un_oculto_que_falla_avisa_sin_estado(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        principal.guardar({"vistos": [], "videos": {}}, ruta)
        v = video(id="oculto00001", titulo="Título secreto del vídeo", privacidad="unlisted")
        avisos, logs = [], []
        with mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "videos", lambda a, ids: [v]), \
                mock.patch.object(entregar, "mandar", avisos.append), \
                mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                mock.patch.object(fuente, "bajar_audio", lambda *a: (_ for _ in ()).throw(fuente.FalloFuente(
                    "ERROR: [youtube] oculto00001: Sign in to confirm you're not a bot"))), \
                mock.patch.dict(os.environ, {"YT_PROXY": "x"}):
            self.assertFalse(principal.procesar(CONF, ruta, v["id"], d, a_mano=True, oculto=True,
                                                registro=logs.append))
        self.assertEqual(principal.cargar(ruta), {"vistos": [], "videos": {}})
        self.assertIn("Título secreto", avisos[-1])
        self.assertIn("no es un robot", avisos[-1])
        self.assertNotIn("oculto00001", "\n".join(logs))


    def test_publico_que_pasa_a_oculto_a_mitad_no_se_pierde_en_silencio(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        principal.guardar({"vistos": [], "videos": {}}, ruta)
        v = video(privacidad="unlisted")
        avisos = []
        with mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "videos", lambda a, ids: [v]), \
                mock.patch.object(entregar, "mandar", avisos.append), \
                mock.patch.object(fuente, "bajar_audio", lambda *a: self.fail("no debía seguir")), \
                mock.patch.dict(os.environ, {"YT_PROXY": "x"}):
            self.assertFalse(principal.procesar(CONF, ruta, v["id"], d, a_mano=True, registro=lambda *_: None))
        self.assertIn("no es público", avisos[-1])               # (pedido como público: se avisa, no se cuela)

    def test_publicar_no_se_fia_del_paquete(self):
        d = tempfile.mkdtemp()
        sal = os.path.join(d, "salida", "abcdefghijk")
        os.makedirs(sal)
        json.dump({"id": "abcdefghijk", "titulo": "T", "oculto": True}, open(os.path.join(sal, "publicar.json"), "w"))
        from idiomas import youtube_edicion
        with mock.patch.object(youtube_edicion, "publicar", lambda *a, **k: self.fail("no debía publicar")):
            self.assertFalse(principal.publicar(CONF, os.path.join(d, "e.json"), "abcdefghijk", d,
                                                registro=lambda *_: None))


class TestRevisionDeLaRevision(unittest.TestCase):
    """Lo que vio la segunda revisión de Opus antes de subir."""

    def test_espanol_sin_traducir_con_una_palabra_china_no_vale(self):
        es = "Cómo INSTALAR AtlasOS en Windows 11 DESDE CERO con Atlas Manager"
        for c, palabra in (("zh-CN", "教程"), ("ru", "Как"), ("hi", "कैसे"), ("ar", "كيف")):
            self.assertFalse(traducir.en_su_idioma(c, es + " " + palabra, es), c)
        self.assertTrue(traducir.en_su_idioma("zh-CN", "如何从零开始在 Windows 11 上安装 AtlasOS | Atlas Manager", es))

    def test_hashtags_tras_puntuacion_china(self):
        self.assertEqual(traducir._hashtags("关注我们！#PS5 #GoldHEN"), ["#GoldHEN", "#PS5"])
        self.assertEqual(traducir._hashtags("#PS5、#GoldHEN"), ["#GoldHEN", "#PS5"])
        self.assertEqual(traducir._hashtags("a&#39;b x/#y"), [])

    def test_cita_de_dos_letras_no_cuenta(self):
        actual = {"title": "Install AtlasOS with the manager", "description": "de la"}
        self.assertEqual(traducir._errores_con_cita([{"cita": "de", "motivo": "x"}], actual), [])
        self.assertEqual(len(traducir._errores_con_cita([{"cita": "the manager", "motivo": "x"}], actual)), 1)

    def test_largo_solo_si_lo_demas_esta_bien(self):
        with self.assertRaises(traducir.Larga):
            traducir._valida("fr", {"titulo": "Titre " * 30, "descripcion": "https://x.y/z"}, "Título", "https://x.y/z")
        try:
            traducir._valida("fr", {"titulo": "Titre " * 30, "descripcion": "sans lien"}, "Título", "https://x.y/z")
        except traducir.Larga:
            self.fail("roto en otra cosa: no es «bueno pero largo»")
        except ia.FalloIA:
            pass

    def test_portugues_de_portugal_no_es_el_de_brasil(self):
        from idiomas import youtube_edicion as ye
        self.assertNotEqual(ye.normal("pt-PT"), ye.normal("pt-BR"))
        self.assertNotEqual(ye.normal("en-GB"), ye.normal("en"))
        self.assertEqual(ye.normal("en-US"), ye.normal("en"))
        self.assertEqual(ye.normal("pt"), ye.normal("pt-BR"))



def _mezclar():
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "herramientas"))
    import mezclar
    return mezclar


class TestParcheGemini(ConRed):
    """El parche integral de Gemini sobre 8a5c525."""

    # --- 1. Concurrencia (A1), orden (M3) y pausa por robot (M4)
    def test_a1_dos_reservas_a_la_vez_gana_la_de_la_rama(self):
        m = _mezclar()
        base = {"videos": {"v": {"estado": "pendiente", "intentos": 0}}}
        mio = {"videos": {"v": {"estado": "procesando", "intentos": 1, "trabajo_id": "B"}}}
        suyo = {"videos": {"v": {"estado": "procesando", "intentos": 1, "trabajo_id": "A"}}}
        self.assertEqual(m.mezclar(base, mio, suyo)["videos"]["v"]["trabajo_id"], "A")

    def test_a1_el_que_pierde_se_retira_y_avisa_si_era_a_mano(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        v = video()
        principal.guardar({"vistos": [], "videos": {v["id"]: {"estado": "pendiente", "intentos": 0}}}, ruta)

        def gano_otro(e, r):                                    # al guardar, la rama ya tenía la reserva de otro
            e["videos"][v["id"]].update(estado="procesando", trabajo_id="otro-1")
            principal.guardar(e, r)
        avisos = []
        with mock.patch.object(principal, "_guardar_ya", gano_otro), mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "videos", lambda a, ids: [v]), mock.patch.object(entregar, "mandar", avisos.append), \
                mock.patch.object(fuente, "bajar_audio", lambda *a: self.fail("no debía bajar nada")), \
                mock.patch.dict(os.environ, {"YT_PROXY": "x"}):
            self.assertIsNone(principal.procesar(CONF, ruta, v["id"], d, a_mano=True, registro=lambda *_: None))
        self.assertIn("ya se está procesando", avisos[-1])

    def test_a1_no_resucita_una_reserva_colgada_ni_pisa_un_rehacer(self):
        m = _mezclar()
        # Colgada de antes (T0) en la base: gana la reserva nueva, no la vieja
        base = {"videos": {"v": {"estado": "procesando", "trabajo_id": "T0"}}}
        mio = {"videos": {"v": {"estado": "procesando", "trabajo_id": "T2"}}}
        suyo = {"videos": {"v": {"estado": "procesando", "trabajo_id": "T0", "actualizado": "2026-12-21T10:00:00Z"}}}
        self.assertEqual(m.mezclar(base, mio, suyo)["videos"]["v"]["trabajo_id"], "T2")
        # Rehacer a mano un vídeo hecho: no lo pisa el «hecho» de la rama
        base = {"videos": {"v": {"estado": "hecho", "actualizado": "2026-12-20T10:00:00Z"}}}
        mio = {"videos": {"v": {"estado": "procesando", "rehaciendo": True, "actualizado": "2026-12-21T10:00:00Z"}}}
        suyo = {"videos": {"v": {"estado": "hecho", "actualizado": "2026-12-21T09:00:00Z"}}}
        self.assertEqual(m.mezclar(base, mio, suyo)["videos"]["v"]["estado"], "procesando")
        # Pero uno que pasa a hecho sigue mandando
        base = {"videos": {"v": {"estado": "procesando"}}}
        mio = {"videos": {"v": {"estado": "esperando", "error": "x"}}}
        suyo = {"videos": {"v": {"estado": "hecho"}}}
        self.assertEqual(m.mezclar(base, mio, suyo)["videos"]["v"]["estado"], "hecho")

    def _procesar_con(self, localizaciones, **kw):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        v = video()
        principal.guardar({"vistos": [], "videos": {}}, ruta)
        avisos = []
        with mock.patch.object(principal, "_guardar_ya", principal.guardar), mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "videos", lambda a, ids: [v]), mock.patch.object(entregar, "mandar", avisos.append), \
                mock.patch.object(youtube, "localizaciones", localizaciones), \
                mock.patch.object(fuente, "bajar_audio", lambda *a: self.fail("no debía bajar nada")), \
                mock.patch.dict(os.environ, {"YT_PROXY": "x"}):
            r = principal.procesar(CONF, ruta, v["id"], d, registro=lambda *_: None, **kw)
        return r, principal.cargar(ruta), avisos

    def test_m3_sin_leer_youtube_no_se_baja_nada(self):
        def falla(*a, **k):
            raise youtube.FalloYouTube("HTTP 500")
        r, e, _ = self._procesar_con(falla)
        self.assertFalse(r)
        self.assertEqual(e["videos"]["abcdefghijk"]["estado"], "esperando")
        r, e, _ = self._procesar_con(lambda *a, **k: None)      # (ya no es público)
        self.assertFalse(r)
        self.assertNotIn("abcdefghijk", e["videos"])

    def test_m4_pausa_por_robot(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        principal.guardar({"vistos": [], "videos": {"a": {"estado": "procesando", "intentos": 1},
                                                   "b": {"estado": "pendiente", "intentos": 0}}}, ruta)
        with mock.patch.object(entregar, "mandar", lambda t: True):
            principal._fallo("a", ruta, "ERROR: Sign in to confirm you're not a bot", CONF, lambda *_: None)
        e = principal.cargar(ruta)
        hasta = principal.fecha(e["pausa_descarga_hasta"])
        self.assertAlmostEqual((hasta - principal.ahora()).total_seconds() / 3600, CONF.get("pausa_robot_h", 8), delta=0.1)
        self.assertEqual(principal.siguiente(e, CONF), "")      # ni el vídeo B mientras dure
        self.assertTrue(principal.siguiente(e, CONF, principal.ahora() + principal.timedelta(hours=9)))
        # La mezcla se queda con la pausa más larga
        m = _mezclar()
        self.assertEqual(m.mezclar({}, {"pausa_descarga_hasta": "2026-12-21T20:00:00Z"},
                                   {"pausa_descarga_hasta": "2026-12-21T22:00:00Z"})["pausa_descarga_hasta"],
                         "2026-12-21T22:00:00Z")
        # Ronda automática: espera; a mano: sí baja
        v = video(id="bbbbbbbbbbb")
        bajadas = []
        with mock.patch.object(principal, "_guardar_ya", principal.guardar), mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "videos", lambda a, ids: [v]), mock.patch.object(entregar, "mandar", lambda t: True), \
                mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                mock.patch.object(fuente, "bajar_audio", lambda *a: bajadas.append(1) or (_ for _ in ()).throw(fuente.FalloFuente("x"))), \
                mock.patch.dict(os.environ, {"YT_PROXY": "x"}):
            self.assertIsNone(principal.procesar(CONF, ruta, v["id"], d, registro=lambda *_: None))
            self.assertEqual(bajadas, [])
            principal.procesar(CONF, ruta, v["id"], d, a_mano=True, registro=lambda *_: None)
            self.assertEqual(bajadas, [1])

    def test_m4_un_oculto_nunca_escribe_la_pausa(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        principal.guardar({"vistos": [], "videos": {}}, ruta)
        v = video(id="oculto00001", privacidad="unlisted", titulo="Título secreto del vídeo")
        with mock.patch.object(youtube, "token_acceso", lambda: "t"), mock.patch.object(youtube, "videos", lambda a, ids: [v]), \
                mock.patch.object(entregar, "mandar", lambda t: True), \
                mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                mock.patch.object(fuente, "bajar_audio", lambda *a: (_ for _ in ()).throw(fuente.FalloFuente(
                    "Sign in to confirm you're not a bot"))), mock.patch.dict(os.environ, {"YT_PROXY": "x"}):
            principal.procesar(CONF, ruta, v["id"], d, a_mano=True, oculto=True, registro=lambda *_: None)
        self.assertEqual(principal.cargar(ruta), {"vistos": [], "videos": {}})

    def test_ytdlp_tiempo_agotado_sin_el_comando(self):
        def lento(cmd, **k):
            raise subprocess.TimeoutExpired(cmd, 5)
        import subprocess
        with mock.patch("shutil.which", lambda x: "/bin/yt-dlp"), mock.patch.dict(os.environ, {"YT_PROXY": "http://10.1.2.3:8888"}), \
                mock.patch("subprocess.run", lento):
            with self.assertRaises(fuente.FalloFuente) as cm:
                fuente.bajar_audio("abcdefghijk", tempfile.mkdtemp())
        self.assertNotIn("10.1.2.3", str(cm.exception))
        self.assertNotIn("abcdefghijk", str(cm.exception))
        self.assertIsNone(cm.exception.__cause__)

    # --- 2. Larga (M1) y tandas (M2)
    def test_m1_largo_va_directo_a_acortar(self):
        llamadas = []
        largo = {"titulo": "शीर्षक", "descripcion": "https://x.y/z\n" + "क" * 1800}

        def g(url, cab, datos, metodo):
            m = json.loads(datos)
            llamadas.append((m["model"], m["messages"][0]["content"][:30]))
            if "You shorten" in m["messages"][0]["content"]:
                return gemini({"titulo": "शीर्षक", "descripcion": "https://x.y/z\nछोटा विवरण"})
            return gemini(largo)
        self.rutas["generativelanguage"] = g
        out = traducir._metadatos_uno(CONF, "Título", "Descripción https://x.y/z", "hi", lambda *_: None)
        self.assertEqual(out["descripcion"], "https://x.y/z\nछोटा विवरण")
        self.assertEqual(len(llamadas), 2)                      # el primer modelo y el acortado: ningún otro
        # En la revisión, igual: un Lite no puede dejarlo luego en «sin errores»
        llamadas.clear()
        actual = {"title": "पुराना", "description": "https://x.y/z पुराना विवरण गलत"}

        def r(url, cab, datos, metodo):
            m = json.loads(datos)
            llamadas.append(m["model"])
            if "You shorten" in m["messages"][0]["content"]:
                return gemini({"titulo": "नया", "descripcion": "https://x.y/z\nनया विवरण"})
            if len(llamadas) == 1:
                return gemini(dict(largo, errores=[{"cita": "गलत", "motivo": "x"}]))
            return gemini({"errores": []})
        self.rutas["generativelanguage"] = r
        x = traducir.revisar(CONF, "hi", "Título", "Descripción https://x.y/z", actual, lambda *_: None)
        self.assertEqual(x["titulo"], "नया")
        self.assertEqual(len(llamadas), 2)

    def test_m1_acortar_prueba_otro_modelo_y_hace_segunda_pasada(self):
        vistos = []

        def g(url, cab, datos, metodo):
            m = json.loads(datos)
            sistema = m["messages"][0]["content"]
            vistos.append((m["model"], "ALL the remaining prose" in sistema))
            if "ALL the remaining prose" in sistema:
                return gemini({"titulo": "शीर्षक", "descripcion": "https://x.y/z\nबहुत छोटा"})
            return gemini({"titulo": "शीर्षक", "descripcion": "https://x.y/z\n" + "क" * 1800})
        self.rutas["generativelanguage"] = g
        out = traducir._acortar(CONF, "hi", {"titulo": "शीर्षक", "descripcion": "x"}, "Título", "D https://x.y/z",
                                lambda *_: None)
        self.assertEqual(out["descripcion"], "https://x.y/z\nबहुत छोटा")
        self.assertGreater(len({m for m, _ in vistos if not _}), 1)   # la 1.ª pasada probó más de un modelo
        self.assertTrue(vistos[-1][1])

    def test_m2_sin_modelos_no_parte_tandas(self):
        fs = [{"id": k, "ini": k, "fin": k + 1, "texto": f"frase número {k} del vídeo de hoy"} for k in range(1, 41)]
        pedidos = []
        self.rutas["generativelanguage"] = lambda u, c, d, m: pedidos.append(1) or resp(503)
        resumen = {}
        traducir.corregir_espanol(CONF, fs, lambda *_: None, resumen=resumen)
        n503 = len(pedidos)
        self.assertEqual(resumen, {"ok": 0, "fallo": 1})       # una tanda, sin partir
        pedidos.clear()
        ia.reiniciar()
        ia.ESTADO["agotados"].update(CONF["ia"]["modelos_texto"])
        self.assertFalse(traducir._puede_partir(CONF, ia.FalloIA("faltan 3 de 40 frases")))
        self.assertTrue(n503 <= 2 * len(CONF["ia"]["modelos_texto"]))

    # --- 3. Español primero y calidad
    def test_espanol_sin_revisar_entero_para_y_a_medias_avisa(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        principal.guardar({"vistos": [], "videos": {}}, ruta)
        v = video()
        segs = [(k * 2.0, k * 2.0 + 1.5, f"Frase número {k} del vídeo con bastantes palabras.") for k in range(8)]
        avisos = []
        with mock.patch.object(principal, "_guardar_ya", principal.guardar), mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "videos", lambda a, ids: [v]), mock.patch.object(entregar, "mandar", avisos.append), \
                mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                mock.patch.object(fuente, "bajar_audio", lambda *a: "a.m4a"), mock.patch.object(fuente, "a_wav", lambda *a: "o.wav"), \
                mock.patch.object(fuente, "transcribir", lambda *a, **k: segs), \
                mock.patch.object(traducir, "corregir_espanol", lambda c, f, r, resumen: resumen.update(ok=0, fallo=1) or f), \
                mock.patch.object(traducir, "frases", lambda *a: self.fail("no debía traducir")), \
                mock.patch.dict(os.environ, {"YT_PROXY": "x"}):
            self.assertFalse(principal.procesar(CONF, ruta, v["id"], d, registro=lambda *_: None))
        self.assertIn("español", principal.cargar(ruta)["videos"][v["id"]]["error"])

    def test_subido_o_ya_estaba_y_telegram_no_miente(self):
        from idiomas import youtube_edicion as ye
        d = tempfile.mkdtemp()
        srt = os.path.join(d, "s.srt")
        open(srt, "w").write("1\n00:00:00,000 --> 00:00:01,000\nhola\n")
        self.assertEqual(ye.publicar_subtitulo("t", "abcdefghijk", "es-ES", srt,
                                               [("es-ES", "standard")]), "ya_estaba")
        self.rutas["upload/youtube"] = resp(200, {"id": "c"})
        self.assertEqual(ye.publicar_subtitulo("t", "abcdefghijk", "es-ES", srt, [], privacidad="public"), "subido")
        textos = []
        sal = os.path.join(d, "abcdefghijk")
        os.makedirs(sal)
        open(os.path.join(sal, "subtitulos_es.srt"), "w").write("x")
        with mock.patch.object(entregar, "mandar", lambda t: textos.append(t) or True), \
                mock.patch.object(entregar, "mandar_archivo", lambda *a: self.fail("nada que mandar a mano")):
            entregar.enviar({"id": "abcdefghijk", "titulo": "T", "idiomas": [], "completos": [], "espanol": True},
                            CONF, sal, dict(ye.vacio(), espanol_ya_estaba=["es"]))
        self.assertNotIn("revisados", textos[0])
        self.assertIn("Ya existía una pista manual en español", textos[0])

    def test_solo_titulos_reconoce_espanol_ya_estaba(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        principal.guardar({"vistos": [], "videos": {"abcdefghijk": {"estado": "hecho", "intentos": 1, "en_youtube": {
            "espanol_ya_estaba": ["es"]}}}}, ruta)
        r, e, _ = None, None, None
        v = video()
        with mock.patch.object(principal, "_guardar_ya", principal.guardar), mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "videos", lambda a, ids: [v]), \
                mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                mock.patch.object(traducir, "metadatos", lambda *a, **k: {}), \
                mock.patch.object(fuente, "bajar_audio", lambda *a: self.fail("no debía bajar nada")), \
                mock.patch.dict(os.environ, {"YT_PROXY": ""}):
            self.assertTrue(principal.procesar(CONF, ruta, v["id"], d, ["en"], a_mano=True, registro=lambda *_: None))

    def test_calidad_varias(self):
        self.assertEqual(fuente.pista_whisper(CONF["glosario_no_traducir"]).count(","), len(CONF["glosario_no_traducir"]) - 1)
        self.assertIn("etaHEN", fuente.pista_whisper(CONF["glosario_no_traducir"]))
        glos = {"atlasos"}
        self.assertFalse(traducir._es_correccion("vale, lo vemos", "ok, we see it", glos))
        self.assertTrue(traducir._es_correccion("vale lo vemos", "Vale, lo vemos.", glos))
        for w in ("TODO", "COMO", "CERO"):
            self.assertFalse(traducir._tecnica(w), w)
        for w in ("USB", "PS5", "GoldHEN", "DNS"):
            self.assertTrue(traducir._tecnica(w), w)
        self.assertIsNone(traducir._id_int("²"))
        self.assertIsNone(traducir._id_int(True))
        self.assertEqual(traducir._id_int("12"), 12)
        self.assertEqual(traducir._largo_titulo_yt("🚀" * 50), 100)
        with self.assertRaises(traducir.Larga):
            traducir._valida("fr", {"titulo": "🚀" * 51, "descripcion": ""}, "Título", "")
        es = "Instalar AtlasOS. Dale a like y suscríbete ya mismo. Cacharrear con Juan. PlayStation 5 Slim."
        malas = traducir.frases_sin_traducir("Install AtlasOS. Dale a like y suscríbete ya mismo. "
                                             "Cacharrear con Juan. PlayStation 5 Slim.", es)
        self.assertEqual(malas, ["Dale a like y suscríbete ya mismo."])
        self.assertTrue(traducir._espanol_en_pt("Veja también a configuración do sistema"))
        self.assertFalse(traducir._espanol_en_pt("Instale o AtlasOS no seu PC e veja a configuração. Feito na España"))
        self.assertFalse(traducir._espanol_en_pt("Agora você pode baixar os arquivos e abrir a pasta"))
        desc_es = "Cómo instalar AtlasOS paso a paso en tu PC con Windows 11 desde cero, sin bloatware y más rápido."
        mixta = "如何从零开始安装系统 paso a paso en tu PC desde cero"       # (30 % de letras chinas)
        self.assertTrue(traducir.en_su_idioma("zh-CN", mixta, desc_es))           # (título: 20 %)
        self.assertFalse(traducir.en_su_idioma("zh-CN", mixta, desc_es, minimo=0.35))

    def test_revisar_rehace_una_descripcion_recortada_y_citas(self):
        es_d = ("En este vídeo te enseño a instalar AtlasOS desde cero en Windows 11, paso a paso, con Atlas Manager, "
                "para que tu PC vaya más rápido y sin bloatware. https://x.y/z")
        corta = {"title": "Install AtlasOS", "description": "Install it. https://x.y/z"}
        self.assertIn("recortada", traducir.problema("en", {"titulo": corta["title"], "descripcion": corta["description"]},
                                                     "Instalar AtlasOS", es_d))
        zh = {"titulo": "安装 AtlasOS", "descripcion": "在本视频中，我将教你从零开始在 Windows 11 上安装 AtlasOS。https://x.y/z"}
        self.assertEqual(traducir.problema("zh-CN", zh, "Instalar AtlasOS", es_d), "")   # (el chino es corto: 15 %)
        actual = {"title": "Установка AtlasOS «быстро»", "description": "Это так"}
        self.assertEqual(len(traducir._errores_con_cita([{"cita": "Это", "motivo": "x"}], actual)), 1)
        self.assertEqual(len(traducir._errores_con_cita([{"cita": '"быстро"', "motivo": "x"}], actual)), 1)

    # --- 4-5. Seguridad
    def test_permiso_estricto_de_la_clave_de_edicion(self):
        from idiomas import youtube_edicion as ye
        self.rutas["oauth2"] = resp(200, {"access_token": "t"})               # (sin «scope»)
        with mock.patch.dict(os.environ, {"YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN_IDIOMAS": "e"}):
            with self.assertRaises(ye.FalloEdicion) as cm:
                ye.token_acceso()
        self.assertIn("force-ssl", str(cm.exception))

    def test_idiomas_raros_sin_texto_libre_en_el_registro(self):
        logs, avisos = [], []
        with mock.patch.object(entregar, "mandar", avisos.append):
            principal.procesar(CONF, "/nada.json", "abcdefghijk", "/tmp", ["fr", "rm -rf /; echo hola"],
                               registro=logs.append)
        self.assertNotIn("echo", " ".join(logs))
        self.assertIn("echo", avisos[0])                        # (a Telegram, que es privado, sí)

    def test_huella_sin_clave_en_github_falla(self):
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "YT_CLIENT_SECRET": ""}):
            with self.assertRaises(RuntimeError):
                principal.huella_id("abcdefghijk")

    def test_ipv6_tapada_sin_tocar_tiempos(self):
        for t in ("00:00:00", "01:23:45", "1:02:33", "x.py:123: error"):
            self.assertEqual(red.sin_urls(t), t)
        for ip in ("2a02:9130:84ab:1::5", "fe80::1", "2001:0db8:85a3:0000:0000:8a2e:0370:7334"):
            self.assertNotIn(ip, red.sin_urls(f"desde {ip} falló"))

    def test_estado_guardar_rapido(self):
        if not shutil.which("git"):
            self.skipTest("sin git")
        import subprocess
        d = tempfile.mkdtemp()
        remoto = os.path.join(d, "remoto.git")
        subprocess.run(["git", "init", "-q", "--bare", remoto], check=True)
        raiz = os.path.join(os.path.dirname(__file__), "..")
        env = dict(os.environ, ESTADO_REMOTO=remoto, GH_TOKEN="x", GITHUB_REPOSITORY="a/b")
        trabajo = os.path.join(d, "t")
        os.makedirs(trabajo)
        subprocess.run(["bash", os.path.join(raiz, "herramientas", "estado.sh"), "traer"], cwd=trabajo, env=env,
                       check=True, capture_output=True)
        e = os.path.join(trabajo, "_estado", "estado.json")
        principal.guardar({"vistos": ["x"], "videos": {}}, e)
        p = subprocess.run(["bash", os.path.join(raiz, "herramientas", "estado.sh"), "guardar", "rapido"], cwd=trabajo,
                           env=env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        out = subprocess.run(["git", "--git-dir", remoto, "show", "estado:estado.json"], capture_output=True, text=True)
        self.assertIn('"x"', out.stdout)
        shutil.rmtree(d, ignore_errors=True)


    # --- Lo que vio la revisión de Opus del parche
    def test_nombres_propios_e_ingles_no_son_espanol_sin_traducir(self):
        es = "Jugamos a Grand Theft Auto San Andreas. Special thanks to all the developers of the scene."
        self.assertEqual(traducir.frases_sin_traducir("We play Grand Theft Auto San Andreas. Special thanks to all the "
                                                      "developers of the scene.", es), [])

    def test_partir_mira_modelo_a_modelo(self):
        self.assertTrue(traducir._puede_partir(CONF, ia.FalloIA("a: HTTP 503; b: respuesta cortada; c: faltan 30 de 65")))
        self.assertFalse(traducir._puede_partir(CONF, ia.FalloIA("a: HTTP 503; b: HTTP 503; c: cupo del día agotado")))

    def test_mezcla_hecho_sin_reserva_y_preparado_no_se_repite(self):
        m = _mezclar()
        x = m.mezclar({"v": {"estado": "pendiente"}}, {"v": {"estado": "procesando", "trabajo_id": "B"}},
                      {"v": {"estado": "hecho"}})["v"]
        self.assertEqual(x["estado"], "hecho")
        self.assertNotIn("trabajo_id", x)
        x = m.mezclar({"v": {"estado": "esperando"}}, {"v": {"estado": "procesando", "trabajo_id": "B"}},
                      {"v": {"estado": "preparado", "trabajo_id": "A"}})["v"]
        self.assertEqual((x["estado"], x["trabajo_id"]), ("preparado", "A"))

    def test_recortada_no_si_ya_va_al_limite_de_bytes(self):
        es = "Explicación muy larga del vídeo. " * 60
        self.assertFalse(traducir.recortada("hi", "छोटा " * 900, es))     # (> 3500 bytes: la acortamos nosotros)
        self.assertTrue(traducir.recortada("hi", "छोटा", es))

    def test_la_pista_de_whisper_no_se_come_frases_de_verdad(self):
        pista = fuente.pista_whisper(CONF["glosario_no_traducir"])
        self.assertFalse(fuente._es_la_pista("Payload Manager con GoldHEN y etaHEN", pista))
        self.assertTrue(fuente._es_la_pista("PS5, PS4, FPKG, PKG, Jailbreak, Exploit", pista))

    def test_ya_estaba_cuenta_como_hecho_si_telegram_cae(self):
        vacio = dict(__import__("idiomas.youtube_edicion", fromlist=["vacio"]).vacio(), espanol_ya_estaba=["es"])
        x = TestAuditoria3._publicar(self, {"estado": "preparado", "intentos": 1}, vacio, False)
        self.assertEqual(x["estado"], "hecho")

    def test_ipv6_tras_dos_puntos(self):
        self.assertNotIn("2001:db8::1", red.sin_urls("addr:2001:db8::1"))

    def test_espanol_a_medias_avisa(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        principal.guardar({"vistos": [], "videos": {}}, ruta)
        v = video()
        segs = [(k * 2.0, k * 2.0 + 1.5, f"Frase número {k} del vídeo con bastantes palabras.") for k in range(8)]
        with mock.patch.object(principal, "_guardar_ya", principal.guardar), mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "videos", lambda a, ids: [v]), mock.patch.object(entregar, "mandar", lambda t: True), \
                mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                mock.patch.object(fuente, "bajar_audio", lambda *a: "a.m4a"), mock.patch.object(fuente, "a_wav", lambda *a: "o.wav"), \
                mock.patch.object(fuente, "transcribir", lambda *a, **k: segs), \
                mock.patch.object(traducir, "corregir_espanol", lambda c, f, r, resumen: resumen.update(ok=1, fallo=1) or f), \
                mock.patch.object(traducir, "metadatos", lambda *a, **k: {}), \
                mock.patch.object(traducir, "frases", lambda *a: [None] * len(segs)), \
                mock.patch.object(doblar, "doblar", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("sin voz"))), \
                mock.patch.dict(os.environ, {"YT_PROXY": "x"}):
            self.assertTrue(principal.procesar(CONF, ruta, v["id"], d, registro=lambda *_: None))
        info = json.load(open(os.path.join(d, "salida", v["id"], "publicar.json")))
        self.assertTrue(any("tanda(s) de la transcripción sin revisar" in a for a in info["avisos"]))



class TestAjustesFinales(ConRed):
    """Los 9 ajustes finales de la revisión de Gemini sobre e4f3fbd."""

    def test_se_retira_si_otro_lo_dejo_preparado(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        v = video()
        principal.guardar({"vistos": [], "videos": {v["id"]: {"estado": "esperando", "intentos": 1}}}, ruta)

        def otro(e, r):
            e["videos"][v["id"]].update(estado="preparado", trabajo_id="otro-1")
            principal.guardar(e, r)
        with mock.patch.object(principal, "_guardar_ya", otro), mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "videos", lambda a, ids: [v]), mock.patch.object(entregar, "mandar", lambda t: True), \
                mock.patch.object(fuente, "bajar_audio", lambda *a: self.fail("no debía bajar")), \
                mock.patch.dict(os.environ, {"YT_PROXY": "x"}):
            self.assertIsNone(principal.procesar(CONF, ruta, v["id"], d, a_mano=True, registro=lambda *_: None))

    def test_sin_falsos_positivos_en_chino_portugues_e_ingles(self):
        es = ("Cómo crear un USB de arranque con Rufus y Ventoy, y montar Docker con Portainer y Jellyfin en tu servidor "
              "casero paso a paso. https://x.y/z")
        zh = "如何使用 Rufus 和 Ventoy 制作启动盘，并在家庭服务器上用 Portainer 部署 Docker 和 Jellyfin。https://x.y/z"
        self.assertEqual(traducir.motivo_mala("zh-CN", "如何制作启动盘", zh, "Cómo crear un USB", es), "")
        self.assertEqual(traducir.frases_sin_traducir("Tutorial completo para configurar Proxmox.",
                                                      "Tutorial completo para configurar Proxmox.", "pt-BR"), [])
        self.assertTrue(traducir.frases_sin_traducir("Veja: Dale like y suscríbete al canal ya.",
                                                     "Dale like y suscríbete al canal ya.", "pt-BR"))
        self.assertEqual(traducir.frases_sin_traducir("No copyright infringement intended.",
                                                      "No copyright infringement intended.", "en"), [])

    def test_guardar_sube_un_commit_que_quedo_sin_subir(self):
        if not shutil.which("git"):
            self.skipTest("sin git")
        d = tempfile.mkdtemp()
        remoto = os.path.join(d, "remoto.git")
        subprocess.run(["git", "init", "-q", "--bare", remoto], check=True)
        raiz = os.path.join(os.path.dirname(__file__), "..")
        sh = os.path.join(raiz, "herramientas", "estado.sh")
        env = dict(os.environ, ESTADO_REMOTO=remoto, GH_TOKEN="x", GITHUB_REPOSITORY="a/b")
        t = os.path.join(d, "t")
        os.makedirs(t)
        subprocess.run(["bash", sh, "traer"], cwd=t, env=env, check=True, capture_output=True)
        e = os.path.join(t, "_estado", "estado.json")
        principal.guardar({"vistos": ["1"], "videos": {}}, e)
        subprocess.run(["bash", sh, "guardar"], cwd=t, env=env, check=True, capture_output=True)
        # Ahora un commit local que no llegó a subir (como tras un «guardar rapido» fallido)
        subprocess.run(["bash", sh, "traer"], cwd=t, env=env, check=True, capture_output=True)
        principal.guardar({"vistos": ["1", "2"], "videos": {}}, e)
        g = ["git", "-C", os.path.join(t, "_estado"), "-c", "user.name=x", "-c", "user.email=x@x"]
        subprocess.run(g + ["add", "estado.json"], check=True)
        subprocess.run(g + ["commit", "-q", "-m", "local"], check=True)
        p = subprocess.run(["bash", sh, "guardar"], cwd=t, env=env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        out = subprocess.run(["git", "--git-dir", remoto, "show", "estado:estado.json"], capture_output=True, text=True)
        self.assertIn('"2"', out.stdout)
        shutil.rmtree(d, ignore_errors=True)

    def test_503_enfria_el_modelo(self):
        golpes = {}

        def g(url, cab, datos, metodo):
            m = json.loads(datos)["model"]
            golpes[m] = golpes.get(m, 0) + 1
            return resp(503) if m == "uno" else gemini({"ok": 1})
        self.rutas["generativelanguage"] = g
        conf = json.loads(json.dumps(CONF))
        conf["ia"]["modelos_texto"] = ["uno", "dos"]
        for _ in range(2):
            ia.pedir(conf, "x", "y", registro=lambda *_: None)
        self.assertEqual(golpes["uno"], 1)

    def test_publicar_arranca_sin_site_packages(self):
        raiz = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        p = subprocess.run([sys.executable, "-B", "-I", "-S", "-c",
                            'import sys; sys.path.insert(0, "."); import idiomas.__main__, idiomas.principal; '
                            'print("numpy" in sys.modules)'], cwd=raiz, capture_output=True, text=True)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "False"), p.stderr)

    def test_ipv6_tras_un_dos_puntos(self):
        for t in ("addr:2001:0db8:85a3:0000:0000:8a2e:0370:7334", "ip :2001:db8:1:2:3:4:5:6"):
            self.assertNotIn("2001", red.sin_urls(t))
        for t in ("00:00:00", "01:23:45", "x.py:123: error"):
            self.assertEqual(red.sin_urls(t), t)

    def test_json_roto_no_frena_los_subtitulos(self):
        from idiomas import youtube_edicion as ye
        d = tempfile.mkdtemp()
        open(os.path.join(d, "titulos_y_descripciones.json"), "w").write("{roto")
        open(os.path.join(d, "subtitulos_fr.srt"), "w").write("1\n00:00:00,000 --> 00:00:01,000\nx\n")
        self.rutas["oauth2"] = resp(200, {"access_token": "t", "scope": ESCOPOS})
        self.rutas["/videos?"] = resp(200, {"items": [{"id": "abcdefghijk", "snippet": {
            "channelId": CONF["canal_id"], "defaultLanguage": "es-ES"}, "status": {"privacyStatus": "public"}}]})
        self.rutas["/captions?"] = lambda u, c, dat, m: resp(200, {"id": "c"}) if m == "POST" else resp(200, {"items": []})
        with mock.patch.dict(os.environ, {"YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN_IDIOMAS": "e"}):
            hecho, avisos = ye.publicar(CONF, "abcdefghijk", d, ["fr"], lambda *_: None)
        self.assertEqual(hecho["subtitulos"], ["fr"])
        self.assertTrue(any("titulos_y_descripciones.json" in a for a in avisos))


    def test_audios_en_un_zip_y_repartidos_si_no_caben(self):
        d = tempfile.mkdtemp()
        sal = os.path.join(d, "_oculto")
        os.makedirs(sal)
        for c in ("fr", "zh-CN", "hi"):
            open(os.path.join(sal, f"audio_{c}.m4a"), "wb").write(os.urandom(700 * 1024))
        info = {"id": "oculto00001", "titulo": "T", "idiomas": ["fr", "zh-CN", "hi"], "completos": ["fr", "zh-CN", "hi"],
                "doblados": ["fr", "zh-CN", "hi"]}
        hecho = dict(__import__("idiomas.youtube_edicion", fromlist=["vacio"]).vacio(), titulos=["fr", "zh-CN", "hi"],
                     subtitulos=["fr", "zh-CN", "hi"])
        zips = []

        def archivo(r, pie=""):
            with zipfile.ZipFile(r) as z:
                zips.append((os.path.basename(r), {i.filename: i.compress_type for i in z.infolist()}))
            return True
        with mock.patch.object(entregar, "mandar", lambda t: True), mock.patch.object(entregar, "mandar_archivo", archivo):
            entregar.enviar(info, CONF, sal, hecho, oculto=True)
        self.assertEqual(len(zips), 1)
        self.assertEqual(zips[0][0], "paquete_oculto.zip")       # (ni el id en el nombre)
        self.assertEqual(set(zips[0][1]), {"audio_fr.m4a", "audio_zh-CN.m4a", "audio_hi.m4a"})
        self.assertEqual(set(zips[0][1].values()), {zipfile.ZIP_STORED})
        self.assertEqual(os.listdir(d), ["_oculto"])            # (el ZIP no se queda en el disco)
        # Con un tope de 1,9 MB caben dos audios por ZIP (el límite es 1 MB como poco): dos paquetes
        zips.clear()
        conf = dict(CONF, telegram_max_mb=1.9)
        with mock.patch.object(entregar, "mandar", lambda t: True), mock.patch.object(entregar, "mandar_archivo", archivo):
            entregar.enviar(info, conf, sal, hecho, oculto=True)
        self.assertEqual([z[0] for z in zips], ["paquete_oculto_1.zip", "paquete_oculto_2.zip", "paquete_oculto_3.zip"]
                         if len(zips) == 3 else ["paquete_oculto_1.zip", "paquete_oculto_2.zip"])
        self.assertEqual(sum(len(z[1]) for z in zips), 3)



class TestRespaldoYSoloTitulos(ConRed):
    def test_groq_si_gemini_esta_saturado_pero_no_con_larga(self):
        llamadas = []

        def g(url, cab, datos, metodo):
            llamadas.append(("groq" if "groq" in url else "gemini", json.loads(datos)["model"]))
            return resp(503) if "generativelanguage" in url else gemini({"ok": 1})
        self.rutas["generativelanguage"] = g
        self.rutas["api.groq.com"] = g
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "g", "GROQ_API_KEY": "q"}):
            self.assertEqual(ia.pedir(CONF, "x", "y", registro=lambda *_: None), {"ok": 1})
            self.assertEqual(llamadas[-1], ("groq", CONF["ia"]["modelos_respaldo"][0]))
            # Un borrador largo (parar) va a acortarse, nunca a Groq
            ia.reiniciar()
            llamadas.clear()
            self.rutas["generativelanguage"] = lambda u, c, d, m: llamadas.append("gemini") or gemini({"x": 1})

            def largo(o):
                raise traducir.Larga("título de más de 100 caracteres", parar=True)
            with self.assertRaises(traducir.Larga):
                ia.pedir(CONF, "x", "y", validar=largo, registro=lambda *_: None)
            self.assertEqual(llamadas, ["gemini"])

    def test_sin_think(self):
        self.assertEqual(ia.extraer_json('<think>{"no": 1} pienso…</think>\n{"si": 2}'), {"si": 2})

    def test_solo_titulos_forzado_ni_proxy_ni_audio(self):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        principal.guardar({"vistos": [], "videos": {}}, ruta)
        v = video(id="oculto00001", privacidad="unlisted", titulo="Título secreto del vídeo")
        pedidos = []
        with mock.patch.object(youtube, "token_acceso", lambda: "t"), mock.patch.object(youtube, "videos", lambda a, ids: [v]), \
                mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                mock.patch.object(traducir, "metadatos", lambda c, t, de, idi, r, m=None: pedidos.append(idi) or {}), \
                mock.patch.object(fuente, "bajar_audio", lambda *a: self.fail("no debía bajar")), \
                mock.patch.object(fuente, "transcribir", lambda *a, **k: self.fail("no debía transcribir")), \
                mock.patch.dict(os.environ, {"YT_PROXY": ""}):
            self.assertTrue(principal.procesar(CONF, ruta, v["id"], d, ["fr", "hi", "ru"], a_mano=True, oculto=True,
                                               registro=lambda *_: None, forzar_solo_titulos=True))
        self.assertEqual(pedidos, [["fr", "hi", "ru"]])

    def test_frances_sin_falso_positivo(self):
        es = "Tutoriel de la scène PS5 en un clic. Dale like y suscríbete al canal para más vídeos."
        self.assertEqual(traducir.frases_sin_traducir("Tutoriel de la scène PS5 en un clic.", es, "fr"), [])
        self.assertTrue(traducir.frases_sin_traducir("Dale like y suscríbete al canal para más vídeos.", es, "fr"))



class TestPotGroqYAutorreparacion(ConRed):
    def test_ytdlp_con_y_sin_pot_provider(self):
        cmds = []

        class P:
            returncode, stdout, stderr = 0, "", ""
        with mock.patch.object(fuente.shutil, "which", lambda x: "/usr/bin/" + x), \
                mock.patch.object(fuente.subprocess, "run", lambda c, **k: cmds.append(c) or P()):
            with mock.patch.dict(os.environ, {"YT_PROXY": "http://100.1.2.3:8888", "YT_POT_URL": "http://100.1.2.3:4416"}):
                fuente._ytdlp(["x"])
            with mock.patch.dict(os.environ, {"YT_PROXY": "http://100.1.2.3:8888", "YT_POT_URL": ""}):
                fuente._ytdlp(["x"])
        arg = cmds[0][cmds[0].index("--extractor-args") + 1]
        self.assertTrue(arg.startswith("youtubepot-bgutilhttp:base_url=http://127.0.0.1:"))   # (el puente local)
        self.assertNotIn("100.1.2.3", arg)
        self.assertEqual(cmds[0][cmds[0].index("--proxy") + 1], "http://100.1.2.3:8888")   # (el proxy, siempre)
        self.assertNotIn("--extractor-args", cmds[1])

        def lento(c, **k):
            raise fuente.subprocess.TimeoutExpired(c, 1)
        with mock.patch.object(fuente.shutil, "which", lambda x: "/usr/bin/" + x), \
                mock.patch.object(fuente.subprocess, "run", lento), \
                mock.patch.dict(os.environ, {"YT_PROXY": "http://100.1.2.3:8888", "YT_POT_URL": "http://100.1.2.3:4416"}):
            with self.assertRaises(fuente.FalloFuente) as ctx:
                fuente._ytdlp(["x"])
        self.assertNotIn("100.1.2.3", str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)

    def test_sin_respaldo_falla_y_con_respaldo_salta_sin_dormir(self):
        self.rutas["generativelanguage"] = resp(503)
        self.rutas["api.groq.com"] = gemini({"ok": 1})
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "q"}):
            with self.assertRaises(ia.FalloIA):
                ia.pedir(CONF, "x", "y", registro=lambda *_: None, usar_respaldo=False)
            # Ahora todos los Gemini están enfriando: directo a Groq, sin ningún time.sleep
            self.assertTrue(all(ia.ESTADO["enfria"].get(m, 0) > time.time() for m in CONF["ia"]["modelos_texto"]))
            self.pedidos.clear()
            dormidos = []
            with mock.patch("time.sleep", dormidos.append):
                self.assertEqual(ia.pedir(CONF, "x", "y", registro=lambda *_: None), {"ok": 1})
            self.assertEqual(dormidos, [])
            self.assertTrue(all("groq" in u for u, _ in self.pedidos))

    def test_clave_de_google_mala_y_groq_vivo(self):
        ia.ESTADO["clave_mal"] = True
        llamados = []

        def pedir_largo(conf, s, c, validar=None, **k):
            validar({"titulo": "x" * 120, "descripcion": "Hola"})
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "q"}), mock.patch.object(ia, "pedir", pedir_largo), \
                mock.patch.object(traducir, "_acortar", lambda *a, **k: llamados.append(1) or {
                    "titulo": "Titre", "descripcion": "Bonjour"}):
            self.assertEqual(traducir._metadatos_uno(CONF, "Título", "Hola", "fr", lambda *_: None)["titulo"], "Titre")
        self.assertEqual(llamados, [1])
        # frases(): una tanda que no sale se parte (Groq sigue vivo)
        lista = [{"id": i, "ini": i, "fin": i + 2, "texto": f"frase número {i} del vídeo"} for i in range(1, 13)]
        logs = []

        def falla(*a, **k):
            raise ia.FalloIA("openai/gpt-oss-120b: respuesta cortada (se acabaron los tokens)")
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "q"}), mock.patch.object(ia, "pedir", falla):
            with self.assertRaises(ia.FalloIA):            # (ninguna sale, pero antes se parte)
                traducir.frases(CONF, lista, "fr", logs.append)
        self.assertTrue(any("la parto en dos" in x for x in logs))
        # Las dos claves rechazadas: no se parte nada
        ia.ESTADO["clave_mal_respaldo"] = True
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "q"}):
            self.assertTrue(ia.sin_claves(CONF))
            self.assertFalse(traducir._puede_partir(CONF, ia.FalloIA("x: respuesta cortada")))

    def test_429_de_groq_y_razonamiento_corto(self):
        cuerpos, dormidos = [], []
        veces = {"n": 0}

        def groq(url, cab, datos, metodo):
            cuerpos.append(json.loads(datos))
            veces["n"] += 1
            if veces["n"] == 1:
                return resp(429, {"error": {"message": "Rate limit reached. Please try again in 32.5s."}})
            return gemini({"ok": 1})
        self.rutas["api.groq.com"] = groq
        conf = dict(CONF, ia=dict(CONF["ia"], modelos_respaldo=["openai/gpt-oss-120b", "qwen/qwen3.8-27b"]))
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "q", "GEMINI_API_KEY": ""}), \
                mock.patch("time.sleep", dormidos.append):
            self.assertEqual(ia.pedir(conf, "x", "y", registro=lambda *_: None), {"ok": 1})
            self.assertIn(32.5, dormidos)
            self.assertEqual(cuerpos[0]["reasoning_effort"], "low")
            ia.reiniciar()
            cuerpos.clear()
            ia._llamar(conf, "qwen/qwen3.8-27b", [{"role": "user", "content": "y"}], 1000)
        self.assertNotIn("reasoning_effort", cuerpos[0])

    def test_frances_il_y_a_y_tu_es(self):
        es = "Hay que reiniciar la consola. Y luego entras en el menú para configurar todo el sistema."
        self.assertEqual(traducir.frases_sin_traducir("Il y a une console et tu es dans le menu principal.", es, "fr"), [])
        self.assertTrue(traducir.frases_sin_traducir("Y luego entras en el menú para configurar todo el sistema.", es,
                                                     "fr"))

    def test_telegram_ya_en_la_lista_y_como_completar(self):
        d = tempfile.mkdtemp()
        open(os.path.join(d, "audio_fr.m4a"), "wb").write(b"x" * 10)
        textos = []
        info = {"id": "abcdefghijk", "titulo": "Truco", "idiomas": ["fr", "hi", "en"], "completos": ["fr"],
                "doblados": ["fr"]}
        hecho = dict(youtube_edicion.vacio(), subtitulos_ya_estaban=["fr"])
        with mock.patch.object(entregar, "mandar", lambda t, **k: textos.append(t) or True), \
                mock.patch.object(entregar, "_mandar_archivo", lambda *a, **k: True, create=True):
            try:
                entregar.enviar(info, CONF, d, hecho)
            except Exception:  # noqa: BLE001 (el ZIP no importa aquí)
                pass
        self.assertIn("Francés", textos[0])
        self.assertIn("ábrelo (ya está en la lista)", textos[0])
        self.assertIn("🔁 Para completar lo que faltó: idiomas=en,fr,hi", textos[0])
        # Solo títulos que faltan (sin subtítulos pendientes)
        textos.clear()
        info2 = dict(info, idiomas=["en", "pt-BR"], completos=[], doblados=[], solo_titulos=True)
        with mock.patch.object(entregar, "mandar", lambda t, **k: textos.append(t) or True):
            entregar.enviar(info2, CONF, d, dict(youtube_edicion.vacio(), titulos=["en"]))
        self.assertIn("idiomas=pt-BR · solo_titulos=sí", textos[0])
        shutil.rmtree(d, ignore_errors=True)

    def test_autorreparacion_de_titulos(self):
        from idiomas import __main__ as cli
        d = tempfile.mkdtemp()
        ruta, trabajo = os.path.join(d, "estado.json"), os.path.join(d, "trabajo")
        vid = "abcdefghijk"
        principal.guardar({"vistos": [vid], "desde": "x", "videos": {vid: {
            "estado": "preparado", "titulo": "Truco", "publicado": "2026-12-20T10:00:00Z", "intentos": 1}}}, ruta)

        def paquete(idiomas):
            os.makedirs(os.path.join(trabajo, "salida", vid), exist_ok=True)
            with open(os.path.join(trabajo, "salida", vid, "publicar.json"), "w") as f:
                json.dump({"id": vid, "titulo": "Truco", "idiomas": idiomas, "completos": [], "doblados": [],
                           "oculto": False, "solo_titulos": True}, f)

        def publicar_con(titulos):
            with mock.patch.object(youtube_edicion, "publicar",
                                   lambda *a, **k: (dict(youtube_edicion.vacio(), titulos=titulos), [])), \
                    mock.patch.object(entregar, "enviar", lambda *a, **k: True), \
                    mock.patch.object(principal, "_enlace_artefacto", lambda: ""):
                return principal.publicar(CONF, ruta, vid, trabajo, registro=lambda *_: None)
        paquete(list(CONF["idiomas"]))
        self.assertTrue(publicar_con([c for c in CONF["idiomas"] if c not in ("fr", "hi")]))
        x = principal.cargar(ruta)["videos"][vid]
        self.assertEqual((x["estado"], x["pendientes_titulos"]), ("esperando", ["fr", "hi"]))
        # Pasada la hora, con pausa de descargas: la ronda sí lo elige (no baja nada)
        e = principal.cargar(ruta)
        e["pausa_descarga_hasta"] = principal.iso(principal.ahora() + principal.timedelta(hours=5))
        principal.guardar(e, ruta)
        luego = principal.ahora() + principal.timedelta(hours=2)
        self.assertEqual(principal.siguiente(principal.cargar(ruta), CONF, luego), vid)
        # «toca» de la ronda: solo_titulos=1 (sin Tailscale, proxy ni ffmpeg)
        salida = os.path.join(d, "out")
        with mock.patch.object(principal, "mirar", lambda conf, r, registro=print: vid), \
                mock.patch.dict(os.environ, {"GITHUB_OUTPUT": salida, "GITHUB_EVENT_PATH": ""}), \
                mock.patch.object(sys, "argv", ["idiomas", "toca", f"--estado={ruta}"]):
            cli.main()
        self.assertEqual(open(salida).read(), f"video={vid}\nsolo_titulos=1\n")
        # procesar de la ronda: solo fr e hi, sin proxy ni audio
        e = principal.cargar(ruta)
        e["videos"][vid]["reintentar_en"] = None
        principal.guardar(e, ruta)
        pedidos = []
        v = video(id=vid)
        with mock.patch.object(youtube, "token_acceso", lambda: "t"), mock.patch.object(youtube, "videos", lambda a, i: [v]), \
                mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                mock.patch.object(traducir, "metadatos", lambda c, t, de, idi, r, m=None: pedidos.append(idi) or {
                    k: {"titulo": "T", "descripcion": "D"} for k in idi}), \
                mock.patch.object(fuente, "bajar_audio", lambda *a: self.fail("no debía bajar")), \
                mock.patch.dict(os.environ, {"YT_PROXY": ""}):
            self.assertTrue(principal.procesar(CONF, ruta, vid, trabajo, None, a_mano=False, registro=lambda *_: None,
                                               forzar_solo_titulos=True))
        self.assertEqual(pedidos, [["fr", "hi"]])
        self.assertTrue(publicar_con(["fr", "hi"]))
        x = principal.cargar(ruta)["videos"][vid]
        self.assertEqual(x["estado"], "hecho")
        self.assertNotIn("pendientes_titulos", x)
        shutil.rmtree(d, ignore_errors=True)



class TestPotToken(unittest.TestCase):
    def _con(self, respuesta):
        import io
        import urllib.error
        import urllib.request
        pedidas = []

        class R(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class Op:
            def open(self, pet, timeout=None):
                pedidas.append((pet.full_url, pet.get_method(), pet.data, timeout))
                if isinstance(respuesta, int):
                    raise urllib.error.HTTPError(pet.full_url, respuesta, "x", {},
                                                 io.BytesIO(b'{"error": "EROFS: read-only file system"}'))
                return R(respuesta)
        manejadores = []
        with mock.patch.object(urllib.request, "build_opener", lambda *h: manejadores.extend(h) or Op()), \
                mock.patch.dict(os.environ, {"YT_POT_URL": "http://100.9.9.9:4416"}):
            out = principal._pot_token()
        return out, pedidas, manejadores

    def test_get_pot_con_token_sin_proxy_y_sin_fugas(self):
        out, pedidas, manejadores = self._con(b'{"poToken": "SECRETO123", "contentBinding": "x"}')
        self.assertEqual(out, "")
        self.assertEqual(pedidas, [("http://100.9.9.9:4416/get_pot", "POST", b"{}", 30)])
        self.assertEqual(manejadores[0].proxies, {})                  # (directo, sin el proxy de YouTube)
        self.assertEqual(self._con(b'{"poToken": ""}')[0], "respuesta sin poToken")
        out, _, _ = self._con(500)
        self.assertEqual(out, "HTTP 500 (EROFS: read-only file system)")
        self.assertNotIn("100.9.9.9", out)



class TestPuentePot(unittest.TestCase):
    def test_puente_quita_el_proxy_y_cuenta(self):
        import http.server
        import threading
        import urllib.request
        recibidos = []

        class Falso(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _responder(self, codigo, datos):
                self.send_response(codigo)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(datos)))
                self.end_headers()
                self.wfile.write(datos)

            def do_GET(self):
                recibidos.append(("GET", self.path, None))
                self._responder(200, b'{"version": "1"}')

            def do_POST(self):
                cuerpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                recibidos.append(("POST", self.path, cuerpo))
                self._responder(200, b'{"poToken": "TOK", "contentBinding": "abc"}')
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Falso)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        destino = f"http://127.0.0.1:{srv.server_address[1]}"
        stats = {}
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with fuente._puente_pot(destino, stats) as local:
                self.assertTrue(local.startswith("http://127.0.0.1:"))
                self.assertNotEqual(local, destino)
                with op.open(local + "/ping", timeout=10) as r:
                    self.assertEqual((r.status, json.loads(r.read())), (200, {"version": "1"}))
                pet = urllib.request.Request(local + "/get_pot", method="POST", headers={"Content-Type": "application/json"},
                                             data=json.dumps({"content_binding": "abc",
                                                              "proxy": "http://100.64.0.1:8888"}).encode())
                with op.open(pet, timeout=10) as r:
                    self.assertEqual(json.loads(r.read())["poToken"], "TOK")
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual(recibidos[0], ("GET", "/ping", None))
        self.assertEqual(recibidos[1], ("POST", "/get_pot", {"content_binding": "abc"}))   # sin «proxy»
        self.assertEqual(stats, {"pings": 1, "pedidos": 1, "proxy_quitado": 1, "tokens_ok": 1})
        with fuente._puente_pot("") as local:
            self.assertEqual(local, "")

    def test_puente_con_el_omv_caido_da_502(self):
        import urllib.error
        import urllib.request
        stats = {}
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with fuente._puente_pot("http://127.0.0.1:9", stats) as local:
            pet = urllib.request.Request(local + "/get_pot", method="POST", data=b'{"proxy": "x"}',
                                         headers={"Content-Type": "application/json"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                op.open(pet, timeout=20)
        self.assertEqual(ctx.exception.code, 502)
        self.assertEqual(stats, {"pings": 0, "pedidos": 1, "proxy_quitado": 1, "tokens_ok": 0})


    def test_lineas_pot_sin_direcciones_ni_tokens(self):
        tok = "MnQxAbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abc"
        salida = "\n".join([
            "[debug] yt-dlp version 2026.12.01",
            "[debug] [youtube] [pot] PO Token Providers: bgutil:http-1.2.3 (external), bgutil:script-1.2.3 (external)",
            "[debug] [youtube] [pot:bgutil:http] Using base_url http://127.0.0.1:41234 via proxy http://100.64.0.1:8888",
            f"[debug] [youtube] [pot] Fetched gvs PO Token for mweb client: {tok}",
            "[youtube] abcdefghijk: Downloading webpage",
        ] + [f"[debug] [pot] línea {i}" for i in range(10)])
        out = fuente.lineas_pot(salida)
        self.assertEqual(len(out), 6)
        self.assertIn("PO Token Providers: bgutil:http-1.2.3", out[0])
        juntas = " ".join(out)
        self.assertNotIn(tok, juntas)
        self.assertIn("<token>", juntas)
        for x in ("100.64.0.1", "127.0.0.1", "http://"):
            self.assertNotIn(x, juntas)
        self.assertFalse(any("Downloading webpage" in x for x in out))

    def test_diagnostico_aviso_si_no_hay_token(self):
        class P:
            returncode, stdout = 0, ""
            stderr = "[debug] [youtube] [pot] PO Token Providers: bgutil:http-1.2.3 (external)"

        def ytdlp(args, timeout=0, stats_pot=None):
            stats_pot.update(pings=1, pedidos=0, proxy_quitado=0, tokens_ok=0)
            return P()
        impresas = []
        with mock.patch.object(fuente, "_ytdlp", ytdlp), mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"localizations": {}, "default_language": "",
                                                                               "default_audio_language": ""}), \
                mock.patch.dict(os.environ, {"YT_PROXY": "http://100.1.2.3:8888", "YT_POT_URL": "http://100.1.2.3:4416"}), \
                mock.patch("builtins.print", impresas.append):
            nombre = "yt-dlp + PO token (sin descargar)"
            with mock.patch.object(principal, "_probar", lambda n, f: n != nombre or self._en(f, impresas)):
                principal.diagnostico(CONF, "abcdefghijk", parte="resto")
        linea = next(x for x in impresas if "pings" in x)
        self.assertTrue(linea.startswith("⚠️"))
        self.assertIn("pings: 1", linea)
        self.assertIn("PO Token Providers: bgutil:http-1.2.3", linea)

    def _en(self, f, impresas):
        try:
            impresas.append("✅ " + f())
        except principal.Aviso as ex:
            impresas.append("⚠️ " + str(ex))
        return True



RAIZ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


def _leer_repo(*partes):
    with open(os.path.join(RAIZ, *partes), encoding="utf-8") as f:
        return f.read()


class TestMejoras22Dic(ConRed):
    def test_clave_de_edicion_en_su_trabajo_aislado(self):
        import yaml
        wf = yaml.safe_load(_leer_repo(".github", "workflows", "idiomas.yml"))
        diag = wf["jobs"]["diagnostico"]
        aparte = wf["jobs"]["diagnostico_edicion"]
        self.assertNotIn("YT_REFRESH_TOKEN_IDIOMAS", json.dumps(diag))
        pasos = json.dumps(aparte["steps"])
        self.assertIn("YT_REFRESH_TOKEN_IDIOMAS", pasos)
        for no in ("pip install", "yt-dlp", "edge-tts", "tailscale", "instalar.sh"):
            self.assertNotIn(no, pasos)
        self.assertIn("python -B -I -S", pasos)
        self.assertIn("git status --porcelain --ignored", pasos)
        self.assertIn("rm -rf idiomas/__pycache__", pasos)

    def test_estado_sh_sin_token_en_la_config_y_una_sola_cabecera(self):
        import subprocess
        sh_txt = _leer_repo("herramientas", "estado.sh")
        self.assertNotIn("x-access-token:${GH_TOKEN", sh_txt)
        self.assertIn('GIT_CONFIG_VALUE_0=""', sh_txt)
        d = tempfile.mkdtemp()
        remoto = os.path.join(d, "remoto.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "estado", remoto], check=True)
        trabajo = os.path.join(d, "t")
        os.makedirs(trabajo)
        shutil.copytree(os.path.join(RAIZ, "herramientas"), os.path.join(trabajo, "herramientas"))
        env = dict(os.environ, ESTADO_REMOTO=remoto, GH_TOKEN="ghs_SECRETO123")

        def sh(*a):
            return subprocess.run(["bash", "herramientas/estado.sh", *a], cwd=trabajo, env=env,
                                  capture_output=True, text=True)
        self.assertEqual(sh("traer").returncode, 0)
        with open(os.path.join(trabajo, "_estado", "estado.json"), "w") as f:
            json.dump({"a": 1}, f)
        self.assertEqual(sh("guardar").returncode, 0)
        config = open(os.path.join(trabajo, "_estado", ".git", "config")).read()
        self.assertNotIn("SECRETO", config)
        self.assertNotIn("x-access-token", config)
        shutil.rmtree(d, ignore_errors=True)

    def test_salida_github_sin_saltos_de_linea(self):
        ruta = os.path.join(tempfile.mkdtemp(), "out")
        with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": ruta}):
            principal.salida_github("video", "abc\nsolo_titulos=1\r\nx")
            principal.salida_github("vacio", "")
        self.assertEqual(open(ruta).read(), "video=abc solo_titulos=1 x\nvacio=\n")

    def test_fuente_ids_guiones_y_puente_estricto(self):
        import http.client
        import urllib.error
        import urllib.request
        with self.assertRaises(fuente.FalloFuente):
            fuente.bajar_audio("--exec=x", tempfile.mkdtemp())
        cmds = []

        class P:
            returncode, stdout, stderr = 0, "", ""
        with mock.patch.object(fuente.shutil, "which", lambda x: "/usr/bin/" + x), \
                mock.patch.object(fuente.subprocess, "run", lambda c, **k: cmds.append(c) or P()), \
                mock.patch.dict(os.environ, {"YT_PROXY": "http://100.1.2.3:8888", "YT_POT_URL": ""}):
            fuente._ytdlp(["-f", "b", "https://www.youtube.com/watch?v=abcdefghijk"])
        self.assertEqual(cmds[0][-2:], ["--", "https://www.youtube.com/watch?v=abcdefghijk"])
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with fuente._puente_pot("http://127.0.0.1:9", {}) as local:
            with self.assertRaises(urllib.error.HTTPError) as c1:
                op.open(local + "/otra_cosa", timeout=10)
            con = http.client.HTTPConnection("127.0.0.1", int(local.rsplit(":", 1)[1]), timeout=10)
            con.putrequest("POST", "/get_pot")
            con.putheader("Content-Length", str(1024 * 1024 + 1))
            con.endheaders()
            codigo = con.getresponse().status
            con.close()
        self.assertEqual((c1.exception.code, codigo), (404, 413))

    def test_versiones_fijas(self):
        sh = _leer_repo("herramientas", "instalar.sh")
        wf = _leer_repo(".github", "workflows", "idiomas.yml")
        for t in (sh, wf):
            self.assertIn('"bgutil-ytdlp-pot-provider==2.0.2"', t)
            self.assertIn('"edge-tts==7.4.2"', t)
            self.assertIn('-U "yt-dlp[default,curl-cffi]"', t)
            self.assertNotRegex(t, r"-U [^\n]*(edge-tts|bgutil)")
        self.assertNotIn("8a5c525", _leer_repo(".gitignore"))

    def test_cuota_de_gemini_pasa_de_una_ronda_a_otra(self):
        from datetime import datetime, timezone
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        principal.guardar({"vistos": [], "videos": {}}, ruta)
        m = CONF["ia"]["modelos_texto"][0]
        self.rutas["generativelanguage"] = resp(429, {"error": {"message": "Quota exceeded ... per day"}})
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "g", "GROQ_API_KEY": ""}):
            with self.assertRaises(ia.FalloIA):
                ia.pedir(dict(CONF, ia=dict(CONF["ia"], modelos_texto=[m])), "x", "y", registro=lambda *_: None,
                         modelos=[m])
        self.assertIn(m, ia.CUOTA["agotados"])
        e = principal.cargar(ruta)
        principal.guardar(e, ruta)
        guardado = json.load(open(ruta))["cuota_gemini"]
        self.assertEqual(guardado, {"dia_pt": ia.dia_pt(), "agotados": [m]})
        # Ronda nueva (otro proceso): sin pedirlo, ya sabe que está gastado
        ia.reiniciar()
        principal.cargar(ruta)
        self.assertIn(m, ia.ESTADO["agotados"])
        # Otro día de California: se olvida
        ia.reiniciar()
        manana = datetime(2099, 1, 1, 20, tzinfo=timezone.utc)
        ia.cuota_cargar(json.load(open(ruta)), manana)
        self.assertNotIn(m, ia.ESTADO["agotados"])
        e = json.load(open(ruta))
        ia.cuota_guardar(e, manana)
        self.assertNotIn("cuota_gemini", e)
        shutil.rmtree(d, ignore_errors=True)

    def test_mezcla_de_cuota_gemini(self):
        hoy = {"dia_pt": "2026-12-22", "agotados": ["a"]}
        otro = {"dia_pt": "2026-12-22", "agotados": ["b"]}
        ayer = {"dia_pt": "2026-12-21", "agotados": ["z"]}
        base = {"cuota_gemini": ayer}
        self.assertEqual(_mezclar().mezclar(base, {"cuota_gemini": hoy}, {"cuota_gemini": otro})["cuota_gemini"],
                         {"dia_pt": "2026-12-22", "agotados": ["a", "b"]})
        self.assertEqual(_mezclar().mezclar(base, {"cuota_gemini": hoy}, {"cuota_gemini": ayer})["cuota_gemini"], hoy)
        self.assertEqual(_mezclar().mezclar(base, {}, {"cuota_gemini": hoy}).get("cuota_gemini"), hoy)
        self.assertNotIn("cuota_gemini", _mezclar().mezclar({"cuota_gemini": hoy}, {}, {"cuota_gemini": hoy}))

    def test_doblaje_decodifica_en_paralelo_y_coloca_en_orden(self):
        import threading
        hilos, juntos = set(), threading.Barrier(2, timeout=5)

        def decodificar(mp3, tasa):
            hilos.add(threading.get_ident())
            if mp3 in ("c0.mp3", "c1.mp3"):           # (las dos primeras solo siguen si van a la vez)
                juntos.wait()
            return mp3 + ".wav"
        tasa = 1000
        frases = [{"ini": float(i), "fin": float(i) + 0.5} for i in range(8)]
        clips = [f"c{i}.mp3" for i in range(8)]
        with mock.patch.object(doblar, "decodificar", decodificar), \
                mock.patch.object(doblar, "leer_wav", lambda r: (np.full(300, 0.5, dtype=np.float32), tasa)):
            voz, avisos = doblar.mezclar(frases, clips, np.zeros(10 * tasa, dtype=np.float32), tasa, {},
                                         registro=lambda *_: None)
        for i in range(8):
            self.assertAlmostEqual(float(voz[i * tasa + 10]), 0.5, places=3)
            self.assertAlmostEqual(float(voz[i * tasa + 400]), 0.0, places=3)
        self.assertGreater(len(hilos), 1)

    def test_glosario_sale_de_conf(self):
        conf = dict(CONF, glosario_no_traducir=["Zorblaxis Manager"])
        with mock.patch("builtins.open", side_effect=AssertionError("no debía leer config.json")):
            self.assertIn("zorblaxis", traducir._palabras_glosario(conf))
            self.assertTrue(traducir._tecnica("Zorblaxis"))
        traducir._palabras_glosario(CONF)
        self.assertFalse(traducir._tecnica("Zorblaxis"))


class TestSeguridadYMweb(unittest.TestCase):
    def test_red_max_bytes_gzip_y_sin_urls(self):
        import gzip
        s = red.sin_urls('err api.telegram.org/bot12345:AbC-dE_1/send?key=XYZ99&x=1 "ok"')
        self.assertIn("/bot<token>", s)
        self.assertNotIn("12345:AbC-dE_1", s)
        self.assertIn("?key=<key>&x=1", s)
        self.assertIn('"ok"', s)
        self.assertNotIn("XYZ99", s)
        self.assertEqual(red._descomprimir_gzip(b"", 100), (b"", ""))
        self.assertEqual(red._descomprimir_gzip(gzip.compress(b"hola"), 100), (b"hola", ""))
        self.assertEqual(red._descomprimir_gzip(gzip.compress(b"a" * 500), 100)[1], "respuesta demasiado grande")
        self.assertIn("gzip inválido", red._descomprimir_gzip(b"corrupto", 100)[1])

        class FakeStream:
            def __init__(self, d):
                self.d = d

            def read(self, n=-1):
                return self.d[:n] if n >= 0 else self.d
        self.assertEqual(red._leer_con_tope(FakeStream(b"12345"), 5), (b"12345", False))
        self.assertEqual(red._leer_con_tope(FakeStream(b"123456"), 5), (b"", True))

    def test_bajar_audio_reintenta_mweb_solo_con_pot_y_bloqueo(self):
        import contextlib
        import subprocess
        d = tempfile.mkdtemp()
        try:
            cmds = []
            intento = {"n": 0}

            def fake_run(cmd, **kw):
                cmds.append(list(cmd))
                intento["n"] += 1
                if intento["n"] == 1:
                    return subprocess.CompletedProcess(cmd, 1, "", "ERROR: Sign in to confirm you're not a bot")
                out = os.path.join(d, "original.m4a")
                with open(out, "wb") as f:
                    f.write(b"ok")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            @contextlib.contextmanager
            def fake_puente(*a, **k):
                yield "http://127.0.0.1:4444"

            env = {"YT_PROXY": "http://10.0.0.1:8888", "YT_POT_URL": "http://10.0.0.1:4416"}
            with mock.patch.dict(os.environ, env, clear=False), \
                    mock.patch.object(shutil, "which", lambda x: "/usr/bin/yt-dlp"), \
                    mock.patch.object(fuente, "_puente_pot", fake_puente), \
                    mock.patch.object(subprocess, "run", fake_run):
                ruta = fuente.bajar_audio("AbCdEfGhIjK", d)
            self.assertTrue(ruta.endswith("original.m4a"))
            self.assertEqual(len(cmds), 2)
            self.assertNotIn("youtube:player_client=mweb", cmds[0])
            # El segundo intento conserva --proxy y ambos --extractor-args
            self.assertIn("--proxy", cmds[1])
            self.assertIn("youtubepot-bgutilhttp:base_url=http://127.0.0.1:4444", cmds[1])
            self.assertIn("youtube:player_client=mweb", cmds[1])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_bajar_audio_no_reintenta_mweb_sin_pot_o_error_no_bloqueo(self):
        d = tempfile.mkdtemp()
        try:
            # 1) Sin YT_POT_URL → no reintenta
            llamadas = []

            def fail_bot(args):
                llamadas.append(list(args))
                raise fuente.FalloFuente("Sign in to confirm you're not a bot")
            with mock.patch.dict(os.environ, {"YT_POT_URL": ""}, clear=False), \
                    mock.patch.object(fuente, "_ytdlp", fail_bot):
                with self.assertRaises(fuente.FalloFuente):
                    fuente.bajar_audio("AbCdEfGhIjK", d)
            self.assertEqual(len(llamadas), 1)
            # 2) Con YT_POT_URL pero timeout / proxy / privado / max-filesize → no reintenta
            for err in ("tiempo agotado en yt-dlp", "Tunnel connection failed",
                        "Private video", "File is larger than max-filesize"):
                llamadas.clear()

                def fail_otro(args, msg=err):
                    llamadas.append(list(args))
                    raise fuente.FalloFuente(msg)
                with mock.patch.dict(os.environ, {"YT_POT_URL": "http://10.0.0.1:4416"}, clear=False), \
                        mock.patch.object(fuente, "_ytdlp", fail_otro):
                    with self.assertRaises(fuente.FalloFuente):
                        fuente.bajar_audio("AbCdEfGhIjK", d)
                self.assertEqual(len(llamadas), 1, err)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_tapar_urls_y_titulo_case_insensitive(self):
        logs = []
        reg = principal._tapar(logs.append, ["AbCdEfGhIjK", "Mi Título Secreto"])
        reg("Fallo en https://youtu.be/AbCdEfGhIjK?si=1 y mi título secreto!")
        self.assertNotIn("AbCdEfGhIjK", logs[0])
        self.assertNotIn("youtu.be/", logs[0])
        self.assertNotIn("mi título secreto", logs[0].lower())
        self.assertIn("(oculto)", logs[0])

    def test_fallar_oculto_no_filtra_texto_libre_en_stdout_ni_estado(self):
        d = tempfile.mkdtemp()
        try:
            ruta = os.path.join(d, "estado.json")
            principal.guardar({"vistos": [], "videos": {}}, ruta)
            v = video(id="oculto00002", titulo="Título Secreto Largo", privacidad="unlisted")
            avisos, logs = [], []
            with mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                    mock.patch.object(youtube, "videos", lambda a, ids: [v]), \
                    mock.patch.object(entregar, "mandar", avisos.append), \
                    mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                    mock.patch.object(fuente, "bajar_audio", lambda *a: (_ for _ in ()).throw(
                        fuente.FalloFuente("ERROR fragmento_secreto_desc: Sign in to confirm you're not a bot"))), \
                    mock.patch.dict(os.environ, {"YT_PROXY": "x"}):
                self.assertFalse(principal.procesar(CONF, ruta, v["id"], d, a_mano=True, oculto=True,
                                                    registro=logs.append))
            self.assertEqual(principal.cargar(ruta), {"vistos": [], "videos": {}})
            texto_logs = "\n".join(logs)
            self.assertNotIn("fragmento_secreto_desc", texto_logs)
            self.assertNotIn("oculto00002", texto_logs)
            self.assertIn("bloqueo de YouTube", texto_logs)
            self.assertIn("Título Secreto Largo", avisos[-1])
            self.assertIn("no es un robot", avisos[-1])
            # Y _fallo(..., oculto=True) tampoco vuelca texto libre a estado.json ni stdout
            logs.clear()
            principal._fallo("h:abc", ruta, "ERROR descripcion_interna: timeout", CONF, logs.append, oculto=True)
            self.assertNotIn("descripcion_interna", json.dumps(principal.cargar(ruta)))
            self.assertNotIn("descripcion_interna", "\n".join(logs))
            self.assertEqual(principal.cargar(ruta)["videos"]["h:abc"]["error"], "tiempo agotado")
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestCapitulos(unittest.TestCase):
    def test_tiene_capitulos(self):
        from idiomas import capitulos
        self.assertTrue(capitulos.tiene_capitulos("Intro\n00:00 Inicio\n01:20 Tema\n03:45 Cierre\n"))
        self.assertTrue(capitulos.tiene_capitulos("0:00 Inicio\n0:02:10 Tema\n0:05:00 Fin"))
        self.assertTrue(capitulos.tiene_capitulos("0:00:00 Intro\n0:10:00 Paso 1\n0:20:00 Fin"))
        self.assertFalse(capitulos.tiene_capitulos("Hoy a las 18:00 hay directo y a las 20:00 otro."))
        self.assertFalse(capitulos.tiene_capitulos("00:00 Inicio\n01:20 Solo dos"))
        self.assertFalse(capitulos.tiene_capitulos("00:10 Inicio tarde\n01:20 Tema\n02:30 Fin"))
        self.assertFalse(capitulos.tiene_capitulos(""))

    def test_compactar_transcripcion_muestreo_uniforme_y_horas(self):
        from idiomas import capitulos
        segs = [{"id": i + 1, "ini": i * 30.0, "fin": i * 30.0 + 25.0,
                 "texto": f"marca_{i:03d} " + ("contenido " * 15)} for i in range(180)]
        comp = capitulos.compactar_transcripcion(segs, max_chars=2000)
        self.assertLessEqual(len(comp), 2000)
        self.assertIn("marca_000", comp)
        self.assertIn("marca_179", comp)
        # También incluye contenido de la mitad del vídeo (nunca corta la segunda mitad)
        self.assertTrue(any(f"marca_{i:03d}" in comp for i in range(60, 120)))
        self.assertIn("[1:", comp)  # >= 3600 s → H:MM:SS
        # Acepta tuplas (ini, fin, texto)
        tuplas = [(0.0, 5.0, "Hola mundo"), (60.0, 65.0, "Segundo bloque")]
        comp_t = capitulos.compactar_transcripcion(tuplas, max_chars=500)
        self.assertIn("[00:00] Hola mundo", comp_t)
        self.assertIn("[01:00] Segundo bloque", comp_t)

    def test_validar_y_formatear_capitulos_reglas_youtube(self):
        from idiomas import capitulos
        texto = (
            "Aquí tienes los capítulos:\n"
            "- 00:05 - **Inicio rápido**\n"
            "00:09 Demasiado cerca del primero\n"
            "* 01:30: «Instalación & prueba»\n"
            "02:00 Un título extremadamente largo que supera claramente el límite de sesenta y cinco caracteres permitido\n"
            "04:58 Fuera de duración\n"
            "Espero que te sirva."
        )
        caps = capitulos.validar_capitulos(texto, duracion_seg=300)
        self.assertEqual(caps[0][0], 0)
        self.assertEqual(caps[0][1], "Inicio rápido")
        self.assertEqual([c[0] for c in caps], [0, 90, 120])
        self.assertLessEqual(len(caps[2][1]), 65)
        self.assertEqual(
            capitulos.formatear_capitulos(caps, duracion_seg=300),
            f"00:00 Inicio rápido\n01:30 Instalación & prueba\n02:00 {caps[2][1]}",
        )
        # Vídeo >= 1 h → H:MM:SS en todas las líneas
        caps_h = [(0, "Inicio"), (65, "Paso uno"), (3665, "Final")]
        self.assertEqual(
            capitulos.formatear_capitulos(caps_h, duracion_seg=4000),
            "0:00:00 Inicio\n0:01:05 Paso uno\n1:01:05 Final",
        )
        # Primer capítulo > 15 s → inválido
        self.assertEqual(capitulos.validar_capitulos("00:20 Tarde\n01:00 Dos\n02:00 Tres", 300), [])
        # Menos de 3 válidos → vacío
        self.assertEqual(capitulos.validar_capitulos("00:00 Uno\n00:30 Dos", 300), [])
        # Tope máximo de 12 capítulos
        muchos = "\n".join(f"{i:02d}:00 Cap {i}" for i in range(16))
        self.assertEqual(len(capitulos.validar_capitulos(muchos, 1200)), 12)

    def test_generar_capitulos_omite_si_ya_hay_o_duracion_corta(self):
        from idiomas import capitulos
        segs = [{"id": 1, "ini": 0.0, "fin": 10.0, "texto": "Hola"}]
        with mock.patch.object(ia, "pedir", side_effect=AssertionError("no debía llamar a la IA")):
            self.assertEqual(capitulos.generar_capitulos(
                CONF, segs, 600, descripcion="00:00 A\n01:00 B\n02:00 C"), "")
            self.assertEqual(capitulos.generar_capitulos(CONF, segs, 90), "")
            self.assertEqual(capitulos.generar_capitulos(CONF, [], 600), "")

    def test_mandar_capitulos_html_escape_y_fallback_plano(self):
        bloque = "00:00 Inicio <A&B>\n01:00 Paso > 2\n02:00 Fin"
        enviados = []
        # 1) HTML OK con escape de <, >, &
        def falso_ok(url, cab, datos, metodo):
            enviados.append(json.loads(datos.decode()))
            return red.Resp(200, b'{"ok":true}')
        with mock.patch.dict(os.environ, {"TELEGRAM_ORDENES_TOKEN": "t", "TELEGRAM_CHAT_ID": "1"}), \
                mock.patch.object(red, "FALSO", falso_ok):
            self.assertTrue(entregar.mandar_capitulos(bloque, titulo="Video <1&2>"))
        self.assertEqual(enviados[0]["parse_mode"], "HTML")
        self.assertIn("<pre>00:00 Inicio &lt;A&amp;B&gt;\n01:00 Paso &gt; 2\n02:00 Fin</pre>", enviados[0]["text"])
        self.assertIn("&lt;1&amp;2&gt;", enviados[0]["text"])
        # 2) HTML falla (400) → fallback automático a texto plano sin <pre>
        enviados.clear()
        intento = {"n": 0}
        def falso_fallback(url, cab, datos, metodo):
            enviados.append(json.loads(datos.decode()))
            intento["n"] += 1
            return red.Resp(400, b'{"ok":false,"description":"can\'t parse entities"}') if intento["n"] == 1 \
                else red.Resp(200, b'{"ok":true}')
        with mock.patch.dict(os.environ, {"TELEGRAM_ORDENES_TOKEN": "t", "TELEGRAM_CHAT_ID": "1"}), \
                mock.patch.object(red, "FALSO", falso_fallback):
            self.assertTrue(entregar.mandar_capitulos(bloque, titulo="Prueba"))
        self.assertEqual(len(enviados), 2)
        self.assertEqual(enviados[0].get("parse_mode"), "HTML")
        self.assertNotIn("parse_mode", enviados[1])
        self.assertNotIn("<pre>", enviados[1]["text"])
        self.assertIn(bloque, enviados[1]["text"])

    def test_procesar_capitulos_no_bloqueante_y_modo_discreto(self):
        import io
        from contextlib import redirect_stdout, redirect_stderr
        from idiomas import capitulos
        d = tempfile.mkdtemp()
        try:
            ruta = os.path.join(d, "estado.json")
            principal.guardar({"vistos": [], "videos": {}}, ruta)
            v = video(id="ocultoCap01", titulo="Título Ultra Secreto", privacidad="unlisted", segundos=600)
            v["descripcion"] = "Sin capítulos aún"
            frases = [{"id": i + 1, "ini": float(i * 40), "fin": float(i * 40 + 10),
                       "texto": "palabra " * 10} for i in range(6)]
            enviados_cap, logs = [], []
            out, err = io.StringIO(), io.StringIO()
            bloque_secreto = "00:00 CapSecretoUno\n01:20 CapSecretoDos\n03:00 CapSecretoTres"
            with mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                    mock.patch.object(youtube, "videos", lambda a, ids: [v]), \
                    mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                    mock.patch.object(fuente, "bajar_audio", lambda *a: "a.m4a"), \
                    mock.patch.object(fuente, "a_wav", lambda *a: "a.wav"), \
                    mock.patch.object(fuente, "transcribir", lambda *a: []), \
                    mock.patch.object(fuente, "agrupar", lambda *a: frases), \
                    mock.patch.object(traducir, "corregir_espanol", lambda c, f, r, resumen=None: f), \
                    mock.patch.object(traducir, "metadatos", lambda *a, **k: {}), \
                    mock.patch.object(traducir, "frases", lambda *a, **k: ["ok"] * len(frases)), \
                    mock.patch.object(entregar, "empaquetar", lambda *a, **k: None), \
                    mock.patch.object(capitulos, "generar_capitulos", lambda *a, **k: bloque_secreto), \
                    mock.patch.object(entregar, "mandar_capitulos",
                                      lambda b, titulo="", oculto=False: enviados_cap.append((b, titulo, oculto)) or True), \
                    mock.patch.dict(os.environ, {"YT_PROXY": "x"}), \
                    redirect_stdout(out), redirect_stderr(err):
                ok = principal.procesar(CONF, ruta, v["id"], d, idiomas=["en"], a_mano=True, oculto=True,
                                        registro=logs.append)
            self.assertTrue(ok)
            self.assertEqual(enviados_cap, [(bloque_secreto, "", True)])
            todo_log = "\n".join(logs) + out.getvalue() + err.getvalue()
            estado_txt = json.dumps(principal.cargar(ruta))
            with open(os.path.join(d, "salida", "_oculto", "publicar.json"), encoding="utf-8") as f:
                pub_txt = f.read()
            for secreto in ("CapSecretoUno", "CapSecretoDos", "CapSecretoTres"):
                self.assertNotIn(secreto, todo_log)
                self.assertNotIn(secreto, estado_txt)
                self.assertNotIn(secreto, pub_txt)
            self.assertIn("Capítulos enviados por Telegram", todo_log)

            # Si generar_capitulos lanza excepción, procesar() sigue devolviendo True
            with mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                    mock.patch.object(youtube, "videos", lambda a, ids: [v]), \
                    mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                    mock.patch.object(fuente, "bajar_audio", lambda *a: "a.m4a"), \
                    mock.patch.object(fuente, "a_wav", lambda *a: "a.wav"), \
                    mock.patch.object(fuente, "transcribir", lambda *a: []), \
                    mock.patch.object(fuente, "agrupar", lambda *a: frases), \
                    mock.patch.object(traducir, "corregir_espanol", lambda c, f, r, resumen=None: f), \
                    mock.patch.object(traducir, "metadatos", lambda *a, **k: {}), \
                    mock.patch.object(entregar, "empaquetar", lambda *a, **k: None), \
                    mock.patch.object(capitulos, "generar_capitulos",
                                      side_effect=RuntimeError("boom secreto")), \
                    mock.patch.dict(os.environ, {"YT_PROXY": "x"}):
                self.assertTrue(principal.procesar(CONF, ruta, v["id"], d, idiomas=["en"], a_mano=True, oculto=True,
                                                   registro=lambda *_: None))

            # En solo_titulos no se llama a generar_capitulos
            with mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                    mock.patch.object(youtube, "videos", lambda a, ids: [v]), \
                    mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                    mock.patch.object(traducir, "metadatos", lambda *a, **k: {}), \
                    mock.patch.object(entregar, "empaquetar", lambda *a, **k: None), \
                    mock.patch.object(capitulos, "generar_capitulos",
                                      side_effect=AssertionError("no debía ejecutarse en solo_titulos")), \
                    mock.patch.dict(os.environ, {"YT_PROXY": "x"}):
                self.assertTrue(principal.procesar(CONF, ruta, v["id"], d, idiomas=["en"], a_mano=True, oculto=True,
                                                   forzar_solo_titulos=True, registro=lambda *_: None))
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestProgramadosSoloTitulos(ConRed):
    """Soporte discreto para vídeos privados/programados y estrenos upcoming solo con solo_titulos=True."""

    def test_video_conserva_publish_at(self):
        v = youtube._video({
            "id": "privado0001",
            "snippet": {"title": "Título", "description": "", "channelId": CONF["canal_id"],
                        "liveBroadcastContent": "upcoming", "publishedAt": "2026-12-24T10:00:00Z"},
            "status": {"privacyStatus": "private", "publishAt": "2026-12-30T18:00:00Z"},
            "contentDetails": {"duration": "PT10M"},
        })
        self.assertEqual(v["publish_at"], "2026-12-30T18:00:00Z")
        self.assertEqual(v["emision"], "upcoming")

    def test_rechazos_por_defecto_y_sin_solo_titulos(self):
        from idiomas import youtube_edicion as ye
        pr = video(id="privado0001", privacidad="private", emision="none", titulo="Vídeo Programado")
        up = video(id="estreno0001", privacidad="private", emision="upcoming", titulo="Estreno Programado")
        live = video(id="directo0001", privacidad="private", emision="live", titulo="Directo Activo")
        otro = video(id="otrocan0001", privacidad="private", canal="UCotro", titulo="Ajeno")

        # (a) y (b): rechazados por defecto y con a_mano=True sin solo_titulos
        self.assertEqual(youtube.motivo_no_vale(pr, CONF), "no es público")
        msg = youtube.motivo_no_vale(pr, CONF, a_mano=True, permitir_oculto=True)
        self.assertIn("ponlo en Oculto", msg)
        self.assertIn("solo_titulos", msg)
        up_pub = video(id="estreno0002", privacidad="public", emision="upcoming", titulo="Estreno Público")
        self.assertIn("estreno", youtube.motivo_no_vale(up_pub, CONF, a_mano=True, permitir_oculto=True))
        self.assertIn("solo_titulos", youtube.motivo_no_vale(up, CONF, a_mano=True, permitir_oculto=True))

        # (c): permitidos únicamente con a_mano=True y solo_titulos=True
        self.assertEqual(youtube.motivo_no_vale(pr, CONF, a_mano=True, solo_titulos=True), "")
        self.assertEqual(youtube.motivo_no_vale(up, CONF, a_mano=True, solo_titulos=True), "")
        self.assertEqual(youtube.motivo_no_vale(up, CONF, a_mano=False, solo_titulos=True), "no es público")
        self.assertIn("estreno", youtube.motivo_no_vale(live, CONF, a_mano=True, solo_titulos=True))
        self.assertIn("Cacharrear", youtube.motivo_no_vale(otro, CONF, a_mano=True, solo_titulos=True))

        # mirar() ignora private y upcoming
        d = tempfile.mkdtemp()
        try:
            ruta = os.path.join(d, "estado.json")
            principal.guardar({"desde": "2026-12-01T00:00:00Z", "vistos": [], "videos": {}}, ruta)
            with mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                    mock.patch.object(youtube, "subidas", lambda a, n: (CONF["canal_id"], [pr, up])):
                self.assertEqual(principal.mirar(CONF, ruta, lambda *_: None), "")
            self.assertEqual(principal.cargar(ruta)["videos"], {})
        finally:
            shutil.rmtree(d, ignore_errors=True)

        # localizaciones() y youtube_edicion.leer() rechazan private por defecto y con permitir_oculto=True
        self.rutas["/videos?"] = resp(200, {"items": [{
            "id": "privado0001", "snippet": {"channelId": CONF["canal_id"]},
            "status": {"privacyStatus": "private"}, "localizations": {}}]})
        self.assertIsNone(youtube.localizaciones("t", "privado0001", CONF))
        self.assertIsNone(youtube.localizaciones("t", "privado0001", CONF, permitir_oculto=True))
        self.assertIsNotNone(youtube.localizaciones("t", "privado0001", CONF, permitir_privado=True))
        with self.assertRaises(ye.FalloEdicion):
            ye.leer("t", "privado0001", CONF)
        with self.assertRaises(ye.FalloEdicion):
            ye.leer("t", "privado0001", CONF, permitir_oculto=True)
        ye.leer("t", "privado0001", CONF, permitir_oculto=True, permitir_privado=True)

    def test_toca_procesar_y_publicar_privado_en_modo_discreto(self):
        from idiomas import __main__ as cli
        import io
        from contextlib import redirect_stdout
        d = tempfile.mkdtemp()
        try:
            vid, titulo = "privado0002", "Título Privado Muy Secreto"
            evento, salida_gh = os.path.join(d, "ev.json"), os.path.join(d, "out")
            ruta = os.path.join(d, "estado.json")
            trabajo = os.path.join(d, "trabajo")
            principal.guardar({"desde": "2026-12-01T00:00:00Z", "vistos": [], "videos": {}}, ruta)
            locs = {}
            item = {"id": vid, "snippet": {"title": titulo, "description": "https://x.y/z",
                                            "channelId": CONF["canal_id"], "liveBroadcastContent": "upcoming",
                                            "publishedAt": "2026-12-24T10:00:00Z", "defaultLanguage": "es-ES"},
                    "status": {"privacyStatus": "private", "publishAt": "2026-12-30T18:00:00Z"},
                    "contentDetails": {"duration": "PT10M"}, "localizations": locs}
            self.rutas["oauth2"] = resp(200, {"access_token": "t", "scope": ESCOPOS})
            puts, caps = [], []

            def videos_(url, cab, datos, metodo):
                if metodo == "PUT":
                    puts.append(json.loads(datos))
                    locs.update(json.loads(datos)["localizations"])
                    return resp(200, {"localizations": locs})
                return resp(200, {"items": [item]})

            self.rutas["/videos?"] = videos_
            self.rutas["/captions?"] = lambda u, c, dat, m: (caps.append((m, u)) or resp(200, {"items": []}))
            self.rutas["api.telegram.org"] = lambda u, c, dat, m: resp(200, {"ok": True})

            with open(evento, "w", encoding="utf-8") as f:
                json.dump({"inputs": {"modo": "procesar", "video": f"https://youtu.be/{vid}",
                                      "idiomas": "en", "solo_titulos": True}}, f)

            env = {"GITHUB_EVENT_PATH": evento, "GITHUB_OUTPUT": salida_gh, "GITHUB_ACTIONS": "true",
                   "YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN_PRINCIPAL": "c",
                   "YT_REFRESH_TOKEN_IDIOMAS": "e", "TELEGRAM_ORDENES_TOKEN": "x", "TELEGRAM_CHAT_ID": "-1",
                   "YT_PROXY": ""}
            buf = io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", ["idiomas", "toca"]), \
                    redirect_stdout(buf):
                cli.main()
            out_txt = open(salida_gh, encoding="utf-8").read()
            self.assertIn("video=_oculto", out_txt)
            self.assertIn("oculto=1", out_txt)
            self.assertIn("solo_titulos=1", out_txt)
            self.assertNotIn(vid, out_txt)
            self.assertIn(f"::add-mask::{vid}", buf.getvalue())
            self.assertIn(f"::add-mask::{titulo}", buf.getvalue())

            logs = []
            with mock.patch.dict(os.environ, env), \
                    mock.patch.object(traducir, "metadatos",
                                      lambda c, t, de, idi, r, m=None: {"en": {"titulo": "Private EN",
                                                                               "descripcion": "https://x.y/z"}}), \
                    mock.patch.object(fuente, "bajar_audio", lambda *a: self.fail("no debía bajar audio")), \
                    mock.patch.object(principal, "_guardar_ya", lambda *a: self.fail("nada al estado antes de publicar")), \
                    redirect_stdout(io.StringIO()):
                self.assertTrue(principal.procesar(CONF, ruta, vid, trabajo, ["en"], a_mano=True, oculto=True,
                                                   forzar_solo_titulos=True, registro=logs.append))
                self.assertTrue(principal.publicar(CONF, ruta, vid, trabajo, registro=logs.append, oculto=True))
                huella_esperada = principal.huella_id(vid, solo_titulos=True)   # (t:…, no la de hecho entero)

            self.assertEqual(len(puts), 1)
            self.assertEqual(caps, [])
            estado_txt = json.dumps(principal.cargar(ruta))
            self.assertNotIn(vid, estado_txt)
            self.assertNotIn(titulo, estado_txt)
            self.assertIn(huella_esperada, principal.cargar(ruta)["vistos"])
            self.assertNotIn(vid, "\n".join(logs))
            self.assertNotIn(titulo, "\n".join(logs))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_publicar_cero_confianza_rechaza_privado_sin_evento_solo_titulos(self):
        from idiomas import youtube_edicion as ye
        import io
        from contextlib import redirect_stdout
        d = tempfile.mkdtemp()
        try:
            vid, titulo = "privado0003", "Título Secreto Escalado"
            ruta = os.path.join(d, "estado.json")
            trabajo = os.path.join(d, "trabajo")
            salida = os.path.join(trabajo, "salida", "_oculto")
            os.makedirs(salida)
            principal.guardar({"desde": "2026-12-01T00:00:00Z", "vistos": [], "videos": {}}, ruta)
            with open(os.path.join(salida, "titulos_y_descripciones.json"), "w", encoding="utf-8") as f:
                json.dump({"en": {"titulo": "Title EN", "descripcion": "https://x.y/z"}}, f)
            with open(os.path.join(salida, "publicar.json"), "w", encoding="utf-8") as f:
                json.dump({"id": vid, "titulo": titulo, "idiomas": ["en"], "completos": [],
                           "doblados": [], "corregir": {}, "oculto": True, "solo_titulos": True,
                           "espanol": False, "avisos": []}, f)
            evento = os.path.join(d, "ev.json")
            with open(evento, "w", encoding="utf-8") as f:
                json.dump({"inputs": {"modo": "procesar", "video": vid, "solo_titulos": False}}, f)
            self.rutas["oauth2"] = resp(200, {"access_token": "t", "scope": ESCOPOS})
            puts, caps = [], []

            def videos_(url, cab, datos, metodo):
                if metodo == "PUT":
                    puts.append(json.loads(datos))
                    return resp(200, {"localizations": json.loads(datos)["localizations"]})
                return resp(200, {"items": [{
                    "id": vid, "snippet": {"title": titulo, "channelId": CONF["canal_id"],
                                           "defaultLanguage": "es-ES"},
                    "status": {"privacyStatus": "private"}, "localizations": {}}]})

            self.rutas["/videos?"] = videos_
            self.rutas["/captions?"] = lambda u, c, dat, m: (caps.append((m, u)) or resp(200, {"items": []}))
            self.rutas["api.telegram.org"] = lambda u, c, dat, m: resp(200, {"ok": True})

            env = {"GITHUB_EVENT_PATH": evento, "GITHUB_ACTIONS": "true", "YT_CLIENT_ID": "a",
                   "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN_IDIOMAS": "e",
                   "TELEGRAM_ORDENES_TOKEN": "x", "TELEGRAM_CHAT_ID": "-1"}
            with mock.patch.dict(os.environ, env), redirect_stdout(io.StringIO()):
                # Aunque publicar.json diga solo_titulos=True, e incluso si se pasara solo_titulos_cli=True,
                # GITHUB_EVENT_PATH tiene solo_titulos=False -> se rechaza.
                ok = principal.publicar(CONF, ruta, vid, trabajo, registro=lambda *_: None,
                                        oculto=True, solo_titulos_cli=True)
                self.assertFalse(ok)
                self.assertEqual(puts, [])
                self.assertEqual(caps, [])

                # youtube_edicion.publicar(..., permitir_privado=True) nunca sube subtítulos aunque se los pasen
                os.makedirs(salida, exist_ok=True)
                with open(os.path.join(salida, "titulos_y_descripciones.json"), "w", encoding="utf-8") as f:
                    json.dump({"en": {"titulo": "Title EN", "descripcion": "https://x.y/z"}}, f)
                open(os.path.join(salida, "subtitulos_es.srt"), "w", encoding="utf-8").write(
                    "1\n00:00:00,000 --> 00:00:01,000\nHola\n")
                open(os.path.join(salida, "subtitulos_fr.srt"), "w", encoding="utf-8").write(
                    "1\n00:00:00,000 --> 00:00:01,000\nSalut\n")
                hecho, _ = ye.publicar(CONF, vid, salida, ["fr"], registro=lambda *_: None,
                                       idiomas=["en"], espanol=True, permitir_oculto=True, permitir_privado=True)
                self.assertEqual(hecho["espanol"], [])
                self.assertEqual(hecho["subtitulos"], [])
                self.assertEqual(caps, [])
                self.assertEqual(len(puts), 1)

                # Y principal.publicar() también bloquea permitir_privado si hay subtitulos_*.srt en el directorio
                with open(evento, "w", encoding="utf-8") as f:
                    json.dump({"inputs": {"modo": "procesar", "video": vid, "solo_titulos": True}}, f)
                with open(os.path.join(salida, "publicar.json"), "w", encoding="utf-8") as f:
                    json.dump({"id": vid, "titulo": titulo, "idiomas": ["en"], "completos": [],
                               "doblados": [], "corregir": {}, "oculto": True, "solo_titulos": True,
                               "espanol": False, "avisos": []}, f)
                puts.clear()
                ok2 = principal.publicar(CONF, ruta, vid, trabajo, registro=lambda *_: None, oculto=True)
                self.assertFalse(ok2)
                self.assertEqual(puts, [])
                self.assertEqual(caps, [])
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestTanda1(ConRed):
    """Programados con solo_titulos, cuota de YouTube, cola, entorno de los programas externos e idiomas."""
    VID = "progra00001"
    ENV = {"YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN_PRINCIPAL": "c",
           "YT_REFRESH_TOKEN_IDIOMAS": "e", "TELEGRAM_ORDENES_TOKEN": "x", "TELEGRAM_CHAT_ID": "-1",
           "GITHUB_EVENT_PATH": "", "GITHUB_ACTIONS": ""}

    def setUp(self):
        super().setUp()
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.ruta, self.trabajo = os.path.join(self.d, "estado.json"), os.path.join(self.d, "trabajo")
        p = mock.patch.dict(os.environ, self.ENV)
        p.start()
        self.addCleanup(p.stop)
        self.textos = []

    def _estado(self, vistos=(), videos=None):
        principal.guardar({"desde": "2026-12-01T00:00:00Z", "vistos": list(vistos), "videos": videos or {}}, self.ruta)

    def _x(self):
        return principal.cargar(self.ruta)["videos"][self.VID]

    def _mirar(self, v):
        with mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "subidas", lambda a, n: (CONF["canal_id"], [v])):
            return principal.mirar(CONF, self.ruta, lambda *_: None)

    def _publicar(self, hecho, avisos=(), ok=True, oculto=False, **info):
        """publicar() con lo que «hizo» YouTube simulado."""
        sal = os.path.join(self.trabajo, "salida", "_oculto" if oculto else self.VID)
        os.makedirs(sal, exist_ok=True)
        with open(os.path.join(sal, "publicar.json"), "w", encoding="utf-8") as f:
            json.dump(dict({"id": self.VID, "titulo": "Truco de PS5", "idiomas": list(CONF["idiomas"]), "completos": [],
                            "doblados": [], "oculto": oculto, "solo_titulos": False}, **info), f)
        with mock.patch.object(youtube_edicion, "publicar",
                               lambda *a, **k: (dict(youtube_edicion.vacio(), **hecho), list(avisos))), \
                mock.patch.object(entregar, "mandar", lambda t, **k: self.textos.append(t) or ok), \
                mock.patch.object(entregar, "mandar_archivo", lambda *a, **k: ok):
            return principal.publicar(CONF, self.ruta, self.VID, self.trabajo, registro=lambda *_: None, oculto=oculto,
                                      solo_titulos_cli=bool(info.get("solo_titulos")))

    # --- programados con solo_titulos -------------------------------------------------------------------------
    def test_programado_con_solo_titulos_se_completa_al_publicarse(self):
        self._estado()
        self.assertTrue(self._publicar({"titulos": ["en", "fr"]}, oculto=True, solo_titulos=True))
        t, h = principal.huella_id(self.VID, solo_titulos=True), principal.huella_id(self.VID)
        self.assertEqual((t[:2], h[:2], t[2:]), ("t:", "h:", h[2:]))
        self.assertEqual(principal.cargar(self.ruta)["vistos"], [t])
        # Mientras siga programado, la ronda ni lo apunta
        self.assertEqual(self._mirar(video(id=self.VID, privacidad="private")), "")
        self.assertEqual(principal.cargar(self.ruta)["vistos"], [t])
        # Público: la ronda lo elige para hacerlo entero (y no por la vía de «solo títulos»)
        self.assertEqual(self._mirar(video(id=self.VID)), self.VID)
        e = principal.cargar(self.ruta)
        self.assertEqual(e["vistos"], [self.VID])
        x = e["videos"][self.VID]
        self.assertEqual((x["estado"], x["titulos_hechos"]), ("pendiente", True))
        self.assertNotIn("pendientes_titulos", x)
        # Y lo procesa entero sin volver a revisar los títulos que ya tiene (solo hace los que faltan)
        locs = {CONF["idiomas"][c]["yt"]: {"title": "T " + c, "description": "D"} for c in ("en", "fr")}
        nuevos, audio, dobles = [], [], []
        segs = [(k * 2.0, k * 2.0 + 1.5, f"Frase número {k} del vídeo con bastantes palabras.") for k in range(8)]

        def doblar_falso(frases, textos, voz, wav, carpeta, conf_audio, salida, registro=print):
            dobles.append(os.path.basename(salida))
            open(salida, "wb").write(b"m4a")
            return salida, []
        self._procesar(segs, locs, nuevos, audio, doblar_falso)
        self.assertEqual(audio, [self.VID])
        self.assertEqual(nuevos, [[c for c in CONF["idiomas"] if c not in ("en", "fr")]])
        self.assertEqual(sorted(dobles), ["audio_fr.m4a", "audio_hi.m4a", "audio_zh-CN.m4a"])
        sal = os.path.join(self.trabajo, "salida", self.VID)
        self.assertTrue(os.path.exists(os.path.join(sal, "subtitulos_es.srt")))
        self.assertEqual(self.capitulos, 1)
        todos = list(CONF["idiomas"])
        self.assertTrue(self._publicar({"titulos": todos, "espanol": ["es"]}))
        x = self._x()
        self.assertEqual(x["estado"], "hecho")
        self.assertNotIn("titulos_hechos", x)
        self.assertEqual(self._mirar(video(id=self.VID)), "")    # visto y hecho: no se repite

    def _procesar(self, segs, locs, nuevos, audio, doblar_falso, **k):
        from idiomas import capitulos
        self.capitulos = 0

        def caps(*a, **k2):
            self.capitulos += 1
            return ""
        with mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "videos", lambda a, i: [video(id=self.VID)]), \
                mock.patch.object(youtube, "localizaciones", lambda *a, **k2: {"_textos": locs}), \
                mock.patch.object(traducir, "problema", lambda *a: ""), \
                mock.patch.object(traducir, "revisar", lambda *a, **k2: self.fail("no debía revisar los ya puestos")), \
                mock.patch.object(traducir, "metadatos", lambda c, t, de, idi, r, m=None: nuevos.append(idi) or {
                    i: {"titulo": "T", "descripcion": "D"} for i in idi}), \
                mock.patch.object(traducir, "corregir_espanol", lambda c, f, r, resumen: resumen.update(ok=1) or f), \
                mock.patch.object(traducir, "frases", lambda c, f, i, r: ["x"] * len(f)), \
                mock.patch.object(fuente, "bajar_audio", lambda i, c: audio.append(i) or "a.m4a"), \
                mock.patch.object(fuente, "a_wav", lambda *a: "o.wav"), \
                mock.patch.object(fuente, "transcribir", lambda *a, **k2: segs), \
                mock.patch.object(doblar, "doblar", doblar_falso), \
                mock.patch.object(capitulos, "generar_capitulos", caps), \
                mock.patch.dict(os.environ, {"YT_PROXY": "http://proxy:8888"}):
            self.assertTrue(principal.procesar(CONF, self.ruta, self.VID, self.trabajo, registro=lambda *_: None, **k))

    def test_huellas_de_entero_y_de_solo_titulos_no_se_pisan(self):
        t, h = principal.huella_id(self.VID, solo_titulos=True), principal.huella_id(self.VID)
        # Primero los títulos y luego entero en Oculto: queda h:
        self._estado([t])
        self._publicar({"espanol": ["es"], "titulos": ["en"]}, oculto=True)
        self.assertEqual(principal.cargar(self.ruta)["vistos"], [h])
        # Y al revés, pedir después solo títulos no lo rebaja a t: (ni promete un resto que ya está hecho)
        self.textos.clear()
        self._publicar({"corregidos": ["en"]}, oculto=True, solo_titulos=True)
        self.assertEqual(principal.cargar(self.ruta)["vistos"], [h])
        self.assertNotIn("la ronda hará sola el resto", self.textos[0])
        self.assertEqual(self._mirar(video(id=self.VID)), "")
        # Repetir solo_titulos cuando ya estaban todos puestos también cuenta
        self._estado()
        self._publicar({"ya_estaban": list(CONF["idiomas"])}, oculto=True, solo_titulos=True)
        self.assertEqual(principal.cargar(self.ruta)["vistos"], [t])

    # --- cuota diaria de YouTube ------------------------------------------------------------------------------
    def test_vuelta_de_la_cuota_a_las_9_05_de_espana(self):
        for antes, espera in (("2026-12-24T07:30:00Z", "2026-12-24T08:05:00Z"),    # invierno: 9:05 = 8:05 UTC
                              ("2026-12-24T08:05:00Z", "2026-12-25T08:05:00Z"),
                              ("2026-12-24T22:00:00Z", "2026-12-25T08:05:00Z"),
                              ("2026-07-10T12:00:00Z", "2026-07-11T07:05:00Z"),    # verano: 7:05 UTC
                              ("2026-03-28T12:00:00Z", "2026-03-29T07:05:00Z"),    # la noche del cambio de hora
                              ("2026-10-24T12:00:00Z", "2026-10-25T08:05:00Z")):
            self.assertEqual(principal.iso(principal.vuelta_cuota(principal.fecha(antes))), espera, antes)

    def test_cuota_en_publico_reintenta_sin_gastar_intento(self):
        momento = principal.fecha("2026-12-24T20:00:00Z")
        prep = {"estado": "preparado", "titulo": "T", "publicado": "2026-12-20T10:00:00Z", "intentos": 4,
                "doblados": ["fr", "hi"]}
        todos = list(CONF["idiomas"])
        with mock.patch.object(principal, "ahora", lambda: momento):
            # Solo faltan títulos: la ronda los pide sin bajar nada (aunque fuera el último intento)
            self._estado([self.VID], {self.VID: dict(prep)})
            self._publicar({}, [youtube_edicion.CUOTA], solo_titulos=True)
            x = self._x()
            self.assertEqual((x["estado"], x["intentos"], x["reintentar_en"], x["pendientes_titulos"]),
                             ("esperando", 3, "2026-12-25T08:05:00Z", todos))
            self.assertNotIn("pendientes_cuota", x)
            self.assertIn("a partir de las 9:05", self.textos[-1])
            # Con subtítulos sin subir: solo esos idiomas, y se apunta que el audio ya llegó a Telegram
            self._estado([self.VID], {self.VID: dict(prep)})
            self._publicar({"espanol": ["es"], "titulos": todos, "subtitulos": ["fr"]}, [youtube_edicion.CUOTA],
                           completos=["fr", "hi", "ru"], doblados=["fr", "hi"], espanol=True)
            x = self._x()
            self.assertEqual((x["estado"], x["intentos"], x["reintentar_en"]), ("esperando", 3, "2026-12-25T08:05:00Z"))
            self.assertEqual((x["pendientes_cuota"], x["audio_entregado"]), (["hi", "ru"], True))
            self.assertNotIn("pendientes_titulos", x)
            e = principal.cargar(self.ruta)
            self.assertEqual(principal.siguiente(e, CONF, principal.fecha("2026-12-25T08:04:00Z")), "")
            self.assertEqual(principal.siguiente(e, CONF, principal.fecha("2026-12-25T08:05:20Z")), self.VID)
            # Si Telegram falló, el audio no está entregado: habrá que volver a doblar
            self._estado([self.VID], {self.VID: dict(prep)})
            self._publicar({"titulos": todos}, [youtube_edicion.CUOTA], ok=False, completos=["hi"])
            self.assertNotIn("audio_entregado", self._x())
            # Un fallo que no es de cuota se cuenta como siempre
            self._estado([self.VID], {self.VID: dict(prep, intentos=1)})
            self._publicar({"titulos": ["en"]}, ["otra cosa"])
            x = self._x()
            self.assertEqual((x["intentos"], x["reintentar_en"]), (1, "2026-12-24T21:00:00Z"))

    def test_reintento_tras_la_cuota_no_repite_audio_ni_capitulos(self):
        self._estado([self.VID], {self.VID: {
            "estado": "esperando", "titulo": "T", "publicado": "x", "intentos": 0, "doblados": ["fr", "hi"],
            "pendientes_cuota": ["hi", "ru"], "audio_entregado": True, "en_youtube": {"titulos": ["hi", "ru"]}}})
        segs = [(k * 2.0, k * 2.0 + 1.5, f"Frase número {k} del vídeo con bastantes palabras.") for k in range(8)]
        locs = {CONF["idiomas"][c]["yt"]: {"title": "T", "description": "D"} for c in ("hi", "ru")}
        audio, dobles = [], []
        self._procesar(segs, locs, [], audio, lambda *a, **k: dobles.append(1) or ("", []))
        self.assertEqual((audio, self.capitulos, dobles), ([self.VID], 0, []))
        with open(os.path.join(self.trabajo, "salida", self.VID, "publicar.json"), encoding="utf-8") as f:
            info = json.load(f)
        self.assertEqual((info["idiomas"], info["completos"], info["doblados"]), (["hi", "ru"], ["hi", "ru"], []))
        self._publicar({"espanol_ya_estaba": ["es"], "ya_estaban": ["hi", "ru"], "subtitulos": ["hi", "ru"]},
                       idiomas=["hi", "ru"], completos=["hi", "ru"], espanol=True)
        x = self._x()
        self.assertEqual((x["estado"], x["doblados"]), ("hecho", ["fr", "hi"]))
        for k in ("pendientes_cuota", "audio_entregado", "reintentar_en", "error"):
            self.assertNotIn(k, x)

    def test_cuota_en_oculto_o_programado_no_deja_huella_si_no_publico(self):
        t = principal.huella_id(self.VID, solo_titulos=True)
        for solo in (True, False):
            self._estado()
            self.assertTrue(self._publicar({}, [youtube_edicion.CUOTA], oculto=True, solo_titulos=solo))   # (Telegram sí)
            self.assertEqual(principal.cargar(self.ruta)["vistos"], [])
            self.assertEqual(principal.cargar(self.ruta)["videos"], {})
            self.assertIn("Pídelo otra vez a partir de las 9:05", self.textos[-1])
            self.assertEqual(self._mirar(video(id=self.VID)), self.VID)      # al publicarse, se hace
        # Entero pero cortado a medias por la cuota: no cuenta como hecho entero
        self._estado()
        self._publicar({"espanol": ["es"]}, [youtube_edicion.CUOTA], oculto=True, completos=["fr"])
        self.assertEqual(principal.cargar(self.ruta)["vistos"], [t])
        # Subido aunque Telegram fallara: sí deja huella
        self._estado()
        self._publicar({"titulos": ["en"]}, ok=False, oculto=True, solo_titulos=True)
        self.assertEqual(principal.cargar(self.ruta)["vistos"], [t])

    def test_cuota_agotada_ya_al_empezar_se_reconoce(self):
        from idiomas import youtube_edicion as ye
        sin = resp(403, {"error": {"errors": [{"reason": "quotaExceeded"}]}})
        self.rutas["oauth2"] = resp(200, {"access_token": "t", "scope": ESCOPOS})
        self.rutas["/videos?"] = sin
        _, avisos = ye.publicar(CONF, self.VID, self.d, ["fr"], lambda *_: None)
        self.assertEqual(avisos, [ye.CUOTA])
        self.rutas["/videos?"] = resp(200, {"items": [{"id": self.VID, "snippet": {"channelId": CONF["canal_id"]},
                                                       "status": {"privacyStatus": "public"}}]})
        self.rutas["/captions?"] = sin
        _, avisos = ye.publicar(CONF, self.VID, self.d, ["fr"], lambda *_: None)
        self.assertEqual(avisos, [ye.CUOTA])
        # Al leer antes de preparar: tampoco gasta un intento
        self.rutas["/videos?"] = sin
        with self.assertRaises(youtube.FalloYouTube) as c:
            youtube.localizaciones("t", self.VID, CONF)
        self._estado([self.VID], {self.VID: {"estado": "procesando", "intentos": 4}})
        momento = principal.fecha("2026-12-24T20:00:00Z")
        with mock.patch.object(principal, "ahora", lambda: momento):
            principal._fallo(self.VID, self.ruta, str(c.exception), CONF, lambda *_: None)
        x = self._x()
        self.assertEqual((x["estado"], x["intentos"], x["reintentar_en"]), ("esperando", 3, "2026-12-25T08:05:00Z"))

    # --- subtítulos, nunca en un privado ----------------------------------------------------------------------
    def test_pedir_rechaza_subtitulos_en_un_privado(self):
        from idiomas import youtube_edicion as ye
        url = f"{ye.SUBIR}/captions?part=snippet&uploadType=multipart"
        self.rutas["upload/youtube"] = resp(200, {"id": "c"})
        for priv in ("private", None, "", "otra"):               # (sin saber la privacidad, tampoco)
            with self.assertRaises(ye.FalloEdicion):
                ye._pedir("t", "POST", url, self.VID, datos=b"x", privacidad=priv)
        srt = os.path.join(self.d, "s.srt")
        open(srt, "w").write("1\n00:00:00,000 --> 00:00:01,000\nx\n")
        with self.assertRaises(ye.FalloEdicion):
            ye.publicar_subtitulo("t", self.VID, "fr", srt, [], privacidad="private")
        self.assertFalse(self.pedidos)                           # ni llegó a salir
        for priv in ("public", "unlisted"):
            self.assertTrue(ye._pedir("t", "POST", url, self.VID, datos=b"x", privacidad=priv).ok)

    # --- mensaje e idiomas ------------------------------------------------------------------------------------
    def test_mensaje_de_solo_titulos_en_un_programado(self):
        self._estado()
        self._publicar({"titulos": ["en"]}, oculto=True, solo_titulos=True)
        self.assertNotIn("Vídeo en Oculto", self.textos[0])
        self.assertNotIn("pasarlo a Programado", self.textos[0])
        self.assertIn("Cuando se publique, la ronda hará sola el resto", self.textos[0])
        self._publicar({"titulos": ["en"], "espanol": ["es"]}, oculto=True)
        self.assertIn("pasarlo a Programado", self.textos[1])

    def test_idiomas_sin_distinguir_mayusculas(self):
        pedidos = []
        with mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "videos", lambda a, i: [video(id=self.VID)]), \
                mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                mock.patch.object(traducir, "metadatos", lambda c, t, de, idi, r, m=None: pedidos.append(idi) or {
                    k: {"titulo": "T", "descripcion": "D"} for k in idi}), \
                mock.patch.object(entregar, "mandar", lambda t, **k: self.textos.append(t) or True):
            self._estado()
            self.assertTrue(principal.procesar(CONF, self.ruta, self.VID, self.trabajo, ["pt-br", "zh-cn", "FR", "pt-BR"],
                                               a_mano=True, forzar_solo_titulos=True, registro=lambda *_: None))
            self.assertEqual(pedidos, [["pt-BR", "zh-CN", "fr"]])
            self.assertEqual(self.textos, [])
            self.assertFalse(principal.procesar(CONF, self.ruta, self.VID, self.trabajo, ["pt-br", "xx"], a_mano=True,
                                                forzar_solo_titulos=True, registro=lambda *_: None))
        self.assertIn("No conozco estos idiomas: xx.", self.textos[0])

    # --- programas externos y workflow ------------------------------------------------------------------------
    def test_los_programas_externos_no_ven_las_claves(self):
        import ast
        secretos = {k: "SECRETO" for k in (
            "YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN_PRINCIPAL", "YT_REFRESH_TOKEN_IDIOMAS", "GH_TOKEN",
            "GEMINI_API_KEY", "GROQ_API_KEY", "TELEGRAM_ORDENES_TOKEN", "TELEGRAM_CHAT_ID", "GITHUB_TOKEN")}
        entornos = []

        class P:
            returncode, stdout, stderr = 0, "1.0", ""

        def correr(c, **k):
            entornos.append(k.get("env"))
            open(c[-1], "wb").close() if c[0] == "ffmpeg" and "%" not in c[-1] else None
            return P()
        with mock.patch.dict(os.environ, dict(secretos, YT_PROXY="http://p:1", YT_POT_URL="")), \
                mock.patch.object(fuente.shutil, "which", lambda x: "/usr/bin/" + x), \
                mock.patch.object(subprocess, "run", correr):
            fuente._ytdlp(["x"])
            fuente.a_wav("a.m4a", os.path.join(self.d, "o.wav"))
            fuente._duracion("a.m4a")
            with self.assertRaises(fuente.FalloFuente):
                fuente.transcribir("a.m4a", self.d)
            doblar.decodificar(os.path.join(self.d, "v.mp3"), 24000)
        self.assertEqual(len(entornos), 5)
        for env in entornos:
            self.assertIsNotNone(env)
            self.assertIn("PATH", env)
            self.assertNotIn("SECRETO", env.values())
        # Y ninguna llamada nueva sin su env= en los módulos que lanzan programas de fuera
        for modulo in ("fuente.py", "doblar.py"):
            for n in ast.walk(ast.parse(_leer_repo("idiomas", modulo))):
                if isinstance(n, ast.Call) and ast.unparse(n.func).startswith("subprocess."):
                    self.assertIn("red.entorno_minimo()", [ast.unparse(k.value) for k in n.keywords if k.arg == "env"],
                                  f"{modulo}:{n.lineno}")

    def test_workflow_cola_credenciales_y_tiempos(self):
        import yaml
        wf = yaml.safe_load(_leer_repo(".github", "workflows", "idiomas.yml"))
        ronda = wf["jobs"]["ronda"]
        self.assertEqual(ronda["concurrency"]["queue"], "max")
        self.assertIs(ronda["concurrency"]["cancel-in-progress"], False)   # (con «max» no puede ser true)
        salidas = 0
        for job in wf["jobs"].values():
            for p in job["steps"]:
                if str(p.get("uses", "")).startswith("actions/checkout@"):
                    salidas += 1
                    self.assertIs(p["with"]["persist-credentials"], False)
                if "estado.sh" in str(p.get("run", "")):         # (se identifica solo: necesita el token)
                    self.assertEqual(p["env"]["GH_TOKEN"], "${{ github.token }}")
        self.assertEqual(salidas, 4)
        # Los pasos caben en el trabajo con margen, y un trabajo vivo nunca se da por muerto
        pasos = sum(p.get("timeout-minutes", 0) for p in ronda["steps"])
        self.assertGreaterEqual(ronda["timeout-minutes"], pasos + 20)
        self.assertGreater(principal.MUERTO_MIN, ronda["timeout-minutes"])


class TestTanda2(ConRed):
    """Publicar en otra máquina con el paquete cifrado, vídeos pedidos antes que la ronda y redirecciones."""
    VID = "manual00001"

    def setUp(self):
        super().setUp()
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.ruta = os.path.join(self.d, "estado.json")
        p = mock.patch.dict(os.environ, dict(TestTanda1.ENV, GITHUB_RUN_ID="77"))
        p.start()
        self.addCleanup(p.stop)

    def _carpeta(self, **archivos):
        c = tempfile.mkdtemp(dir=self.d)
        for n, t in dict({"publicar.json": b'{"id": "x"}'}, **archivos).items():
            with open(os.path.join(c, n), "wb") as f:
                f.write(t)
        return c

    # --- paquete cifrado --------------------------------------------------------------------------------------
    def test_paquete_va_y_vuelve_cifrado(self):
        from idiomas import paquete
        grande = os.urandom(paquete.BLOQUE + 12345)
        c = self._carpeta(**{"audio_zh-CN.m4a": grande, "subtitulos_fr.srt": "Título secreto".encode(),
                             "titulos_y_descripciones.json": b"{}", "LEEME_SUBIR.txt": b"", "otro.bin": b"no va"})
        arch, sal = os.path.join(self.d, "p.bin"), os.path.join(self.d, "sal")
        paquete.cerrar(c, arch, "_oculto")
        with open(arch, "rb") as f:
            datos = f.read()
        for claro in ("secreto", "publicar.json", "audio_", "zh-CN"):
            self.assertNotIn(claro.encode(), datos)
        self.assertNotIn(grande[:64], datos)
        self.assertEqual((len(datos) - 54) % paquete.RELLENO, 0)  # (el tamaño exacto tampoco se ve)
        os.makedirs(sal)
        open(os.path.join(sal, "resto_de_antes"), "w").close()
        paquete.abrir(arch, sal, "_oculto")
        self.assertEqual(sorted(os.listdir(sal)), ["LEEME_SUBIR.txt", "audio_zh-CN.m4a", "publicar.json",
                                                   "subtitulos_fr.srt", "titulos_y_descripciones.json"])
        with open(os.path.join(sal, "audio_zh-CN.m4a"), "rb") as f:
            self.assertEqual(f.read(), grande)
        paquete.cerrar(c, arch + "2", "_oculto")                 # dos veces lo mismo: distinto
        with open(arch + "2", "rb") as f:
            self.assertNotEqual(f.read()[54:200], datos[54:200])

    def test_paquete_tocado_o_de_otro_sitio_no_se_abre(self):
        from idiomas import paquete
        arch, sal = os.path.join(self.d, "p.bin"), os.path.join(self.d, "sal")
        paquete.cerrar(self._carpeta(), arch, self.VID)
        with open(arch, "rb") as f:
            bueno = f.read()

        def falla(datos=bueno, contexto=self.VID, **env):
            with open(arch, "wb") as f:
                f.write(datos)
            with mock.patch.dict(os.environ, env), self.assertRaises(paquete.FalloPaquete):
                paquete.abrir(arch, sal, contexto)
            self.assertFalse(os.path.exists(sal))                # ni se crea la carpeta
        for k in (0, 6, 21, 22, 53, 54, 60, len(bueno) - 1):     # cabecera, nonce, firma y contenido
            falla(bueno[:k] + bytes([bueno[k] ^ 1]) + bueno[k + 1:])
        for k in (0, 5, 30, 54, len(bueno) - 1):
            falla(bueno[:k])
        falla(bueno + b"x")
        falla(contexto="_oculto")
        falla(GITHUB_RUN_ID="78")
        falla(YT_CLIENT_SECRET="otra")
        falla(YT_CLIENT_SECRET="")
        os.remove(arch)
        with self.assertRaises(paquete.FalloPaquete):
            paquete.abrir(arch, sal, self.VID)

    def test_paquete_bien_firmado_con_nombres_raros_no_escribe_nada(self):
        from idiomas import paquete                             # (la otra máquina, comprometida, tiene la clave)
        arch, sal = os.path.join(self.d, "p.bin"), os.path.join(self.d, "a", "sal")
        os.makedirs(os.path.dirname(sal))
        libre = __import__("re").compile(r".*", __import__("re").S)
        for nombre in ("../fuera.srt", "/tmp/x.srt", "idiomas.py", "subtitulos_../x.srt", "publicar.json\n",
                       "audio_fr.m4a/../../x"):
            c = json.dumps([["publicar.json", 2], [nombre, 2]]).encode()
            claro = len(c).to_bytes(4, "big") + c + b"{}xx"
            nonce = os.urandom(16)
            cif = paquete._flujo(paquete._clave(b"cifrado"), nonce, claro)
            with open(arch, "wb") as f:
                f.write(paquete.MAGIA + nonce + paquete._firma(nonce, cif, self.VID) + cif)
            with self.assertRaises(paquete.FalloPaquete, msg=nombre):
                paquete.abrir(arch, sal, self.VID)
            self.assertEqual(os.listdir(os.path.dirname(sal)), [])
        with mock.patch.object(paquete, "NOMBRES", libre):       # (y un tamaño que se sale, tampoco)
            c = json.dumps([["publicar.json", 99999999]]).encode()
            cif = paquete._flujo(paquete._clave(b"cifrado"), nonce, len(c).to_bytes(4, "big") + c)
            with open(arch, "wb") as f:
                f.write(paquete.MAGIA + nonce + paquete._firma(nonce, cif, self.VID) + cif)
            with self.assertRaises(paquete.FalloPaquete):
                paquete.abrir(arch, sal, self.VID)

    def _cli(self, *args, evento=None):
        from idiomas import __main__ as cli
        import io
        from contextlib import redirect_stdout
        ev, gh = os.path.join(self.d, "ev.json"), os.path.join(self.d, "gh")
        with open(ev, "w", encoding="utf-8") as f:
            json.dump({"inputs": evento or {}}, f)
        open(gh, "w").close()
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_PATH": ev, "GITHUB_OUTPUT": gh}), redirect_stdout(buf), \
                mock.patch.object(sys, "argv", ["idiomas", *args]), self.assertRaises(SystemExit) as c:
            cli.main()
        with open(gh, encoding="utf-8") as f:
            return c.exception.code, f.read(), buf.getvalue()

    def test_de_una_maquina_a_otra_con_un_programado(self):
        m1, m2 = os.path.join(self.d, "m1"), os.path.join(self.d, "m2")
        titulo, textos, puts = "Título Privado Muy Secreto", [], []
        principal.guardar({"desde": "x", "vistos": [], "videos": {}}, self.ruta)
        evento = {"modo": "procesar", "video": self.VID, "idiomas": "en", "solo_titulos": True}
        v = video(id=self.VID, titulo=titulo, privacidad="private")
        with mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "videos", lambda a, i: [v]), \
                mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                mock.patch.object(traducir, "metadatos", lambda c, t, de, idi, r, m=None: {
                    "en": {"titulo": "Secret EN", "descripcion": "D"}}):
            cod, gh, std = self._cli("procesar", "--video=_oculto", f"--estado={self.ruta}", f"--trabajo={m1}",
                                     f"--paquete={m1}/paquete.bin", "--a-mano", "--solo-titulos", evento=evento)
        self.assertEqual((cod, gh), (0, "paquete=1\n"))
        self.assertEqual(os.listdir(os.path.join(m1, "salida")), [])     # en claro no queda nada
        # A la otra solo llega el archivo cifrado
        os.makedirs(m2)
        shutil.copy(os.path.join(m1, "paquete.bin"), m2)
        self.rutas["oauth2"] = resp(200, {"access_token": "t", "scope": ESCOPOS})

        def videos_(url, cab, datos, metodo):
            if metodo == "PUT":
                puts.append(json.loads(datos)["localizations"])
                return resp(200, {"localizations": puts[-1]})
            return resp(200, {"items": [{"id": self.VID, "snippet": {"channelId": CONF["canal_id"], "title": titulo,
                                                                    "defaultLanguage": "es-ES"},
                                         "status": {"privacyStatus": "private"}, "localizations": {}}]})
        self.rutas["/videos?"] = videos_
        arg = ("publicar", "--video=_oculto", f"--estado={self.ruta}", f"--trabajo={m2}", f"--paquete={m2}/paquete.bin")
        with mock.patch.object(entregar, "mandar", lambda t, **k: textos.append(t) or True):
            cod, _, std = self._cli(*arg, evento=evento)
            self.assertEqual(cod, 0)
            self.assertEqual(puts, [{"en": {"title": "Secret EN", "description": "D"}}])
            self.assertIn(titulo, textos[0])
            self.assertNotIn(titulo, std)
            self.assertEqual(principal.cargar(self.ruta)["vistos"], [principal.huella_id(self.VID, solo_titulos=True)])
            # Sin paquete (no llegó): lo dice y no publica
            os.remove(os.path.join(m2, "paquete.bin"))
            cod, _, _ = self._cli(*arg, evento=evento)
            self.assertEqual((cod, len(puts)), (1, 1))
            self.assertIn("Pídelo otra vez", textos[-1])
            # De uno público, además, la ronda lo reintenta
            e = principal.cargar(self.ruta)
            e["videos"][self.VID] = {"estado": "preparado", "intentos": 1, "titulo": "T"}
            principal.guardar(e, self.ruta)
            cod, _, _ = self._cli("publicar", f"--video={self.VID}", f"--estado={self.ruta}", f"--trabajo={m2}",
                                  f"--paquete={m2}/paquete.bin")
            self.assertEqual((cod, len(puts)), (1, 1))
            self.assertEqual(principal.cargar(self.ruta)["videos"][self.VID]["estado"], "esperando")

    def test_workflow_la_clave_de_edicion_en_una_maquina_sin_instalar_nada(self):
        import yaml
        wf = yaml.safe_load(_leer_repo(".github", "workflows", "idiomas.yml"))
        con_clave = {j for j, d in wf["jobs"].items() if "YT_REFRESH_TOKEN_IDIOMAS" in json.dumps(d)}
        self.assertEqual(con_clave, {"publicar", "diagnostico_edicion"})
        pub, ronda = wf["jobs"]["publicar"], wf["jobs"]["ronda"]
        pasos = json.dumps(pub["steps"], ensure_ascii=False)
        for no in ("pip", "yt-dlp", "edge-tts", "tailscale", "instalar.sh", "ffmpeg", "actions/cache", "GEMINI", "GROQ"):
            self.assertNotIn(no, pasos)
        self.assertIn("python -B -I -S", pasos)
        self.assertIn("git status --porcelain --ignored", pasos)
        self.assertEqual((pub["needs"], pub["concurrency"]["queue"]), ("ronda", "max"))
        self.assertIn("needs.ronda.outputs.paquete == '1'", pub["if"])
        self.assertGreaterEqual(pub["timeout-minutes"], sum(p.get("timeout-minutes", 0) for p in pub["steps"]) + 15)
        # Lo que recibe se decide antes de instalar nada; con «cache: pip» y nada instalado, setup-python falla
        nombres = [p.get("name") or p["uses"].split("@")[0] for p in ronda["steps"]]
        toca = nombres.index("Qué vídeo toca")
        self.assertLess(toca, nombres.index("actions/setup-python"))
        for p in ronda["steps"][toca + 1:]:
            if "pip" in json.dumps(p) and p.get("name") != "Español, títulos, subtítulos y doblaje":
                self.assertIn("steps.toca.outputs.video != ''", p["if"])
        self.assertIn("python3 -B -I -S", ronda["steps"][toca]["run"])
        # El único artefacto sin cifrar es el de los vídeos públicos
        subidas = [p for j in wf["jobs"].values() for p in j["steps"] if "upload-artifact@" in str(p.get("uses"))]
        self.assertEqual([p["with"]["path"] for p in subidas], ["trabajo/paquete.bin",
                                                               "trabajo/salida/${{ needs.ronda.outputs.video }}/"])
        self.assertIn("needs.ronda.outputs.oculto != '1'", subidas[1]["if"])

    def test_toca_y_publicar_arrancan_solo_con_la_biblioteca_estandar(self):
        r = subprocess.run([sys.executable, "-B", "-I", "-S", "-c", "import sys; sys.path.insert(0, '.'); "
                            "from idiomas import __main__, paquete, principal; print(principal.vuelta_cuota().minute, "
                            "'numpy' in sys.modules)"], cwd=RAIZ, capture_output=True, text=True)
        self.assertEqual(r.stdout.split(), ["5", "False"], r.stderr)

    def test_librerias_fijadas_con_hash(self):
        import re
        bloques = re.split(r"\n(?=[a-z])", re.sub(r"(?m)^\s*#.*\n", "", _leer_repo("requirements.txt")).strip())
        self.assertGreaterEqual(len(bloques), 3)
        for b in bloques:
            self.assertRegex(b, r"^[a-z0-9-]+==[\w.]+ ")
            self.assertIn("--hash=sha256:", b)
        nombres = {b.split("==")[0]: b.split("==")[1].split()[0] for b in bloques}
        self.assertEqual((nombres["edge-tts"], nombres["bgutil-ytdlp-pot-provider"]), ("7.4.2", "2.0.2"))
        self.assertIn("numpy", nombres)

    # --- pedido a mano antes de que lo vea la ronda -----------------------------------------------------------
    def _mirar(self, **k):
        with mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "subidas", lambda a, n: (CONF["canal_id"], [video(id=self.VID, **k)])):
            return principal.mirar(CONF, self.ruta, lambda *_: None)

    def _con(self, **x):
        principal.guardar({"desde": "2026-12-01T00:00:00Z", "vistos": [], "videos": {self.VID: dict(
            {"titulo": "T", "publicado": "2026-12-20T10:00:00Z", "intentos": 1,
             "actualizado": principal.iso(principal.ahora())}, **x)}}, self.ruta)

    def test_la_ronda_no_repite_lo_pedido_a_mano(self):
        todo = sorted(list(CONF["idiomas"]) + ["es"])
        self._con(estado="hecho", revisados=todo, en_youtube={"espanol": ["es"]})
        self.assertEqual(self._mirar(), "")
        e = principal.cargar(self.ruta)
        self.assertEqual((e["videos"][self.VID]["estado"], e["vistos"]), ("hecho", [self.VID]))
        # En marcha en el otro trabajo: ni lo pisa ni lo da por visto todavía
        self._con(estado="procesando", trabajo_id="otro")
        self.assertEqual(self._mirar(), "")
        e = principal.cargar(self.ruta)
        self.assertEqual((e["videos"][self.VID]["trabajo_id"], e["vistos"]), ("otro", []))
        # Esperando su reintento: conserva la hora y los intentos
        self._con(estado="esperando", intentos=2, reintentar_en="2099-01-01T00:00:00Z", pendientes_titulos=["en"])
        self.assertEqual(self._mirar(), "")
        x = principal.cargar(self.ruta)["videos"][self.VID]
        self.assertEqual((x["intentos"], x["pendientes_titulos"]), (2, ["en"]))
        self._con(estado="descartado")
        self.assertEqual(self._mirar(), "")

    def test_si_solo_se_pidio_una_parte_la_ronda_hace_el_resto(self):
        for revisados in (["ar", "en", "pt-BR"], ["es", "fr"], []):
            self._con(estado="hecho", error="x", revisados=revisados, en_youtube={"titulos": ["en"]}, doblados=["fr"])
            self.assertEqual(self._mirar(), self.VID)
            e = principal.cargar(self.ruta)
            x = e["videos"][self.VID]
            self.assertEqual((x["estado"], x["intentos"], x["en_youtube"]), ("pendiente", 0, {"titulos": ["en"]}))
            self.assertNotIn("error", x)
            self.assertEqual(e["vistos"], [self.VID])

    def test_procesar_apunta_lo_que_deja_hecho(self):
        principal.guardar({"desde": "x", "vistos": [], "videos": {}}, self.ruta)
        with mock.patch.object(youtube, "token_acceso", lambda: "t"), \
                mock.patch.object(youtube, "videos", lambda a, i: [video(id=self.VID)]), \
                mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}), \
                mock.patch.object(traducir, "metadatos", lambda c, t, de, idi, r, m=None: {
                    k: {"titulo": "T", "descripcion": "D"} for k in idi}):
            self.assertTrue(principal.procesar(CONF, self.ruta, self.VID, self.d, a_mano=True, forzar_solo_titulos=True,
                                               registro=lambda *_: None))
        self.assertEqual(principal.cargar(self.ruta)["videos"][self.VID]["revisados"], ["ar", "en", "pt-BR"])
        # Entero (reutiliza el montaje de TestTanda1): todos y el español
        t = TestTanda1("test_mensaje_de_solo_titulos_en_un_programado")
        t.VID, t.ruta, t.trabajo = self.VID, self.ruta, self.d
        principal.guardar({"desde": "x", "vistos": [], "videos": {}}, self.ruta)
        segs = [(k * 2.0, k * 2.0 + 1.5, f"Frase número {k} del vídeo con bastantes palabras.") for k in range(8)]
        t._procesar(segs, {}, [], [], lambda *a, **k: ("", []))
        x = principal.cargar(self.ruta)["videos"][self.VID]
        self.assertTrue(principal._hecho_entero(x, CONF))
        self.assertIn("es", x["revisados"])

    # --- redirecciones y vídeo borrado ------------------------------------------------------------------------
    def test_redireccion_a_otro_servidor_sin_claves(self):
        import http.server
        import threading
        vistos = {}

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                vistos[(self.server.server_port, self.path)] = dict(self.headers)
                otro = {"/dentro": "/fin", "/fuera": f"http://127.0.0.1:{b.server_port}/fin"}.get(self.path)
                self.send_response(302 if otro else 200)
                if otro:
                    self.send_header("Location", otro)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass
        a, b = (http.server.HTTPServer(("127.0.0.1", 0), H) for _ in range(2))
        for s in (a, b):
            threading.Thread(target=s.serve_forever, daemon=True).start()
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
        cab = {"Authorization": "Bearer secreto", "x-goog-api-key": "secreto", "X-Otra": "sí"}
        with mock.patch.object(red, "FALSO", None), mock.patch.dict(os.environ, {"no_proxy": "*"}):
            for camino in ("/dentro", "/fuera"):
                self.assertEqual(red.pedir(f"http://127.0.0.1:{a.server_port}{camino}", cabeceras=cab).status, 200)
        self.assertEqual(vistos[(a.server_port, "/fin")]["Authorization"], "Bearer secreto")   # el mismo: sí
        fuera = {k.lower(): v for k, v in vistos[(b.server_port, "/fin")].items()}
        self.assertNotIn("secreto", " ".join(fuera.values()))
        self.assertEqual(fuera["x-otra"], "sí")

    def test_video_borrado_a_mitad_no_deja_paquete_publico(self):
        principal.guardar({"desde": "x", "vistos": [self.VID], "videos": {self.VID: {"estado": "preparado"}}}, self.ruta)
        sal = os.path.join(self.d, "salida", self.VID)
        os.makedirs(sal)
        with open(os.path.join(sal, "publicar.json"), "w") as f:
            json.dump({"id": self.VID, "titulo": "T", "idiomas": ["en"], "oculto": False}, f)
        self.rutas["oauth2"] = resp(200, {"access_token": "t", "scope": ESCOPOS})
        self.rutas["/videos?"] = resp(200, {"items": []})
        with mock.patch.object(entregar, "enviar", lambda *a, **k: self.fail("no debía entregar nada")):
            self.assertFalse(principal.publicar(CONF, self.ruta, self.VID, self.d, registro=lambda *_: None))
        self.assertFalse(os.path.exists(sal))
        self.assertEqual(principal.cargar(self.ruta)["videos"], {})


SECRETO_ID, SECRETO_TITULO = "OcultoGroq1", "Guía Reservada de la Consola"


class TestWhisperPorPartes(ConRed):
    """El cupo gratis de Whisper (1800 s de audio por hora): esperar, guardar lo hecho y seguir en otra ronda."""
    VID = "largo000001"

    def setUp(self):
        super().setUp()
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.ruta, self.trabajo = os.path.join(self.d, "estado.json"), os.path.join(self.d, "trabajo")
        self.reloj, self.libre, self.cupo_en = 1_800_000_000.0, 1800.0, 1_800_000_000.0
        self.trozos, self.textos, self.dormidos, self.bajadas, self.listo = [], [], [], [], []
        self.salida, self.cupo, self.recarga = "", 1800.0, 0.5
        self.v = video(id=self.VID, titulo="Un vídeo largo", segundos=2700)
        self.rutas["audio/transcriptions"] = self.whisper
        from datetime import datetime, timezone
        for p in (mock.patch.dict(os.environ, dict(TestTanda1.ENV, YT_PROXY="http://p:1", GROQ_API_KEY="q",
                                                   GITHUB_RUN_ID="77")),
                  mock.patch("time.time", lambda: self.reloj), mock.patch("time.sleep", self.dormir),
                  mock.patch.object(principal, "ahora", lambda: datetime.fromtimestamp(int(self.reloj), timezone.utc)),
                  mock.patch.object(entregar, "mandar", lambda t, **k: self.textos.append(t) or True),
                  mock.patch.object(entregar, "mandar_capitulos", lambda *a, **k: True),
                  mock.patch.object(youtube, "token_acceso", lambda: "t"),
                  mock.patch.object(youtube, "videos", lambda a, i: [dict(self.v)] if self.v else []),
                  mock.patch.object(youtube, "subidas", lambda a, n: (CONF["canal_id"], [
                      dict(self.v)] if self.v and self.v["privacidad"] == "public" else [])),
                  mock.patch.object(youtube, "localizaciones", lambda *a, **k: {"_textos": {}}),
                  mock.patch.object(fuente, "bajar_audio", lambda i, c: self.bajadas.append(i) or "a.m4a"),
                  mock.patch.object(fuente, "a_wav", lambda *a: "o.wav"),
                  mock.patch.object(fuente.subprocess, "run", self.ffmpeg),
                  mock.patch.object(traducir, "corregir_espanol", self.corregir),
                  mock.patch.object(traducir, "metadatos", lambda c, t, de, idi, r, m=None: {
                      k: {"titulo": "T", "descripcion": "D"} for k in idi}),
                  mock.patch.object(traducir, "frases", lambda c, fs, i, r: [f["texto"] for f in fs]),
                  mock.patch.object(doblar, "doblar", lambda *a, **k: (None, []))):
            p.start()
            self.addCleanup(p.stop)
        principal.guardar({"desde": "2026-12-01T00:00:00Z", "vistos": [], "videos": {}}, self.ruta)

    def dormir(self, s):
        self.dormidos.append(s)
        self.reloj += s

    def corregir(self, conf, frases, registro, resumen=None):
        self.listo.append([(f["ini"], f["texto"]) for f in frases])
        resumen.update(ok=1, fallo=0)
        return frases

    def ffmpeg(self, cmd, **k):
        if cmd[0] == "ffprobe":
            with open(cmd[-1]) as f:
                return mock.Mock(returncode=0, stdout=f.read().split()[1], stderr="")
        paso, falta, n = float(cmd[cmd.index("-segment_time") + 1]), float(self.v["segundos"]), 0
        while falta > 0:
            with open(cmd[-1] % n, "w") as f:
                f.write(f"trozo={n} {min(paso, falta):.1f} fin")
            falta, n = falta - paso, n + 1
        return mock.Mock(returncode=0, stdout="", stderr="")

    def whisper(self, url, cab, datos, metodo):
        """Groq de mentira: un depósito de segundos de audio que se rellena poco a poco."""
        import re
        n, dur = re.search(rb"trozo=(\d+) ([\d.]+) fin", datos).groups()
        n, dur = int(n), float(dur)
        self.libre = min(self.cupo, self.libre + (self.reloj - self.cupo_en) * self.recarga)
        self.cupo_en = self.reloj
        if dur > self.libre + 0.01:
            s = (dur - self.libre) / self.recarga
            return resp(429, {"error": {"message": f"Rate limit reached on seconds of audio per hour (ASH). Please try "
                                                   f"again in {int(s // 60)}m{s % 60:.1f}s. Need more?"}},
                        {"Retry-After": str(int(s))})
        self.libre -= dur
        self.trozos.append(n)
        return resp(200, {"segments": [{"start": 5.0 * k, "end": 5.0 * k + 5, "no_speech_prob": 0, "text":
                                        f"Palabra reservada del trozo {n} número {k}."} for k in range(6)]})

    def procesar(self, **k):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            r = principal.procesar(CONF, self.ruta, k.pop("vid", self.VID), self.trabajo, registro=print, **k)
        self.salida += buf.getvalue()
        return r

    def crudo(self):
        with open(self.ruta, encoding="utf-8") as f:
            return f.read()

    def x(self):
        return principal.cargar(self.ruta)["videos"][self.VID]

    def ronda(self):
        """Una ronda automática: «toca» y «procesar» como en Actions. Devuelve (toca, lo que devolvió procesar)."""
        vid = principal.mirar(CONF, self.ruta, lambda *_: None)
        return vid, self.procesar(vid=vid) if vid else None

    def transcribir(self, minutos=20, **k):
        self.v["segundos"] = minutos * 60
        c = tempfile.mkdtemp(dir=self.d)
        return fuente.transcribir("a.m4a", c, (), lambda m: None, **k)

    # --- la espera --------------------------------------------------------------------------------------------
    def test_lee_la_espera_de_la_cabecera_y_del_mensaje(self):
        def lee(cab, texto=""):
            return red.segundos_espera(resp(429, texto.encode(), {"Retry-After": cab} if cab else {}))
        for cab, texto, s in (("45", "", 45), ("45s", "", 45), ("12m34.5s", "", 754.5), ("1h2m3s", "", 3723),
                              ("", "Please try again in 12m34.5s. Need more tokens?", 754.5),
                              ("", "try again in 45s.", 45), ("", "try again in 450ms.", 0.45), ("", "Try again in 5m.", 300),
                              ("", '"retryDelay": "37s"', 37), ("30", "Please try again in 2m0s.", 120),
                              ("7200", "try again in 10s", 7200), ("999999", "", 86400),
                              ("", "", None), ("mañana", "sin datos", None), ("nan", "", None), ("-5", "", None),
                              ("Wed, 21 Oct 2026 07:28:00 GMT", "", None)):
            self.assertEqual(lee(cab, texto), s, (cab, texto))

    def test_trozos_de_diez_a_doce_minutos(self):
        self.assertTrue(600 <= fuente.TROZO_S <= 720)
        frases = self.transcribir(25)
        self.assertEqual(self.trozos, [0, 1, 2])
        self.assertEqual([f[0] for f in frases[::6]], [0.0, 600.0, 1200.0])
        self.assertEqual(self.dormidos, [])

    def test_espera_corta_en_el_mismo_trabajo(self):
        self.libre = 1000.0                             # (el 2.º trozo: faltan 200 s de audio = 400 s de espera)
        frases = self.transcribir(20, limite=self.reloj + 2700)
        self.assertEqual((self.trozos, len(frases)), ([0, 1], 12))
        self.assertEqual(self.dormidos, [402.0])        # (la espera entera, no 90 s)

    def test_espera_larga_o_que_no_cabe_se_aplaza(self):
        self.libre = 700.0                              # (500 s de audio = 1000 s: más de 15 min)
        with self.assertRaises(fuente.CupoWhisper) as c:
            self.transcribir(20, limite=self.reloj + 9999)
        self.assertEqual((c.exception.progreso["trozos"], len(c.exception.progreso["frases"])), (1, 6))
        self.assertGreaterEqual(c.exception.espera, 1000)
        self.trozos.clear()
        self.libre = 1000.0                             # (corta, pero el trabajo no da para esperarla)
        with self.assertRaises(fuente.CupoWhisper):
            self.transcribir(20, limite=self.reloj + 300)
        self.assertEqual(self.dormidos, [])
        self.assertEqual(self.trozos, [0])

    def test_sin_dato_de_espera_no_insiste_sin_fin(self):
        self.rutas["audio/transcriptions"] = resp(429, b"{}")
        with self.assertRaises(fuente.CupoWhisper) as c:
            self.transcribir(10)
        self.assertEqual(self.dormidos, [60.0, 180.0])
        self.assertGreaterEqual(c.exception.espera, 1200)
        # Un cupo que siempre dice «ya casi», tampoco
        self.dormidos.clear()
        self.rutas["audio/transcriptions"] = resp(429, b"{}", {"Retry-After": "2"})
        with self.assertRaises(fuente.CupoWhisper):
            self.transcribir(10)
        self.assertEqual(self.dormidos, [4.0] * 3)

    def test_los_fallos_del_servidor_siguen_como_antes(self):
        self.rutas["audio/transcriptions"] = resp(503)
        with self.assertRaises(fuente.FalloFuente) as c:
            self.transcribir(10)
        self.assertNotIsInstance(c.exception, fuente.CupoWhisper)
        self.assertEqual(self.dormidos, [20.0, 20.0])

    def test_lo_guardado_de_otro_audio_no_vale(self):
        self.libre = 700.0
        with self.assertRaises(fuente.CupoWhisper) as c:
            self.transcribir(20)
        previo = c.exception.progreso
        for minutos, cambio in ((25, {}), (20, {"trozo_s": 1200}), (20, {"frases": [[1]]}), (20, {"trozos": 9}),
                                (20, {"duraciones": [600.0, 480.0]})):
            self.libre, self.trozos = 1800.0, []
            self.transcribir(minutos, previo=dict(previo, **cambio))
            self.assertEqual(self.trozos[0], 0, (minutos, cambio))
        self.libre, self.trozos = 1800.0, []
        self.transcribir(20, previo=previo)
        self.assertEqual(self.trozos, [1])

    # --- guardar y seguir en otra ronda ------------------------------------------------------------------------
    def test_un_video_de_45_min_sale_en_dos_rondas(self):
        vid, r = self.ronda()
        self.assertEqual((vid, r, self.trozos), (self.VID, None, [0, 1, 2]))
        x = self.x()
        self.assertEqual((x["estado"], x["intentos"]), ("esperando", 0))    # (no gasta un intento)
        self.assertGreater(principal.fecha(x["reintentar_en"]).timestamp(), self.reloj + 900)
        self.assertEqual(len(principal.cargar(self.ruta)["parciales"]), 1)
        self.assertNotIn("reservada", self.crudo())     # (sellado también en uno público)
        self.assertFalse(os.path.exists(os.path.join(self.trabajo, "tmp", self.VID)))
        self.assertEqual(len(self.textos), 1)
        self.assertIn("llevo 3 de 5 partes", self.textos[0])
        self.assertEqual(self.ronda(), ("", None))      # (aún no toca)
        self.reloj = principal.fecha(x["reintentar_en"]).timestamp() + 60
        self.assertEqual(self.ronda(), (self.VID, True))
        self.assertEqual(self.trozos, [0, 1, 2, 3, 4])  # (ninguno dos veces)
        self.assertEqual([a for a, _ in self.listo[-1]][::6], [0.0, 600.0, 1200.0, 1800.0, 2400.0])
        self.assertEqual(self.x()["estado"], "preparado")
        self.assertNotIn("parciales", principal.cargar(self.ruta))          # (limpio al terminar)
        self.assertEqual(len(self.textos), 1)

    def test_uno_de_90_min_pedido_a_mano_conserva_lo_pedido(self):
        self.v["segundos"] = 5400
        self.assertIsNone(self.procesar(a_mano=True, idiomas=["fr"]))
        rondas = 0
        while self.x()["estado"] == "esperando" and rondas < 10:
            self.reloj = principal.fecha(self.x()["reintentar_en"]).timestamp() + 1
            self.assertEqual(self.ronda()[0], self.VID)
            rondas += 1
        self.assertEqual((self.trozos, rondas), (list(range(9)), 2))
        self.assertEqual((self.x()["estado"], self.x()["idiomas"]), ("preparado", ["fr"]))
        self.assertEqual(len(self.textos), 1)

    def test_tope_de_reanudaciones(self):
        self.rutas["audio/transcriptions"] = resp(429, b"{}", {"Retry-After": "7200"})   # (el cupo del día)
        rondas = 0
        for _ in range(30):
            if self.ronda()[0]:
                rondas += 1
            self.reloj += 3 * 3600
        self.assertEqual(rondas, principal.TOPE_REANUDACIONES + 1)
        self.assertEqual(self.x()["estado"], "error")
        self.assertNotIn("parciales", principal.cargar(self.ruta))
        self.assertEqual(len(self.textos), 2)
        self.assertIn("Whisper", self.textos[-1])

    def test_se_limpia_al_descartar_y_al_caducar(self):
        self.ronda()
        self.reloj += 3600
        self.v["privacidad"] = "private"
        self.assertFalse(self.procesar())
        self.assertNotIn("parciales", principal.cargar(self.ruta))
        self.v["privacidad"] = "public"
        self.assertIsNone(self.procesar())
        self.assertIn("parciales", principal.cargar(self.ruta))
        e = principal.cargar(self.ruta)
        e["videos"][self.VID]["estado"] = "descartado"
        principal.guardar(e, self.ruta)
        self.reloj += 4 * 86400
        principal.mirar(CONF, self.ruta, lambda *_: None)
        self.assertNotIn("parciales", principal.cargar(self.ruta))

    def test_otro_fallo_a_medias_no_pierde_lo_transcrito(self):
        self.ronda()
        self.reloj += 3600
        with mock.patch.object(fuente, "bajar_audio", side_effect=fuente.FalloFuente("HTTP Error 503")):
            self.assertFalse(self.ronda()[1])
        self.assertEqual((self.x()["estado"], self.x()["intentos"]), ("esperando", 1))
        self.reloj += 3 * 3600
        self.assertTrue(self.ronda()[1])
        self.assertEqual(self.trozos, [0, 1, 2, 3, 4])

    def test_si_cambia_la_clave_empieza_de_cero(self):
        self.ronda()
        self.reloj += 7200
        with mock.patch.dict(os.environ, {"YT_CLIENT_SECRET": "otra"}):
            self.assertIsNone(self.ronda()[1])
        self.assertEqual(self.trozos, [0, 1, 2, 0, 1, 2])

    # --- en Oculto --------------------------------------------------------------------------------------------
    def cli(self, *args, evento=None):
        r = TestTanda2._cli(self, *args, evento=evento)
        self.salida += r[1] + "\n" + r[2]
        return r

    def oculto(self):
        """Pedido a mano de un oculto de 45 min que se queda a medias."""
        self.v = video(id=SECRETO_ID, titulo=SECRETO_TITULO, privacidad="unlisted", segundos=2700)
        self.pq = os.path.join(self.trabajo, "paquete.bin")
        self.arg = (f"--estado={self.ruta}", f"--trabajo={self.trabajo}", f"--paquete={self.pq}")
        cod, gh, _ = self.cli("procesar", "--video=_oculto", *self.arg, "--a-mano", evento={
            "modo": "procesar", "video": SECRETO_ID, "idiomas": "fr"})
        self.assertEqual((cod, gh), (0, ""))
        return next(iter(principal.cargar(self.ruta)["parciales"].values()))

    def toca(self):
        from idiomas import __main__ as cli
        import io
        from contextlib import redirect_stdout
        gh, buf = os.path.join(self.d, "gh2"), io.StringIO()
        open(gh, "w").close()
        with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": gh, "GITHUB_EVENT_PATH": ""}), redirect_stdout(buf):
            cli._ronda(CONF, self.ruta)
        with open(gh, encoding="utf-8") as f:
            t = f.read()
        self.salida += buf.getvalue() + t
        return dict(x.split("=", 1) for x in t.splitlines())

    def sin_rastro(self, *mas):
        """Ni en el estado ni en la salida: tampoco descodificando lo sellado."""
        import base64
        sellos = [p["sello"] for p in (principal.cargar(self.ruta).get("parciales") or {}).values()]
        todo = "\n".join([self.crudo(), *mas] + [x for x in self.salida.splitlines() if not x.startswith("::add-mask::")]
                         + [base64.b64decode(s).decode("latin-1") for s in sellos])
        for secreto in (SECRETO_ID, SECRETO_TITULO, "reservada", "Palabra", "Reservada"):
            self.assertNotIn(secreto, todo)

    def test_oculto_sigue_solo_y_no_deja_nada_a_la_vista(self):
        p = self.oculto()
        self.assertEqual(set(p), {"sello", "oculto", "estado", "reintentar_en", "reanudaciones", "actualizado"})
        self.assertEqual(principal.cargar(self.ruta)["videos"], {})
        self.sin_rastro()
        self.assertEqual(len(self.textos), 1)
        self.assertEqual(self.toca().get("video"), "")              # (aún no toca)
        self.reloj = principal.fecha(p["reintentar_en"]).timestamp() + 60
        s = self.toca()
        self.assertEqual((s["video"], s["oculto"]), ("_oculto", "1"))
        self.assertLess(len(s["sigue"]), 600)
        en_marcha = []                                              # (reservado mientras se hace)
        p2 = mock.patch.object(fuente, "bajar_audio", lambda i, c: en_marcha.append(
            [x["estado"] for x in principal.cargar(self.ruta)["parciales"].values()]) or "a.m4a")
        p2.start()
        self.addCleanup(p2.stop)
        # Un evento de ronda no puede colar otro vídeo ni otras opciones
        cod, gh, _ = self.cli("procesar", "--video=_oculto", *self.arg, f"--sigue={s['sigue']}", evento={
            "modo": "mirar", "video": "otro0000001", "idiomas": "hi", "solo_titulos": "true"})
        self.assertEqual((cod, gh), (0, "paquete=1\n"))
        self.assertEqual((self.trozos, en_marcha), ([0, 1, 2, 3, 4], [["procesando"]]))
        self.assertNotIn("parciales", principal.cargar(self.ruta))
        self.sin_rastro()
        # Y «publicar», en su máquina, lo recibe por el mismo sello
        visto = []
        with mock.patch.object(principal, "publicar", lambda c, r, vid, t, **k: visto.append((vid, k["oculto"])) or True):
            self.assertEqual(self.cli("publicar", "--video=_oculto", *self.arg, f"--sigue={s['sigue']}",
                                      evento={"modo": "mirar"})[0], 0)
            self.assertEqual(visto, [(SECRETO_ID, True)])
            # (con un pedido a mano manda el evento, aunque llegue un sello)
            self.cli("publicar", "--video=_oculto", *self.arg, f"--sigue={s['sigue']}",
                     evento={"modo": "procesar", "video": "otro0000001"})
            self.assertEqual(visto[1:], [("otro0000001", True)])
        with open(os.path.join(self.trabajo, "salida", "_oculto", "publicar.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["idiomas"], ["fr"])       # (lo que se pidió)

    def test_el_sello_de_otra_ejecucion_o_tocado_no_vale(self):
        from idiomas import paquete
        p = self.oculto()
        self.reloj = principal.fecha(p["reintentar_en"]).timestamp() + 60
        s = self.toca()["sigue"]
        for malo, env in ((s, {"GITHUB_RUN_ID": "78"}), (s[:-8] + "AAAAAAA=", {}), ("zzz", {}), (p["sello"], {})):
            with mock.patch.dict(os.environ, env):
                cod, _, _ = self.cli("publicar", "--video=_oculto", *self.arg, f"--sigue={malo}", evento={"modo": "mirar"})
            self.assertIn("falta --video", str(cod))
        texto = paquete.sellar({"a": 1}, "x")
        self.assertEqual(paquete.abrir_sello(texto, "x"), {"a": 1})
        self.assertNotEqual(texto, paquete.sellar({"a": 1}, "x"))
        self.assertEqual(len(texto), len(paquete.sellar({"a": "más" * 500}, "x")))   # (el largo no se ve)
        for t, c in ((texto, "y"), ("", "x"), (None, "x"), (texto[:100], "x"), ("ñ", "x")):
            with self.assertRaises(paquete.FalloPaquete):
                paquete.abrir_sello(t, c)

    def test_oculto_que_se_programa_o_se_publica_a_medias(self):
        p = self.oculto()
        self.reloj = principal.fecha(p["reintentar_en"]).timestamp() + 60
        self.v["privacidad"] = "private"
        self.assertEqual(self.toca().get("video"), "")
        self.assertNotIn("parciales", principal.cargar(self.ruta))
        self.assertIn("No sigo", self.textos[-1])
        self.sin_rastro()
        # Publicado: lo lleva la ronda, con todos los idiomas y sin repetir lo transcrito
        self.trozos.clear()
        self.reloj += 7200
        p = self.oculto()
        self.reloj = principal.fecha(p["reintentar_en"]).timestamp() + 60
        self.v["privacidad"] = "public"
        self.assertEqual(self.toca()["video"], SECRETO_ID)
        self.assertTrue(self.procesar(vid=SECRETO_ID))
        self.assertEqual(self.trozos, [0, 1, 2, 3, 4])
        x = principal.cargar(self.ruta)["videos"][SECRETO_ID]
        self.assertEqual(set(x["revisados"]), set(CONF["idiomas"]) | {"es"})
        self.assertNotIn("parciales", principal.cargar(self.ruta))

    def test_oculto_tope_reserva_pausa_y_abandono(self):
        def cambiar(**k):
            e = principal.cargar(self.ruta)
            next(iter(e["parciales"].values())).update(k)
            principal.guardar(e, self.ruta)
        p = self.oculto()
        self.reloj = principal.fecha(p["reintentar_en"]).timestamp() + 60
        cambiar(estado="procesando", actualizado=principal.iso(principal.ahora()))   # (otro trabajo lo lleva)
        self.assertEqual(self.toca().get("video"), "")
        self.assertIsNone(self.procesar(vid=SECRETO_ID, a_mano=True, oculto=True))
        self.assertEqual(self.trozos, [0, 1, 2])
        cambiar(estado="esperando")
        e = principal.cargar(self.ruta)                             # (la conexión de casa, en pausa)
        e["pausa_descarga_hasta"] = principal.iso(principal.ahora() + principal.timedelta(hours=1))
        principal.guardar(e, self.ruta)
        self.assertEqual(self.toca().get("video"), "")
        e.pop("pausa_descarga_hasta")
        principal.guardar(e, self.ruta)
        with mock.patch.dict(os.environ, {"YT_PROXY": ""}):         # (sin proxy: ni avisa cada ronda ni lo pierde)
            n = len(self.textos)
            self.assertIsNone(self.procesar(vid=SECRETO_ID, a_mano=True, oculto=True, retoma=True))
            self.assertEqual(len(self.textos), n)
        self.assertIn("parciales", principal.cargar(self.ruta))
        cambiar(reanudaciones=principal.TOPE_REANUDACIONES)
        self.assertEqual(self.toca().get("video"), "")
        self.assertNotIn("parciales", principal.cargar(self.ruta))
        self.assertIn("demasiadas veces", self.textos[-1])
        self.reloj += 7200
        self.oculto()
        self.reloj += 4 * 86400
        self.toca()
        self.assertNotIn("parciales", principal.cargar(self.ruta))
        self.assertIn("lleva días", self.textos[-1])
        self.sin_rastro()

    def test_pedir_solo_titulos_no_pierde_lo_transcrito(self):
        p = self.oculto()
        cod, _, _ = self.cli("procesar", "--video=_oculto", *self.arg, "--a-mano", "--solo-titulos", evento={
            "modo": "procesar", "video": SECRETO_ID, "solo_titulos": "true"})
        self.assertEqual((cod, self.trozos), (0, [0, 1, 2]))
        self.assertEqual(list(principal.cargar(self.ruta)["parciales"].values()), [p])

    def test_oculto_que_falla_no_deja_nada(self):
        p = self.oculto()
        self.reloj = principal.fecha(p["reintentar_en"]).timestamp() + 60
        s = self.toca()["sigue"]
        with mock.patch.object(fuente, "bajar_audio", side_effect=fuente.FalloFuente("HTTP Error 503")):
            cod, _, _ = self.cli("procesar", "--video=_oculto", *self.arg, f"--sigue={s}", evento={"modo": "mirar"})
        self.assertEqual(cod, 1)
        self.assertNotIn("parciales", principal.cargar(self.ruta))
        self.sin_rastro()

    def test_mezcla_de_lo_que_queda_a_medias(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("mezclar_w", os.path.join(RAIZ, "herramientas", "mezclar.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        a, b = {"h:1": {"sello": "A", "reanudaciones": 0}}, {"h:2": {"sello": "B", "reanudaciones": 1}}
        self.assertEqual(m.mezclar({}, {"parciales": a}, {"parciales": b})["parciales"], dict(a, **b))
        base = {"parciales": dict(a, **b)}
        self.assertEqual(m.mezclar(base, {"parciales": a}, dict(base, vistos=["x"])), {"parciales": a, "vistos": ["x"]})
        self.assertNotIn("parciales", m.mezclar(base, {}, dict(base, vistos=["x"])))    # (acabado: no vuelve)

    def test_workflow_pasa_el_sello_y_no_el_id(self):
        import yaml
        wf = yaml.safe_load(_leer_repo(".github", "workflows", "idiomas.yml"))["jobs"]
        self.assertEqual(wf["ronda"]["outputs"]["sigue"], "${{ steps.toca.outputs.sigue }}")
        for job, paso, de in (("ronda", "Español, títulos, subtítulos y doblaje", "steps.toca"),
                              ("publicar", "Publicar en YouTube y avisar", "needs.ronda")):
            p = next(x for x in wf[job]["steps"] if x.get("name") == paso)
            self.assertEqual(p["env"]["SIGUE"], "${{ " + de + ".outputs.sigue }}")
            self.assertIn('--sigue="$SIGUE"', p["run"])
        # Las esperas de Whisper dejan sitio de sobra al resto del paso
        p = next(x for x in wf["ronda"]["steps"] if x.get("id") == "procesar")
        self.assertGreaterEqual(p["timeout-minutes"] - principal.ESPERAS_HASTA_MIN, 90)


class TestRespaldoPorTandas(ConRed):
    """Groq de respaldo para los textos: 8000 tokens por minuto, contando lo que se manda y lo que se pide."""
    TPM = 8000

    def setUp(self):
        super().setUp()
        self.llamadas = []
        self.rutas["generativelanguage"] = resp(503)
        self.rutas["api.groq.com"] = self.groq
        p = mock.patch.dict(os.environ, {"GROQ_API_KEY": "q"})
        p.start()
        self.addCleanup(p.stop)

    def groq(self, url, cab, datos, metodo):
        """Como Groq: 413 si lo que se manda más lo que se pide pasa del límite; cortada si no cabe la respuesta."""
        import re
        d = json.loads(datos)
        texto = "\n".join(m["content"] for m in d["messages"])
        self.llamadas.append(d["max_tokens"])
        if ia.tokens(texto) + d["max_tokens"] > self.TPM:
            return resp(413, {"error": {"message": "Request too large"}})
        ids = [int(i) for i in re.findall(r"^\[(\d+)\]", d["messages"][-1]["content"], re.M)]
        if not ids:
            return gemini({"ok": 1})
        fr = {"frases": [{"id": i, "texto": self.traduce(i)} for i in ids]}
        r = json.loads(gemini(fr).cuerpo)
        if ia.tokens(json.dumps(fr, ensure_ascii=False)) > d["max_tokens"]:
            r["choices"][0]["finish_reason"] = "length"
        return resp(200, r)

    def lista(self, n=130):
        return [{"id": i, "ini": i * 5.0, "fin": i * 5.0 + 5, "texto": self.frase(i)} for i in range(1, n + 1)]

    @staticmethod
    def frase(i):
        return f"Entramos en los ajustes de la consola y activamos la depuración por red, que es el paso número {i}."

    def test_tokens_a_ojo_por_lo_alto(self):
        self.assertGreaterEqual(ia.tokens("hola que tal estamos todos"), 7)
        self.assertGreaterEqual(ia.tokens("नमस्ते"), 6)
        self.assertGreaterEqual(ia.tokens("设置"), 2)
        self.assertGreaterEqual(ia.tokens("🔥"), 3)
        self.assertLess(ia.presupuesto(CONF), self.TPM)

    def test_la_salida_que_se_pide_es_la_que_cabe(self):
        contenido = "Texto del vídeo. " * 600
        self.assertEqual(ia.pedir(CONF, "x", contenido, max_tokens=16000, registro=lambda *_: None), {"ok": 1})
        self.assertEqual(self.llamadas, [ia.salida_respaldo(CONF, [{"content": "x"}, {"content": contenido}], 16000)])
        self.assertLessEqual(self.llamadas[0] + ia.tokens(contenido), ia.presupuesto(CONF))
        self.llamadas.clear()
        ia.pedir(CONF, "x", "y", max_tokens=1000, registro=lambda *_: None)
        self.assertEqual(self.llamadas, [1000])                     # (lo pequeño, igual que antes)
        self.llamadas.clear()
        with self.assertRaises(ia.FalloIA):                         # (no cabe de ninguna manera: ni se llama)
            ia.pedir(CONF, "x", "largo " * 9000, registro=lambda *_: None)
        self.assertEqual(self.llamadas, [])

    def test_las_tandas_grandes_van_en_trozos_y_salen_todas(self):
        lista = self.lista()
        fr = "Nous entrons dans les réglages de la console et nous activons le débogage par le réseau, étape {}."
        hi = "हम कंसोल की सेटिंग्स में जाते हैं और नेटवर्क के माध्यम से डिबगिंग को चालू करते हैं, यह चरण संख्या {} है।"
        for idioma, t, minimo in (("fr", fr, 2), ("hi", hi, 4)):
            ia.reiniciar()
            self.llamadas.clear()
            self.traduce = t.format
            out = traducir.frases(CONF, lista, idioma, lambda *_: None)
            self.assertEqual(out, [t.format(f["id"]) for f in lista])
            self.assertTrue(minimo <= len(self.llamadas) <= 10, len(self.llamadas))
            self.assertLess(max(self.llamadas), 8000)
        ia.reiniciar()
        self.llamadas.clear()
        self.traduce = lambda i: self.frase(i).replace("depuración", "Depuración")
        res = {}
        out = traducir.corregir_espanol(CONF, lista, lambda *_: None, resumen=res)
        self.assertTrue(all("Depuración" in f["texto"] for f in out))
        self.assertEqual(res["fallo"], 0)
        self.assertLess(max(self.llamadas), 8000)

    def test_con_gemini_las_tandas_no_cambian(self):
        pedidas = []

        def g(url, cab, datos, metodo):
            pedidas.append(json.loads(datos))
            ids = [int(x[1:].split("]")[0]) for x in pedidas[-1]["messages"][-1]["content"].splitlines()]
            return gemini({"frases": [{"id": i, "texto": self.frase(i)} for i in ids]})
        self.rutas["generativelanguage"] = g
        traducir.corregir_espanol(CONF, self.lista(), lambda *_: None)
        self.assertEqual([p["max_tokens"] for p in pedidas], [16000, 16000])
        self.assertEqual(self.llamadas, [])

    def test_una_frase_que_no_cabe_no_se_queda_en_bucle(self):
        self.traduce = lambda i: "Bonjour, nous allons dans les réglages de la console."
        lista = self.lista(3)
        lista[1]["texto"] = "palabra " * 6000
        out = traducir.frases(CONF, lista, "fr", lambda *_: None)
        self.assertEqual([bool(t) for t in out], [True, False, True])

    def test_diagnostico_con_una_tanda_de_verdad(self):
        import io
        from contextlib import redirect_stdout

        def corre():
            buf = io.StringIO()
            with redirect_stdout(buf), mock.patch.object(shutil, "which", lambda x: None):
                principal.diagnostico(CONF, "", "resto")
            return next(x for x in buf.getvalue().splitlines() if "Groq (respaldo de texto)" in x)
        with mock.patch.dict(os.environ, {"YT_PROXY": "", "GEMINI_API_KEY": ""}):
            linea = corre()
            self.assertTrue(linea.startswith("✅"), linea)
            self.assertIn("tokens de salida", linea)
            self.assertEqual(len(self.llamadas), len(CONF["ia"]["modelos_respaldo"]))
            self.assertGreater(min(self.llamadas), 3000)
            self.assertLess(max(self.llamadas), 8000)
            ia.reiniciar()
            self.TPM = 4000                                         # (si Groq baja el límite, se nota)
            self.assertTrue(corre().startswith("❌"))


if __name__ == "__main__":
    unittest.main()
