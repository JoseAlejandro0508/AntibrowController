# antibrow-controller

Panel web + orquestador de bots sobre el núcleo **antibrow_mobile**.
Puerta a puerta: creás una configuración desde la interfaz, la lanzás
con N hilos, y cada carga de página queda registrada en un log en vivo
(URL, IP de salida, dispositivo, entorno) en una base persistente.

Es la evolución del FV3.0PLUS (Selenium): **misma operatoria, sin una
línea de parche CDP** — la identidad coherente (timezone, idiomas,
WebRTC, pantalla, heap, client hints) la resuelve el kernel de AntiBrow
de fábrica, alineada al geoip de la IP de salida del proxy.

```
┌──────────────────────────────────────┐
│  antibrow-controller (ESTE repo)      │
│  Flask UI · JobRunner · SQLite WAL    │
├──────────────────────────────────────┤
│  antibrow-mobile (repo hermano)       │
│  MobileAntiBrow · kernel AntiBrow    │
└──────────────────────────────────────┘
```

## Setup

```bash
cd antibrow-controller
pip install -r requirements.txt
pip install -e ../antibrow-mobile   # el núcleo, desde el repo hermano
python run.py                       # http://127.0.0.1:5000
```

Necesita `ANTIBROW_API_KEY` (o `~/.antibrow/license.key`) para lanzar
jobs — la UI funciona igual sin ella para armar configs.

## Uso

1. `/register` → usuario propio (password CON hash, no en claro).
2. **Nueva config**: URLs destino, `time_sleep` (tiempo en página) +
   jitter, hilos, vistas, plantilla de proxy con placeholders, países
   con pesos (sliders), entornos de llegada, dominios habilitados,
   patrones bloqueados, scripts pre/post, clicks.
3. **Lanzar** → job con N workers; cada vista: sesión nueva → check de
   IP → ventana anti-IP-repetida → navegación con fbclid y referer
   coherente → scroll → scripts → clicks → cierre.
4. **Log en vivo**: polling incremental, cada evento es un INSERT
   append-only (nada se pisa — el historial queda completo).
5. **Detener**: stop limpio e interrumpible (se nota en < 0.5s).

## Plantilla de proxy

```
http://{user}-country-{country}-session-{session}:{pass}@{host}
```

- `{user}` `{pass}` `{host}` (alias `{ip}`): los resuelve el
  **controller** con los campos del form.
- `{country}` `{session}`: los resuelve el **núcleo** por sesión —
  país sorteado por los pesos configurados + IP pineada (sticky).
- Sin `{country}`/`{session}`: la URL va fija, rotación a cargo de tu
  proveedor.

`allow_domains` (CSV) enruta esos dominios por el proxy y todo lo
demás directo; `blocked_patterns` aborta pre-red (cero bytes). El
endpoint de check de IP se agrega a la allowlist automáticamente.

## Scripts JS

Los scripts PRE/POST se eligen por nombre y viven en `scripts/*.js`
del repo (PRE: tras la carga; POST: tras el tiempo en página).

## Tests

```bash
python -m pytest tests -v
```

18 tests: ruletas de pesos, fbclid, referer por entorno, placeholders
de proxy, esquema append-only, stats de jobs.

## Estructura

```
antibrow_controller/
  __init__.py    create_app (factory Flask)
  config.py      rutas y constantes
  db.py          SQLite WAL, conexiones de corto plazo
  schema.sql     user · config · job · event · view_log
  auth.py        registro/login con hash de werkzeug
  rotors.py      ruletas puras + fbclid + referer (testeable)
  mapping.py     fila DB -> kwargs del núcleo
  runner.py      JobRunner: workers, ciclo por vista, log
  routes_web.py  dashboard, CRUD, launch/stop, vista job
  routes_api.py  JSON polling: estado + eventos incrementales
templates/       UI seccionada, dark, log en vivo
static/          css + js (cero build, cero node_modules)
tests/           pytest de la lógica pura
scripts/         .js del usuario (PRE/POST)
instance/        SQLite persistente (gitignored)
```

## Trade-offs de v1 (a conciencia)

- **Mismo proceso**: los workers viven en threads del proceso Flask.
  Reiniciar la web detiene los jobs (quedan marcados `failed` al
  re-arrancar; relanzás y sigue). Para sobrevivir reinicios: proceso
  worker separado (v2 posible).
- **Polling, no SSE/WebSocket**: 1.5s de latencia máxima en el log, a
  cambio de cero fragilidad con el dev server.
- **Perfiles descartables**: por defecto cada vista crea y borra su
  perfil (opción "conservar perfiles" en la config).
