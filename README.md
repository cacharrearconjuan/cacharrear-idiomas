# cacharrear-idiomas

Pone en varios idiomas cada vídeo largo nuevo de **Cacharrear con Juan**, lo más automático que deja YouTube.
Coste: 0 €.

Orden de cada vídeo:

1. **Español primero.** La transcripción (Whisper) la revisa Gemini (ortografía, tildes, nombres técnicos) y se
   sube como subtítulos en español si el vídeo no tiene ya unos manuales (si los tiene, no se tocan y Telegram lo
   dice). Es la base de todo lo demás, también del doblaje y la traducción automáticos de YouTube: si Gemini no
   puede revisar nada del español, el vídeo no sigue (se reintenta luego); si revisa solo una parte, avisa.
2. **Títulos y descripciones en todos los idiomas.** Los que no hay se traducen; los que ya hay (los del doblaje
   automático de YouTube o de antes) se revisan y **solo se corrigen si tienen errores de verdad** (otro idioma,
   sentido cambiado, nombres técnicos traducidos, enlaces o capítulos rotos). Cada error tiene que citar el trozo
   exacto que falla, y cada idioma se corrige como mucho una vez por vídeo (después solo si rompe una regla
   objetiva). Los hashtags del canal se quedan siempre como en español. El español no se toca nunca.
3. **Subtítulos** y, donde toca, **doblaje**.

| Idioma | `modo` | Título y descripción | Subtítulos | Audio doblado |
|---|---|---|---|---|
| Francés, chino simplificado, hindi | `completo` | ✅ solo (nuevo o corregido) | ✅ solo | 📨 Telegram, a mano |
| Indonesio, ruso | `texto` | ✅ solo (nuevo o corregido) | ✅ solo | (YouTube, si puede) |
| Inglés, portugués (Brasil), árabe | `titulos` | ✅ solo si faltan o tienen errores | (YouTube) | (YouTube) |

El audio doblado **no tiene API**: YouTube solo deja subirlo en Studio. Llega a Telegram con los pasos.
Las miniaturas por idioma no se hacen (Juan las saca por su cuenta).

## Cómo funciona

1. **Mirar** (cada 30 min con cron-job.org, y cada 3 h de respaldo): lee las últimas subidas del canal (solo
   lectura). Un vídeo largo, público y ya emitido queda pendiente. La primera vez solo apunta los que ya hay: el
   catálogo antiguo no se dobla de golpe. Los privados u ocultos ni se apuntan; cuando salgan públicos, se verán
   (salvo los que ya se prepararon en Oculto: ver abajo).
2. **Lo que se dice**: el audio se baja por el proxy de casa (yt-dlp por `omv-yt-proxy` con Tailscale; sin él
   no se llama a YouTube; solo audio, con calma entre peticiones). Si en el OMV responde el contenedor de PO
   tokens (`bgutil-ytdlp-pot-provider`, puerto 4416, por Tailscale y sin pasar por el proxy), yt-dlp lo usa; si no,
   sigue sin él. Whisper (Groq, gratis) lo transcribe con el
   vocabulario del canal, en trozos de 10 min. El plan gratis da 30 min de audio por hora y 2 h al día: si hay que esperar
   poco (hasta 15 min), espera; si no, guarda lo hecho (cifrado, `parciales` en `estado.json`) y sigue sola en otra ronda,
   hasta 6 veces, sin gastar un intento. Las frases se juntan en trozos naturales de 3 a 8 s.
3. **Traducción** (Gemini con la clave propia, nivel gratis):
   - título (≤ 100 caracteres) y descripción, con todos los enlaces, capítulos y hashtags intactos (si falta
     alguno, se pide a otro modelo; si solo se pasa de largo, se pide que lo acorte). Aquí van primero 3.8 Flash y
     Helium, que se equivocan menos;
   - subtítulos frase a frase, ajustados a los segundos que dura cada frase, para que el doblaje quepa (aquí,
     primero 3.5 y 3.1 Flash-Lite, que tienen más cupo).
   - si fallan todos los Gemini, **respaldo con Groq** (`GROQ_API_KEY`, gratis: `openai/gpt-oss-120b` y
     `qwen/qwen3.8-27b`). Con Groq libre no se espera a un Gemini saturado: se salta al momento. Da 8000 tokens
     por minuto (`respaldo_tpm`), así que las tandas de frases van en trozos que quepan.
