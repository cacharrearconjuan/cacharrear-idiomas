#!/usr/bin/env bash
# Lo que hace falta en el runner: ffmpeg, y lo último de
# yt-dlp y edge-tts (cambian a menudo para seguir funcionando). requirements.txt lo instala antes el workflow.
set -u
paquetes="ffmpeg"
for intento in 1 2 3; do
  if timeout 300 sudo apt-get update -qq -o Acquire::Retries=3 -o Acquire::http::Timeout=30 &&
     timeout 600 sudo apt-get install -y -qq --no-install-recommends -o Acquire::Retries=3 $paquetes >/dev/null; then
    break
  fi
  echo "apt falló (intento $intento); reintento en 20 s"
  sleep 20
  [ "$intento" = 3 ] && exit 1
done
for intento in 1 2 3; do
  timeout 300 python -m pip install -q -U "yt-dlp[default,curl-cffi]" edge-tts bgutil-ytdlp-pot-provider && exit 0
  echo "pip falló (intento $intento); reintento en 20 s"
  sleep 20
done
exit 1
