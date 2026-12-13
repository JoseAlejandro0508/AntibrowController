#!/bin/sh
# Entrada del container: pantalla virtual + servidor.
set -e

# El kernel de AntiBrow SIEMPRE abre una ventana real en Linux — el
# checkbox "Headless" del form no agrega --headless ahi (el SDK usa
# el truco off-screen solo en Windows). En una VPS sin GUI no hay
# display -> "cannot open display" en CADA lanzamiento. Xvfb hace de
# pantalla invisible: cualquier config arranca igual, headless o no.
#
# IMPORTANTE: el guard es por SOCKET, no por la variable. Con
# ENV DISPLAY=:99 horneada en la imagen, la vieja guardia
# `if [ -z "$DISPLAY" ]` saltaba el arranque del Xvfb COMPLETO y el
# kernel moria con "Missing X server or $DISPLAY" en cada job
# (bug del commit 341a745: el ENV para las sesiones exec le robo la
# senal al guard).
export DISPLAY=:99
if [ ! -S /tmp/.X11-unix/X99 ]; then
  Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp >/tmp/xvfb.log 2>&1 &
  i=0
  while [ ! -S /tmp/.X11-unix/X99 ] && [ "$i" -lt 50 ]; do
    i=$((i + 1))
    sleep 0.1
  done
  if [ ! -S /tmp/.X11-unix/X99 ]; then
    echo "Xvfb no arranco (detalle en /tmp/xvfb.log):" >&2
    cat /tmp/xvfb.log >&2 || true
    exit 1
  fi
fi

# el volumen de la DB puede llegar vacio en el primer arranque
mkdir -p /app/instance

# gunicorn como PID 1: recibe SIGTERM de `docker compose stop` y
# apaga graceful (los jobs interrumpidos quedan `failed` — diseño v1)
exec "$@"
