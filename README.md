# antibrow-controller

Panel web + orquestador de bots de tráfico sobre el núcleo **antibrow_mobile**
(kernel de AntiBrow). Definís configuraciones desde la interfaz, las lanzás
con N hilos, y cada carga de página queda registrada en un **log en vivo**
(URL, IP de salida, dispositivo, entorno, score) sobre una **base de datos
persistente**.

Es la evolución operativa del FV3.0PLUS (Selenium): **misma operatoria,
cero parches CDP** — la identidad coherente (timezone, idiomas, WebRTC,
pantalla, heap, client hints) la resuelve el kernel de AntiBrow de fábrica,
alineada al geoip de la IP de salida del proxy.

---

## ⚡ Cómo se arranca

```bash
# 1. dependencias del controller
cd antibrow-controller
python -m venv .venv              # (opcional: venv propio)
.venv\Scripts\activate             # Windows
pip install -r requirements.txt

# 2. el núcleo, desde el repo hermano (editable)
pip install -e ../antibrow-mobile

# 3. el checker de IPs, desde el otro repo hermano (editable)
pip install -e ../IpCheckerApi

# 4. arrancar
python run.py
# → http://127.0.0.1:5000
```

Primer uso: `/register` → creás tu usuario (password con hash, no en
claro) → **Nueva config** → **Lanzar** → mirás el log en vivo.

> Para lanzar jobs necesitás una API key de AntiBrow activa:
> variable de entorno `ANTIBROW_API_KEY` o `~/.antibrow/license.key`.
> Sin ella, la UI funciona igual para crear/editar configs y el error
> te dice exactamente cómo resolverla.

---

## 📦 Dependencias

| Paquete | Origen | Para qué |
|---|---|---|
| `flask` | PyPI | La web (factory + blueprints) |
| `antibrow-mobile` | `pip install -e ../antibrow-mobile` | El núcleo: identidades móviles coherentes, firewall, forwarder |
| `ipscore` | `pip install -e ../IpCheckerApi` | IP check: score de riesgo 0–100 por IP (scraper de ipscore.me con proxies rotativos propios) |
| `pytest` | PyPI | Los 24 tests del proyecto |

Python 3.10+. SQLite embebido (WAL) — nada que instalar de base de datos.

---

## 🧭 Cómo funciona

```
┌───────────────────────────────────────────────┐
│  antibrow-controller (ESTE repo)               │
│  Flask UI · JobRunner (N workers) · SQLite     │
├───────────────────────────────────────────────┤
│  antibrow-mobile (núcleo, repo hermano)        │
│  MobileAntiBrow · kernel AntiBrow             │
│  ipscore (repo hermano) · score de IPs        │
└───────────────────────────────────────────────┘
```

### El ciclo de CADA vista (por worker)

```
sesión nueva (perfil único) bajo proxy
  → traer la IP de salida (endpoint propio, va por el proxy)
  → ventana anti-IP-repetida       (query local, gratis — si ya se usó
                                    en X días: skip y próxima)
  → IP CHECK (si está activado)     (cache-first, ver abajo — si el
                                    score supera el umbral: sesión
                                    cerrada y próxima)
  → elegir URL (sesgo humano) + fbclid sintético
  → goto con referer coherente al entorno sorteado (facebook_app →
    lm.facebook / chrome_facebook → m.facebook)
  → scroll al target → scripts PRE → permanencia (time_sleep + jitter)
  → scripts POST → clicks (targets + ads en shadow root)
  → registrar vista (DB) → cerrar sesión → pausa anti-detect
```

Todo lo que ocurre queda como **eventos append-only** (un INSERT por
evento — nada se pisa): el panel de log en vivo hace polling
incremental cada 1.5s y ves IP cargada, página cargada, próxima
iteración, skips y errores, cada uno con su worker y timestamp.

### Plantilla de proxy (la regla de oro)

```
http://{user}-country-{country}-session-{session}:{pass}@{host}
```

- `{user}` `{pass}` `{host}` (alias `{ip}`) → los resuelve el
  **controller** con los campos del form.
- `{country}` `{session}` → pasan **INTACTOS al núcleo**: país sorteado
  por los pesos que configuraste + IP pineada por sesión (sticky).
- `allow_domains` (CSV): esos dominios salen por el proxy, todo lo
  demás sale directo (forwarder local; el upstream solo ve allowlist).