4. **Doblaje** (edge-tts, voces neuronales de Microsoft sin clave):
   - cada frase suena en el segundo en que la dice Juan;
   - si no cabe, se acelera como mucho ×1,24 y, si aun así no cabe, la siguiente espera en vez de pisarse;
   - del audio original solo se oyen las pausas sin voz de más de 1,5 s (nunca la voz en español debajo);
   - -14 LUFS, AAC mono a 48 kHz: 64 kbit/s, o 48 kbit/s si el vídeo pasa de 1 h (para que quepa en Telegram).
5. **Publicar** (trabajo aparte, en una máquina limpia donde no se instala nada: el único que ve la clave de edición; lo
   preparado le llega cifrado, `idiomas/paquete.py`): sube a YouTube los títulos, descripciones y
   subtítulos de francés, chino e hindi. Blindajes: solo cuatro peticiones permitidas y siempre sobre ese vídeo
   (nunca borrar, nunca tocar el título original, la privacidad ni otra cosa); antes de escribir, comprueba que
   el vídeo es del canal y público; las traducciones que ya había (las de YouTube o las de Juan) van idénticas
   salvo las corregidas, y nunca si alguien las cambió en Studio desde la revisión; no sube subtítulos de un idioma
   que ya los tiene, ni de un vídeo privado; con la cuota del día agotada, para.
6. **Telegram** (bot de órdenes, **solo enviando**): qué se ha subido solo y lo que queda a mano (el audio de
   cada idioma doblado), con el enlace a Studio. Los audios (y el texto que no se pudo subir solo) llegan en un
   ZIP, o en varios de ≤ 48 MB. Si faltó algo, dice cómo relanzar solo eso (`idiomas=…`, y `solo_titulos=sí` si
   solo faltan títulos). El paquete entero queda 7 días en la ejecución de GitHub.
7. **Autorreparación**: si en un vídeo público quedaron idiomas sin título ni descripción, se apuntan en
   `pendientes_titulos` y la ronda los reintenta cada hora (hasta `max_intentos`) solo con títulos: sin bajar el
   audio, sin proxy ni ffmpeg, también durante la pausa de descargas. Si lo que faltó fue por la cuota diaria de
   YouTube, la ronda lo reintenta a las 9:05 siguientes (hora de España) sin gastar un intento: solo títulos si es
   lo único que falta, o los idiomas de `pendientes_cuota` (sin repetir los audios que ya llegaron a Telegram).

## Secretos (Settings → Secrets and variables → Actions)

Los cuatro de YouTube los saca `herramientas/Autorizar YouTube idiomas.bat` en Windows (dos autorizaciones con
la cuenta del canal: una para ver y otra para editar) y te los va dejando de uno en uno en el portapapeles.
El resto son los mismos que ya tiene directo-a-shorts; GitHub no deja copiarlos entre repos:

| Secreto | Para qué |
|---|---|
| `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN_PRINCIPAL` | Leer el canal (solo lectura) |
| `YT_REFRESH_TOKEN_IDIOMAS` | Subir títulos, descripciones y subtítulos (`youtube.force-ssl`; solo en el paso «Publicar») |
| `TS_OAUTH_CLIENT_ID`, `TS_OAUTH_SECRET` | Entrar en la tailnet para usar el proxy de casa |
| `GEMINI_API_KEY` | Revisión del español, traducciones y revisión de títulos |
| `GROQ_API_KEY` | Whisper y respaldo de texto si Gemini falla |
| `TELEGRAM_ORDENES_TOKEN`, `TELEGRAM_CHAT_ID` | Mandar el paquete al grupo (solo enviar) |

## Uso a mano

Actions → **idiomas** → *Run workflow*:

- `diagnostico`: comprueba claves, proxy (y el servidor de PO tokens, sin tumbar el diagnóstico si no está),
  Gemini (sin contar el respaldo), Groq (modelo a modelo), voces (con una síntesis real) y Telegram, y lee en solo lectura
  el idioma por defecto y las traducciones de título que ya tiene un vídeo (el de `video`, o el último largo público).
  La clave de edición se comprueba en un trabajo aparte (`diagnostico_edicion`): sin pip, sin yt-dlp ni edge-tts,
  con `python -B -I -S`.
- `procesar` con `video` = enlace o id: hace ese vídeo (público u oculto, y del canal; o programado/privado si marcas
  `solo_titulos`). Opcional: `idiomas` (p. ej. `fr,hi`; da igual `pt-br` que `pt-BR`). Si solo pides idiomas de títulos (`en,pt-BR,ar`) y el español
  ya está subido, ni baja el audio. Con `solo_titulos` marcado, solo títulos y descripciones de esos idiomas: sin
  proxy, sin audio, sin subtítulos y sin doblaje.
- `mirar`: lo mismo que hace solo cada 30 min.

### Preparar un vídeo antes de programarlo

