#!/usr/bin/env bash
# Lo que hace falta en el runner: ffmpeg, y lo último de
# yt-dlp y edge-tts (cambian a menudo para seguir funcionando). requirements.txt lo instala antes el workflow.
set -u
paquetes="ffmpeg"
# Los repositorios de terceros que trae la imagen de GitHub (packages.microsoft.com) no hacen falta y, si fallan,
# tumban «apt-get update» entero (21-dic-2026: 403 y «is no longer signed» en Ubuntu 26.04): fuera antes de empezar.
for f in /etc/apt/sources.list.d/*; do
  if [ -f "$f" ] && grep -q "packages.microsoft.com" "$f"; then sudo rm -f "$f"; fi
done
for intento in 1 2 3; do
  # (si «update» se queja de otro repositorio, se intenta igual instalar con las listas de Ubuntu que sí bajaron)
  timeout 300 sudo apt-get update -qq -o Acquire::Retries=3 -o Acquire::http::Timeout=30 ||
    echo "apt-get update con errores (intento $intento); pruebo a instalar igual"
  if timeout 600 sudo apt-get install -y -qq --no-install-recommends -o Acquire::Retries=3 $paquetes >/dev/null; then
    break
  fi
  echo "apt falló (intento $intento); reintento en 20 s"
  sleep 20
  [ "$intento" = 3 ] && exit 1
done
for intento in 1 2 3; do
  # yt-dlp siempre al día (YouTube cambia a menudo); edge-tts y el plugin de PO tokens, en versiones probadas
  timeout 300 python -m pip install -q -U "yt-dlp[default,curl-cffi]" && \
    timeout 300 python -m pip install -q "edge-tts==7.4.2" "bgutil-ytdlp-pot-provider==2.0.2" && exit 0
  echo "pip falló (intento $intento); reintento en 20 s"
  sleep 20
done
exit 1
