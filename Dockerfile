# ─────────────────────────────────────────────────────────────────
# antibrow-controller — UN entorno para VPS Linux sin GUI y para
# Windows (Docker Desktop/WSL2): en ambos el container corre Linux,
# así que el kernel antibrow es linux64 en todos lados.
#
# Sin directiva `# syntax=`: el fetch del frontend a Docker Hub se
# cae con bloqueos regionales (403 en auth.docker.io) — el frontend
# incorporado del daemon soporta todo lo que este build usa (contextos
# adicionales incluidos).
#
# Sin --network=host tampoco: BuildKit lo rechaza de fábrica
# ("network.host is not allowed") y compose no puede otorgarlo. El
# DNS del build y del runtime se fija en el daemon (Docker Desktop
# -> Settings -> Docker Engine -> "dns") o en el dns del servicio
# (ver compose.yaml). Medido en el equipo del usuario: con VPN
# encendida el resolver de la VM no hereda nada — "Temporary
# failure in name resolution" tanto en apt como en runtime.
# ─────────────────────────────────────────────────────────────────
FROM python:3.11-slim-bookworm

# Runtime del kernel fp-chromium: los mismos switches que el SDK pasa
# en Linux/Docker (--no-sandbox, --disable-dev-shm-usage, swiftshader
# para render por software: sin GPU de fábrica) necesitan estas libs
# de sistema. Xvfb = pantalla virtual: el kernel SIEMPRE abre ventana
# en Linux (ver entrypoint). tzdata: el ⏰ programador dispara a la
# hora LOCAL del proceso — sin zona, la VPS corre en UTC.
#
# libatomic1: CAUSA RAIZ VERIFICADA del "Connection closed while reading
# from the driver" en cada launch — el node de Playwright (driver CDP)
# la enlaza y moria al arrancar en este slim (--no-install-recommends
# no la trae). procps: sin ps/pkill el reaper del SDK no puede
# verificar identidad y 'antibrow reap' jamas mata un huerfano vivo.
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    tzdata \
    xvfb \
    fonts-liberation \
    fonts-noto-color-emoji \
    fonts-noto-cjk \
    libasound2 \
    libatomic1 \
    procps \
    libatk-bridge2.0-0 \
    libatk1.0-0 \
    libatspi2.0-0 \
    libcups2 \
    libcairo2 \
    libdbus-1-3 \
    libdrm2 \
    libexpat1 \
    libfontconfig1 \
    libfreetype6 \
    libgbm1 \
    libglib2.0-0 \
    libnspr4 \
    libnss3 \
    libpango-1.0-0 \
    libx11-6 \
    libxcb1 \
    libxcomposite1 \
    libxdamage1 \
    libxext6 \
    libxfixes3 \
    libxkbcommon0 \
    libxrandr2 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# dependencias de la web + las de los paquetes merged (antibrow ->
# playwright+cryptography, ipscore -> requests+bs4+lxml). NO hace
# falta `playwright install`: el SDK spawnea su propio fp-chromium
# y se conecta por CDP.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# la app entera: repo autoCONTENIDO — antibrow_controller/,
# antibrow_mobile/ e ipscore/ viven en la raiz (merge de los tres
# proyectos, cero repos externos). Los tests van adentro: corren con
# DB tmp, jamas tocan instance/
COPY . .
RUN mkdir -p instance

ENV PYTHONUNBUFFERED=1
# los paquetes merged se importan directo desde /app (sin pip install
# de los locales: gunicorn arranca aca y el cwd + PYTHONPATH los ven)
ENV PYTHONPATH=/app
# DISPLAY visible para TODO proceso del container (los jobs ya lo
# heredaban via entrypoint; las sesiones `docker compose exec` NO —
# y el kernel linux64 nunca va --headless: muere con "Missing X
# server or $DISPLAY" si no la ve)
ENV DISPLAY=:99

EXPOSE 8000

# sin curl/wget en slim: healthcheck con urllib contra una ruta pública
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/login', timeout=4)"

# entrypoint: levanta Xvfb (DISPLAY) y re-executa el CMD
ENTRYPOINT ["sh", "/app/docker/entrypoint.sh"]
# UN worker y obligatorio: el JobRunner es singleton por proceso con
# su scheduler y los jobs viven en threads del proceso — N workers =
# N schedulers disparando el doble y peleando por SQLite.
CMD ["gunicorn", "--workers", "1", "--threads", "16", "--worker-class", "gthread", "--bind", "0.0.0.0:8000", "--timeout", "120", "--access-logfile", "-", "run:app"]
