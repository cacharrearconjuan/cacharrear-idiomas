#!/usr/bin/env bash
# Trae o guarda el estado en la rama «estado». Guarda historial (un commit por cambio) y, si otro
# trabajo guardó entre medias (la ronda y un pedido a mano), mezcla los dos con herramientas/mezclar.py.
#   bash herramientas/estado.sh traer
#   bash herramientas/estado.sh guardar          (hasta 10 intentos)
#   bash herramientas/estado.sh guardar rapido   (hasta 3: la reserva a mitad de trabajo no espera tanto)
set -euo pipefail
MAX_INTENTOS=10
[ "${2:-}" = "rapido" ] && MAX_INTENTOS=3
REMOTO="${ESTADO_REMOTO:-https://github.com/${GITHUB_REPOSITORY:-}.git}"   # (ESTADO_REMOTO: solo para pruebas)
# El token va en una cabecera solo por variables de entorno de esta orden: ni en la dirección del remoto, ni en
# _estado/.git/config, ni en los argumentos de los procesos. El primer valor vacío borra la cabecera que deja
# actions/checkout en .git/config: con dos «Authorization» GitHub rechaza la petición (código 128).
if [ -n "${GH_TOKEN:-}" ]; then
  export GIT_CONFIG_COUNT=2
  export GIT_CONFIG_KEY_0="http.https://github.com/.extraheader" GIT_CONFIG_VALUE_0=""
  export GIT_CONFIG_KEY_1="http.https://github.com/.extraheader"
  GIT_CONFIG_VALUE_1="AUTHORIZATION: basic $(printf 'x-access-token:%s' "$GH_TOKEN" | base64 -w0)"
  export GIT_CONFIG_VALUE_1
fi
# Que git nunca se quede colgado 5 minutos (pasó 3 veces el 18-dic): corta si va a menos de 1 kB/s
# durante 20 s, y cada orden tiene además su propio tope.
export GIT_HTTP_LOW_SPEED_LIMIT=1000 GIT_HTTP_LOW_SPEED_TIME=20 GIT_TERMINAL_PROMPT=0

# reintentar SEGUNDOS ORDEN…: hasta 3 veces, cada una con tope de tiempo
reintentar() {
  local tope=$1; shift
  local i
  for i in 1 2 3; do
    if timeout "$tope" "$@"; then return 0; fi
    echo "git no respondió (intento $i); reintento" >&2
    sleep $((i * 4))
  done
  return 1
}

traer() {
  local codigo=1 i
  set +e
  for i in 1 2 3; do
    timeout 60 git ls-remote --exit-code --heads "$REMOTO" estado >/dev/null 2>&1
    codigo=$?
    [ "$codigo" = 0 ] || [ "$codigo" = 2 ] && break
    sleep $((i * 4))
  done
  set -e
  rm -rf _estado
  if [ "$codigo" = 0 ]; then
    reintentar 120 git clone -q --depth 1 --branch estado "$REMOTO" _estado || {
      rm -rf _estado; echo "::error::No se pudo bajar la rama «estado»"; exit 1; }
    cp _estado/estado.json _estado/.base.json 2>/dev/null || echo '{}' > _estado/.base.json
  elif [ "$codigo" = 2 ]; then
    echo "No hay rama «estado»: se empieza de cero"
    mkdir -p _estado && git -C _estado init -q -b estado && git -C _estado remote add origin "$REMOTO"
    echo '{}' > _estado/.base.json
  else
    echo "::error::No se pudo leer la rama «estado» (código $codigo). No sigo para no perder el estado."
    exit 1
  fi
}

guardar() {
  [ -d _estado ] || exit 0
  cd _estado
  [ -f estado.json ] || exit 0
  python3 -c 'import json,sys; json.load(open("estado.json"))' || { echo "::error::estado.json no es JSON válido; no lo guardo"; exit 1; }
  git config user.name "idiomas-bot"
  git config user.email "idiomas-bot@users.noreply.github.com"
  git add estado.json
  # Solo estado.json: nada de audios ni textos en esta rama pública.
  # Sin cambios nuevos: nada que hacer… salvo que quedara un commit sin subir (un «guardar rapido» que falló)
  if git rev-parse -q --verify HEAD >/dev/null && git diff --cached --quiet; then
    [ "$(git rev-parse HEAD)" = "$(git rev-parse -q --verify origin/estado 2>/dev/null || true)" ] && exit 0
  else
    git commit -q -m "estado"
  fi
  for i in $(seq 1 "$MAX_INTENTOS"); do
    if salida=$(timeout 90 git push -q origin HEAD:estado 2>&1); then
      cp estado.json .base.json
      exit 0
    fi
    # (git quita el token de las direcciones en sus mensajes)
    echo "No se pudo guardar (intento $i): $(echo "$salida" | tail -1 | cut -c1-160). Mezclo con lo último y reintento"
    sleep $(( (i < 6 ? i * 3 : 15) + RANDOM % 5 ))
    timeout 90 git fetch -q --depth 1 origin estado || continue
    # Si no se puede leer lo de la rama, se reintenta: con un «{}» la mezcla creería que el otro trabajo lo
    # borró todo y se perdería el estado (lo vio Gemini el 19-dic)
    if git cat-file -e FETCH_HEAD:estado.json 2>/dev/null; then
      git show FETCH_HEAD:estado.json > .suyo.json || continue
    else
      echo '{}' > .suyo.json                      # la rama existe pero aún sin estado.json
    fi
    python3 "$OLDPWD/herramientas/mezclar.py" .base.json estado.json .suyo.json > .mezcla.json || continue
    python3 -c 'import json; json.load(open(".mezcla.json"))' || continue
    mv .mezcla.json estado.json
    cp .suyo.json .base.json
    git reset -q --soft FETCH_HEAD
    git add estado.json
    git diff --cached --quiet || git commit -q -m "estado (mezclado)"
  done
  echo "::error::No se pudo guardar el estado"
  exit 1
}

"$1"
