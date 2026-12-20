# cacharrear-idiomas

Saca el paquete de idiomas de cada vídeo largo nuevo de **Cacharrear con Juan**: doblaje, subtítulos `.srt`,
títulos y descripciones traducidos y portadas con el texto en cada idioma, listo para arrastrarlo en
**YouTube Studio → Idiomas**. Coste: 0 €.

YouTube ya dobla solo el canal al inglés, al portugués (Brasil) y al árabe. Por eso:

| Idioma | Título y descripción | Subtítulos `.srt` | Portada | Audio doblado |
|---|---|---|---|---|
| Inglés (EE. UU.), portugués (Brasil), árabe | ✅ | ✅ | ✅ | — (lo hace YouTube) |
| Francés, chino simplificado, hindi | ✅ | ✅ | ✅ | ✅ |

Si YouTube empieza a doblar alguno más, se quita con `"doblar": false` en `config.json`.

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
6. **Entrega**: un ZIP con `LEEME_SUBIR.txt` (títulos y descripciones para copiar y los pasos), los `.srt`, las
   portadas y los audios. Llega al grupo de Telegram con el bot de órdenes, **solo enviando** (aquí nunca se leen
   mensajes: eso lo hace directo-a-shorts). Si pasa de 48 MB, llegan los textos en un ZIP y cada audio aparte. El
   paquete queda también 7 días en la ejecución de GitHub.

Este repo **nunca sube ni cambia nada en YouTube**: la API no tiene forma de subir pistas de audio, y cambiar
títulos, subtítulos o miniaturas pediría el permiso de editar, que no se da.

## Secretos (Settings → Secrets and variables → Actions)

Son los mismos que ya tiene directo-a-shorts; GitHub no deja copiarlos entre repos, así que hay que pegarlos:

| Secreto | Para qué |
|---|---|
| `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN_PRINCIPAL` | Leer el canal (solo lectura) |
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
