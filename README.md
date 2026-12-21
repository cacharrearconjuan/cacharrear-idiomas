# cacharrear-idiomas

Pone en varios idiomas cada vídeo largo nuevo de **Cacharrear con Juan**, lo más automático que deja YouTube.
Coste: 0 €.

Orden de cada vídeo:

1. **Español primero.** La transcripción (Whisper) la revisa Gemini (ortografía, tildes, nombres técnicos) y se
   sube como subtítulos en español si el vídeo no tiene ya unos manuales. Es la base de todo lo demás, también del
   doblaje y la traducción automáticos de YouTube.
2. **Títulos y descripciones en todos los idiomas.** Los que no hay se traducen; los que ya hay (los del doblaje
   automático de YouTube o de antes) se revisan y **solo se corrigen si tienen errores de verdad** (otro idioma,
   sentido cambiado, nombres técnicos traducidos, enlaces o capítulos rotos). El español no se toca nunca.
3. **Subtítulos** y, donde toca, **doblaje**.

| Idioma | `modo` | Título y descripción | Subtítulos | Audio doblado |
|---|---|---|---|---|
| Francés, chino simplificado, hindi | `completo` | ✅ solo (nuevo o corregido) | ✅ solo | 📨 Telegram, a mano |
| Indonesio, ruso | `texto` | ✅ solo (nuevo o corregido) | ✅ solo | (YouTube, si puede) |
| Inglés, portugués (Brasil), árabe | `titulos` | ✅ solo si faltan o tienen errores | (YouTube) | (YouTube) |

El audio doblado **no tiene API**: YouTube solo deja subirlo en Studio. Llega a Telegram con los pasos.
Las miniaturas por idioma están apagadas (`"portadas": false`).

## Cómo funciona

1. **Mirar** (cada 3 h): lee las últimas subidas del canal (solo lectura). Un vídeo largo, público y ya emitido
   queda pendiente. La primera vez solo apunta los que ya hay: el catálogo antiguo no se dobla de golpe. Los
   privados u ocultos ni se apuntan; cuando salgan públicos, se verán.
2. **Lo que se dice**: el audio se baja por el proxy de casa (yt-dlp por `omv-yt-proxy` con Tailscale; sin él
   no se llama a YouTube) y Whisper (Groq, gratis) lo transcribe con el vocabulario del canal. Las frases se
   juntan en trozos naturales de 3 a 8 s.
3. **Traducción** (Gemini con la clave propia, nivel gratis: 3.5 y 3.1 Flash-Lite, y de respaldo 3.8 Flash y
   Helium):
   - título (≤ 100 caracteres) y descripción, con todos los enlaces, capítulos y hashtags intactos (si falta
     alguno, se pide a otro modelo);
   - subtítulos frase a frase, ajustados a los segundos que dura cada frase, para que el doblaje quepa.
4. **Doblaje** (edge-tts, voces neuronales de Microsoft sin clave):
   - cada frase suena en el segundo en que la dice Juan;
   - si no cabe, se acelera como mucho ×1,24 y, si aun así no cabe, la siguiente espera en vez de pisarse;
   - del audio original solo se oyen las pausas sin voz de más de 1,5 s (nunca la voz en español debajo);
   - -14 LUFS, AAC a 96 kbit/s y 48 kHz.
5. **Portadas**: Gemini localiza el texto de la miniatura y lo traduce; el texto en español se borra (OpenCV) y
   se pinta el traducido con las fuentes Noto (rsvg-convert, que escribe bien árabe, chino e hindi), del tamaño
   justo para su sitio. Si pasas una **miniatura sin texto** (`portada_limpia`), queda mucho mejor. Los modelos
   de imagen de Google no están gratis por API: para la que no te guste, `prompts_portadas.txt` trae un prompt
   para rehacerla en la app de Gemini.
6. **Publicar** (paso aparte, el único que ve la clave de edición): sube a YouTube los títulos, descripciones y
   subtítulos de francés, chino e hindi. Blindajes: solo cuatro peticiones permitidas y siempre sobre ese vídeo
   (nunca borrar, nunca tocar el título original, la privacidad ni otra cosa); antes de escribir, comprueba que
   el vídeo es del canal y público; las traducciones que ya había (las de YouTube o las de Juan) van idénticas y
   no se pisan; no sube subtítulos de un idioma que ya los tiene.
7. **Telegram** (bot de órdenes, **solo enviando**): qué se ha subido solo y lo que queda a mano (audio y
   miniatura de cada idioma), con el enlace a Studio. El paquete entero queda 7 días en la ejecución de GitHub.

## Secretos (Settings → Secrets and variables → Actions)

Los cuatro de YouTube los saca `herramientas/Autorizar YouTube idiomas.bat` en Windows (dos autorizaciones con
la cuenta del canal: una para ver y otra para editar) y te los va dejando de uno en uno en el portapapeles.
El resto son los mismos que ya tiene directo-a-shorts; GitHub no deja copiarlos entre repos:

| Secreto | Para qué |
|---|---|
| `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN_PRINCIPAL` | Leer el canal (solo lectura) |
| `YT_REFRESH_TOKEN_IDIOMAS` | Subir títulos, descripciones y subtítulos (`youtube.force-ssl`; solo en el paso «Publicar») |
| `TS_OAUTH_CLIENT_ID`, `TS_OAUTH_SECRET` | Entrar en la tailnet para usar el proxy de casa |
| `GEMINI_API_KEY` | Traducciones y portadas |
| `GROQ_API_KEY` | Whisper |
| `TELEGRAM_ORDENES_TOKEN`, `TELEGRAM_CHAT_ID` | Mandar el paquete al grupo (solo enviar) |

## Uso a mano

Actions → **idiomas** → *Run workflow*:

- `diagnostico`: comprueba claves, proxy, Gemini, voces (con una síntesis real) y fuentes, y lee en solo lectura
  el idioma por defecto y las traducciones de título que ya tiene un vídeo (el de `video`, o el último largo público).
- `procesar` con `video` = enlace o id: hace el paquete de ese vídeo (público y del canal). Opcional: `idiomas`
  (p. ej. `fr,hi`) y `portada_limpia` (enlace a la miniatura sin texto).
- `mirar`: lo mismo que hace solo cada 3 h.

## Reglas

- Todo es público (repo, registros, artefactos y rama `estado`): solo se procesan vídeos públicos del canal
  `UC6efY3r4Oiy0ns4ZEAVw4_A`. En el estado y los registros no hay nada de vídeos privados, ni direcciones de
  googlevideo, ni la IP de casa (`::add-mask::`, `sin_urls`), ni claves.
- Sin cookies de YouTube en la nube. Acciones fijadas por SHA y permisos mínimos; los secretos solo en los pasos
  que los usan.
- Lo que se escribe a mano al lanzar el workflow (vídeo, idiomas, portada limpia) lo lee Python del propio evento
  (`GITHUB_EVENT_PATH`), nunca de `env:`, porque Actions enseña el `env:` de cada paso en el registro público.
  A los pasos siguientes solo pasa un id ya comprobado (público y del canal).
- La portada limpia solo se baja por `https` de un servidor de internet (nunca de la red de casa ni de la
  tailnet), solo si es una imagen y como mucho 15 MB.
- Sin el proxy de casa, el trabajo sale sin gastar un intento del vídeo. Hasta 45 min solo; a mano, hasta 90.

## Pruebas

```
python -m pytest -q tests/
```

Sin red (se simula). Las de audio y portadas usan ffmpeg y rsvg-convert de verdad si están instalados (las de
árabe e hindi, si están sus fuentes Noto).
