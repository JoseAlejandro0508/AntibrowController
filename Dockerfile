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
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    tzdata \
    xvfb \
    fonts-liberation \
    fonts-noto-color-emoji \
    fonts-noto-cjk \
    libasound2 \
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

# dependencias de la web primero (capa cacheada: cambia poco)
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# los repos hermanos llegan como contextos adicionales del build
# (compose: build.additional_contexts) — solo el mínimo que pide el
# build de setuptools: .venv, .git, datos y ejemplos quedan FUERA.
# pip resuelve el resto: antibrow -> playwright+cryptography,
# ipscore -> requests+bs4+lxml. NO hace falta `playwright install`
# (el SDK spawnea su propio fp-chromium y se conecta por CDP).
COPY --from=mobile pyproject.toml README.md /src/antibrow-mobile/
COPY --from=mobile antibrow_mobile /src/antibrow-mobile/antibrow_mobile
COPY --from=ipcheck pyproject.toml README.md /src/IpCheckerApi/
COPY --from=ipcheck src /src/IpCheckerApi/src
RUN pip install --no-cache-dir /src/antibrow-mobile /src/IpCheckerApi

# la app + tests (los tests van adentro: corren con DB tmp, jamás
# tocan instance/)
COPY . .
RUN mkdir -p instance

ENV PYTHONUNBUFFERED=1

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