- `blocked_patterns` (CSV): abort pre-red, cero bytes.
- El endpoint de check de IP se agrega solo a la allowlist.

### 🛡️ IP Check — score de riesgo (integración con ipscore)

Por config (perfil) activás/desactivás el IP check y fijás el **score
máximo aceptado** (0–100; 100 = máximo riesgo, umbral por defecto 30).

Con el check ACTIVO, cada IP de sesión pasa por este flujo:

```
¿está en la base local marcada como RIESGO?
   sí  → sesión cerrada, skip, SIN consultar el checker (gratis —
         "riesgo siempre va a ser riesgo": una IP de riesgo jamás
         se re-consulta)
   no  → consultar ipscore → score → guardar en la base local
         score ≤ umbral → IP válida → flujo normal
         score > umbral → sesión cerrada, IP marcada de riesgo
                         (risk=1) y próxima iteración
```

- **La base local (`ip_cache`) guarda IP + score al lado** (más nivel
  de riesgo y contador de apariciones): información reutilizable que
  te ahorra consultas.
- **Las IPs con buen score se RE-COMPRUEBAN** en visitas siguientes,
  porque el score cambia con el tiempo (una IP puede degradarse).
  Las de riesgo, nunca.
- **Proxies del checker**: ipscore.me rate-limitea por IP, así que el
  checker consulta a través de SUS PROPIOS proxies (CSV en la config).
  Vacío = consultas directas (solo para pruebas, con warning en el log).
- **Checker caído/bloqueado** → la vista continúa sin score con un
  warn (fail-open): un 429 de ipscore.me no te frena el bot entero.
- Con el check **DESACTIVADO** → ni consulta ni cache: el paso se
  salta por completo y el flujo es el clásico.

### Scripts JS

PRE/POST se eligen por nombre y viven en `scripts/*.js` del repo
(PRE: tras la carga; POST: tras el tiempo en página).

---

## 🗂️ Estructura

```
antibrow_controller/
  __init__.py    create_app (factory Flask) + filtro from_json
  config.py      rutas y constantes
  db.py          SQLite WAL, conexiones de corto plazo por llamada
  schema.sql     user · config · job · event · view_log · ip_cache
  auth.py        registro/login con hash de werkzeug + login_required
  rotors.py      reglas puras: ruletas de pesos, sesgo humano de URLs,
                 fbclid, referer por entorno (100% testeable offline)
  mapping.py     fila DB -> kwargs del núcleo; placeholders del proveedor
  ipcheck.py     puerto a ipscore + cache de IPs + decisión de riesgo
  runner.py      JobRunner: N workers, ciclo por vista, stop interrumpible,
                 ventana anti-IP-repetida, gate de score, cap de errores
  routes_web.py  dashboard, CRUD de configs, launch/stop, vista de job
  routes_api.py  JSON: /api/job/<id>/events?after=<cursor> (polling
                 incremental del log) + /api/job/<id>/views
templates/       dashboard · form seccionado (sliders de países) · job
static/          style.css (dark) + app.js (polling, cero build)
tests/           24 tests: rotors, mapping, db/runner, ipcheck
scripts/         .js del usuario (PRE/POST)
instance/        SQLite persistente (gitignored)
```

## ✅ Tests

```bash
python -m pytest tests -v
```

24 tests 100% offline: ruletas de pesos, forma del fbclid, referer por
entorno, placeholders de proxy (con la garantía de que `{country}` y
`{session}` pasan intactos), esquema append-only, stats de jobs, y el
flujo completo del ipcheck (cache de riesgo sin re-consulta, re-check
de IPs buenas, fail-open sin cachear basura).

## ⚖️ Trade-offs de v1 (a conciencia)

- **Mismo proceso**: los workers viven en threads del proceso Flask.
  Reiniciar la web detiene los jobs (al re-arrancar quedan marcados
  `failed` y relanzás donde quieras — el estado persiste en DB).
  Para sobrevivir reinicios: proceso worker separado (v2).
- **Polling, no SSE/WebSocket**: latencia máxima de 1.5s en el log a
  cambio de cero fragilidad.
- **Perfiles descartables**: cada vista crea y borra su perfil por
  defecto (opción de conservarlos en la config).
- **El esquema no se migra solo**: si cambiás `schema.sql` con datos
  que querés conservar, migrá a mano (v1 borra y recrea: `del
  instance\antibrow.sqlite`).