Tienes dos opciones, ambas en **modo discreto** (ni su id ni su título salen en el registro de Actions con
`::add-mask::`, ni en la rama `estado`; a GitHub solo va, 1 día, el paquete cifrado entre los dos trabajos; en «vistos» se guarda solo una huella HMAC,
y solo si algo quedó subido a YouTube: `h:…` si se hizo entero, para que la ronda no lo repita al publicarse, o `t:…` si
solo tiene los títulos o la cuota de YouTube lo dejó a medias, para que al publicarse la ronda haga el resto. Si la
transcripción se queda a medias por el cupo de Whisper, lo hecho y su id esperan cifrados en la rama hasta que la ronda acaba):

- **Flujo completo (Oculto → Programado):**
  1. Sube el vídeo en **Oculto** (no Privado ni Programado: así `yt-dlp` puede bajarlo sin cookies).
  2. Lanza `procesar` con su enlace. Genera español, títulos, descripciones, subtítulos, doblaje y capítulos.
  3. Sube los audios en Studio y pásalo a **Programado**.
- **Solo títulos y descripciones (Programado/Privado + `solo_titulos`):**
  1. Con el vídeo ya en **Privado / Programado** (o estreno `upcoming`), lanza `procesar` con su enlace y marca
     `solo_titulos: true`.
  2. Solo usa la API oficial de YouTube por OAuth (sin proxy, sin `yt-dlp`, sin cookies, sin subtítulos y sin
     doblaje) para traducir/revisar `localizations` en modo discreto.
  3. En `publicar` se verifica con seguridad cero-confianza desde `GITHUB_EVENT_PATH` que realmente se pidió
     `modo=procesar` y `solo_titulos=true` (y que el paquete no contiene subtítulos).
  4. Cuando se publique, la ronda hace sola lo que falta (español, subtítulos, doblaje y capítulos) y respeta los
     títulos ya puestos.

Un vídeo privado o ya programado sin `solo_titulos` se rechaza (avisa de ponerlo en Oculto o marcar `solo_titulos`).

## Reglas

- Todo es público (repo, registros, artefactos y rama `estado`): solo se procesan vídeos del canal
  `UC6efY3r4Oiy0ns4ZEAVw4_A`, públicos (o, pedidos a mano en modo discreto, ocultos; o privados/programados
  exclusivamente con `solo_titulos: true`). En el estado y los registros no hay nada de vídeos privados u ocultos,
  ni direcciones de googlevideo, ni la IP de casa (`::add-mask::`, `sin_urls`), ni claves.
- Sin cookies de YouTube en la nube. Acciones fijadas por SHA y permisos mínimos; los secretos solo en los pasos
  que los usan; yt-dlp y ffmpeg arrancan con un entorno mínimo, sin ninguno. La clave de edición solo está en los
  trabajos `publicar` y `diagnostico_edicion`, que no instalan nada.
- Las librerías de Python van con versión y hash (`requirements.txt`, que sale de `requirements.in`); solo yt-dlp y lo
  suyo se instalan siempre en su última versión, porque YouTube cambia a menudo.
- Si pides a mano un vídeo antes de que lo vea la ronda, esta no lo repite; si solo pediste una parte, hace el resto.
- Lo que se escribe a mano al lanzar el workflow (vídeo, idiomas) lo lee Python del propio evento
  (`GITHUB_EVENT_PATH`), nunca de `env:`, porque Actions enseña el `env:` de cada paso en el registro público.
  A los pasos siguientes solo pasa un id ya comprobado (público y del canal) o «_oculto».
- Dos colas en Actions: las rondas (cron-job.org y la de cada 3 h) en una y los pedidos a mano en otra, para que
  una ronda nunca cancele un pedido que espera. Los pedidos seguidos esperan todos su turno (`queue: max`).
- Sin el proxy de casa, el trabajo sale sin gastar un intento del vídeo. Si YouTube pide «no soy un robot», se
  para de bajar vídeos (todos, no solo ese) durante `pausa_robot_h` (8 h; los pedidos a mano no esperan). Antes de
  bajar nada se leen las traducciones que ya tiene YouTube: si no se pueden leer, no se gasta ni proxy ni IA.
  Hasta 45 min solo; a mano, hasta 90.
- Si dos trabajos cogen el mismo vídeo a la vez, cada uno con su `trabajo_id`, al mezclar el estado gana el que ya
  estaba en la rama y el otro se retira (y avisa si era un pedido a mano).

## Pruebas

```
python -m pytest -q tests/
python tests/test_idiomas.py
```

Sin red (se simula). Las de audio usan ffmpeg de verdad si está instalado.
