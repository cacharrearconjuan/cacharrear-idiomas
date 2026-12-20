#!/usr/bin/env bash
# Lo que hace falta en el runner: ffmpeg, rsvg-convert y las fuentes Noto (árabe, chino, hindi), y lo último de
# yt-dlp y edge-tts (cambian a menudo para seguir funcionando). requirements.txt lo instala antes el workflow.
set -u
paquetes="ffmpeg librsvg2-bin fonts-noto-core fonts-noto-cjk fontconfig"
for intento in 1 2 3; do
  if timeout 300 sudo apt-get update -qq -o Acquire::Retries=3 -o Acquire::http::Timeout=30 &&
     timeout 600 sudo apt-get install -y -qq --no-install-recommends -o Acquire::Retries=3 $paquetes >/dev/null; then
    break
  fi
  echo "apt falló (intento $intento); reintento en 20 s"
  sleep 20
  [ "$intento" = 3 ] && exit 1
done
fc-cache -f >/dev/null 2>&1 || true
for intento in 1 2 3; do
  timeout 300 python -m pip install -q -U "yt-dlp[default,curl-cffi]" edge-tts && exit 0
  echo "pip falló (intento $intento); reintento en 20 s"
  sleep 20
done
exit 1
