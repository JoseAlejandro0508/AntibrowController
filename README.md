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
claro) → **Ajustes** (proxys del checker, ver abajo) → **Nueva config**
→ **Lanzar** → mirás el log en vivo.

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
- **Solo first-party** (checkbox + dominios extra): el guard del núcleo
  — aborta toda request de terceros pre-red (semántica exacta de
  `examples/firewallTest.py`: match de host **exacto o subdominio**,
  NUNCA substring — `party.com.evil.net` no cuela). Los dominios de tus
  URLs y el endpoint de check de IP entran solos; el campo extra es
  para redirects/CDNs del mismo sitio. Beneficio medido en el núcleo:
  sin terceros colgados, el evento `load` llega determinista. Y las
  stats de tráfico quedan limpias de ad-tech (abort pre-red = cero
  bytes para terceros).
- El endpoint de check de IP se agrega solo a la allowlist.

### 🛡️ IP Check — score de riesgo (integración con ipscore)

Por config (perfil) activás/desactivás el IP check y fijás el **score
máximo aceptado** (0–100; 100 = máximo riesgo, umbral por defecto 30).
**Los proxys del checker viven en la configuración GLOBAL** (Ajustes),
no en el perfil.

**FAIL-CLOSED**: con el check activo, la vista OBLIGATORIAMENTE pasa
el score. Si el checker falla, la vista se bloquea completa (no hay
fail-open) — y si cae `checker_max_failures` veces CONSECUTIVAS
(ajuste global, default 5), **TODO el flujo se detiene** con el
registro del error en el log y el job cerrado como `failed`.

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
- Con el check **DESACTIVADO** → ni consulta ni cache: el paso se
  salta por completo y el flujo es el clásico.

### ⚙️ Ajustes globales

Página **Ajustes** (por encima de los perfiles):

- `checker_proxies`: CSV de proxys propios del checker — ipscore.me
  rate-limitea por IP, así que el checker NO sale por los proxys del
  bot. Vacío = consultas directas (solo pruebas, con warning).
- `checker_max_failures`: caídas consecutivas que paran TODO el job.
- `max_threads`: cap global de workers por job.
- `ip_endpoint`: default para configs nuevas.

### 📊 Estadísticas (por perfil y globales)

**Tráfico bajo proxy, medido de verdad**: el forwarder del núcleo
registra cada conexión con `{host, decision, bytes_up, bytes_down}` —
solo la decisión `"proxy"` cuenta (lo directo jamás tocó el upstream).
Por cada vista el runner vuelca eso a `traffic_log` y el log en vivo
muestra cuánto pasó y el host top. En las páginas de estadísticas:

- **Por perfil** (`📊` en el dashboard): gráfico de **pastel de vistas
  por país** (SVG server-side), **tabla de hosts con su tráfico**,
  tráfico total, **rendimiento del proxy** (`1 GB ≈ N vistas` según tu
  consumo promedio real) y **velocidad**: vistas/min ahora, promedio
  histórico, proyección por hora y por día.
- **Globales** (`📊 Stats globales`): pastel por país de todos los
  perfiles + todas las fuentes de tráfico por host con su bytes al
  lado + rendimiento global por GB.
- Requiere `allow_domains` en el perfil: sin allowlist no hay
  forwarder y el tráfico va por el proxy nativo del kernel (invisible
  a esta medición — se documenta, no se inventa).

### 🔁 Multi-proveedor con failover

Un perfil puede llevar **varios proveedores de proxy** (el principal
son los campos clásicos; los adicionales van en las filas dinámicas
de la sección Proxy). Cuando el proveedor activo recicle
**N IPs repetidas consecutivas** (campo `provider_switch_after`,
0 = nunca brincar), el runner brinca al siguiente (round-robin: del
último vuelve al primero) y **reconstruye la sesión con SU proxy en
caliente**. Una vista válida resetea la cuenta; el cap de intentos
del job es la red de seguridad si TODOS los pools están quemados.
Cada proveedor valida solo en el `launch` (proxy vacío, `{country}`
sin países → error claro antes de arrancar). El cambio queda como
evento `provider_switch` en el log en vivo.

### ⏰ Programador (scheduler)

En el form del perfil, campo **Programar disparo** (`datetime-local`):
a esa hora local el runner dispara la config automáticamente
(one-shot: se limpia al disparar). El dashboard muestra el ⏰ con la
hora y un botón para cancelar. El scheduler corre cada 30s; si el
disparo falla (núcleo, checker, proxy), el error queda registrado en
Ajustes y el programa se limpia igual (sin reintentos infinitos).

### 🎯 Selección humana de URLs

Fiel al `HumanBiasedSelector` del FV3.0PLUS (verificado contra su
código): refuerzo **ADITIVO** — `weights[selected] += 1.2` — que
genera el sesgo orgánico suave (la favorita crece linealmente, no
exponencialmente). Cada vista sortea la URL destino de la lista del
perfil con esos pesos vivos.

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
  schema.sql     user · config · job · event · view_log · ip_cache ·
                 setting (globals) · traffic_log
  auth.py        registro/login con hash de werkzeug + login_required
  rotors.py      reglas puras: ruletas de pesos, selector humano de
                 URLs (refuerzo aditivo fiel al original), fbclid,
                 referer por entorno (100% testeable offline)
  mapping.py     fila DB -> kwargs del núcleo; placeholders del proveedor
  ipcheck.py     puerto a ipscore + cache de IPs + decisión de riesgo
  settings.py    configuración GLOBAL (proxys del checker, caps)
  stats.py       tráfico desde routing_log, pasteles SVG, velocidades
  runner.py      JobRunner: N workers, fail-closed del checker, stop
                 interrumpible, tráfico por vista, programador (30s)
  routes_web.py  dashboard, CRUD, launch/stop, ajustes, estadísticas
  routes_api.py  JSON/SVG: polling del log, stats por config, pasteles
templates/       dashboard · form seccionado · job · ajustes · stats
static/          style.css (dark) + app.js (polling, cero build)
tests/           33 tests: rotors, mapping, db/runner, ipcheck, stats
scripts/         .js del usuario (PRE/POST)
instance/        SQLite persistente (gitignored)
```

## ✅ Tests

```bash
python -m pytest tests -v
```

33 tests 100% offline: ruletas de pesos, forma del fbclid, referer por
entorno, placeholders de proxy, **selector humano con refuerzo aditivo
verificado contra el original**, esquema append-only, stats de jobs,
fail-closed del checker (caídas consecutivas matan el job), tráfico
desde routing_log, pasteles SVG y ajustes globales.

## ⚖️ Trade-offs de v1 (a conciencia)

- **Mismo proceso**: los workers viven en threads del proceso Flask.
  Reiniciar la web detiene los jobs (al re-arrancar quedan marcados
  `failed` y relanzás donde quieras — el estado persiste en DB).
  Para sobrevivir reinicios: proceso worker separado (v2).
- **Polling, no SSE/WebSocket**: latencia máxima de 1.5s en el log a
  cambio de cero fragilidad.
- **Perfiles descartables**: cada vista crea y borra su perfil por
  defecto (opción de conservarlos en la config).
- **Migración de esquema automática y NO destructiva**: `init_db` crea
  tablas faltantes (`CREATE IF NOT EXISTS`) y agrega columnas nuevas
  por `ALTER TABLE` (lista explícita `MIGRATIONS` en `db.py`). La DB
  **nunca** se borra para evolucionar el esquema — aprendido por
  incidente real: la regla es dura, la persistencia es la feature.
