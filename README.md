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
# 1. dependencias — TODO vive en ESTE repo: antibrow_controller +
#    antibrow_mobile + ipscore (merge de los tres proyectos)
cd antibrow-controller
python -m venv .venv              # (opcional: venv propio)
.venv\Scripts\activate             # Windows
pip install -r requirements.txt

# 2. arrancar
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

## 🐳 Docker — VPS Linux sin GUI o Windows

**Un único entorno** para las dos plataformas: en el VPS Debian/Ubuntu
sin escritorio y en Windows (Docker Desktop con backend WSL2) corre el
MISMO container Linux — por eso el kernel antibrow que se baja es el
linux64 en ambos lados (el SDK abstrae la plataforma).

### Requisitos

- Docker + Compose **v2.17 o superior** (en Windows: Docker Desktop
  con WSL2).
- **Un solo repo**: antibrow-controller es **autocontenido** — trae
  `antibrow_mobile/` e `ipscore/` en su raíz (el merge de los tres
  proyectos). Subís ESTA carpeta al VPS y listo: cero repos externos.

### Arranque

```bash
cd antibrow-controller
cp .env.example .env      # API key + secret + TZ (ver .env.example)
docker compose up -d --build
# → http://localhost:8000   (en el VPS: http://<ip>:8000)
```

Primer uso igual que en local: `/register` → Ajustes → Nueva config →
Lanzar. El **primer lanzamiento** tarda unos minutos: el container
baja el kernel linux64 (`fp-chromium-150-linux64.zip`) a `data/cache/`
— después queda cacheado en el volumen y no se re-baja jamás.

### Qué vive en volúmenes (Ley de no-pérdida)

| Host | Container | Qué es |
|---|---|---|
| `./data/db` | `/app/instance` | **SQLite — TODA tu data** |
| `./data/antibrow` | `/root/.antibrow` | `license.key` (alternativa a `ANTIBROW_API_KEY`) |
| `./data/cache` | `/root/.anti-detect-browser` | kernel descargado + perfiles |
| `./scripts` | `/app/scripts` | tus JS PRE/POST (se editan sin rebuild) |

**Backup consistente** (con el container corriendo — SQLite en WAL no
se copia bien a "capón"): `VACUUM INTO` hace una copia atómica:

```bash
docker compose exec app python -c "import sqlite3; sqlite3.connect('/app/instance/antibrow.sqlite').execute(\"VACUUM INTO '/app/instance/backup.sqlite'\")"
# → sale como ./data/db/backup.sqlite en el host; rotá a mano
```

O pará el container (`docker compose stop`) y copiá `./data/db/`
entero con rsync/tar.

### Detalles que importan

- **gunicorn con UN solo worker** (`--workers 1 --threads 16`): el
  JobRunner es un singleton por proceso con su scheduler (hilo cada
  30s) y los jobs viven en threads del proceso. N workers = N
  schedulers disparando el doble de jobs y peleando por SQLite. No es
  una preferencia: es el diseño del v1.
- **Xvfb (pantalla virtual)**: el kernel de AntiBrow **siempre abre
  una ventana real en Linux** — el checkbox "Headless" del form no
  agrega `--headless` ahí (el SDK solo usa el truco off-screen en
  Windows). Sin display en el VPS, cada lanzamiento moriría con
  "cannot open display". El entrypoint levanta `Xvfb :99`, exporta
  `DISPLAY` y cualquier config arranca.
- **`TZ` en `.env`**: el ⏰ programador dispara a la hora *local* del
  proceso. Sin `TZ`, la VPS corre en UTC y tus disparos se corren tu
  offset completo (tu "7:00" sale a las 7:00 de Greenwich).
- **Sin GPU**: el SDK ya pasa `--no-sandbox`, `--disable-dev-shm-usage`
  y render por software (SwiftShader) en Linux — flags pensados
  exactamente para Docker, así que ni falta hace `/dev/shm` ni GPU.
- **Licencia**: `ANTIBROW_API_KEY` en `.env` o el archivo
  `data/antibrow/license.key`. Sin ella la UI anda y el error del job
  te dice cómo resolverlo.
- El container se sirve con healthcheck propio (urllib contra
  `/login`) y logs rotados (3 × 10 MB) — en un VPS el disco no se llena.

### Tests adentro del container

```bash
docker compose run --rm app pytest tests
```

Van con DB tmp aislada (el conftest la monkeypatchea) — jamás tocan
`instance/`.

### Solución de problemas

| Síntoma | Causa / fix |
|---|---|
| Job falla con `LicenseError` | Falta `ANTIBROW_API_KEY` en `.env` o `data/antibrow/license.key` |
| El primer lanzamiento tarda | Descarga del kernel linux64 — solo la primera vez |
| `cannot open display` | No debería pasar (Xvfb lo evita): mirá `docker compose logs app` |
| Container en restart-loop | `docker compose logs app` — el healthcheck apunta a `/login` |
| Disparos ⏰ a la hora equivocada | `TZ` vacío en `.env` — la VPS corre en UTC |

---

## 📦 Dependencias

| Paquete | Origen | Para qué |
|---|---|---|
| `flask` | PyPI | La web (factory + blueprints) |
| `antibrow` | PyPI | Kernel anti-detect (fp-chromium + API estilo Playwright): identidad coherente de fábrica; baja el kernel al primer launch |
| `antibrow_mobile` | **este repo** (`antibrow_mobile/`) | El núcleo: identidades móviles coherentes, firewall, forwarder |
| `ipscore` | **este repo** (`ipscore/`) | IP check: score de riesgo 0–100 por IP (scraper de ipscore.me con proxies rotativos propios) |
| `pytest` | PyPI | Los tests del proyecto |

Python 3.10+. SQLite embebido (WAL) — nada que instalar de base de datos.

---

## 🧭 Cómo funciona

```
┌───────────────────────────────────────────────┐
│  antibrow-controller (ESTE repo, autocontenido)│
│  antibrow_controller/  Flask UI · JobRunner · │
│                        SQLite · scheduler      │
│  antibrow_mobile/      núcleo: identidades     │
│                        móviles · firewall ·    │
│                        forwarder               │
│  ipscore/              score de riesgo de IPs  │
│  (pip: antibrow → kernel fp-chromium)          │
└───────────────────────────────────────────────┘
```

### El ciclo de CADA vista (por worker)

```
FASE 0 — BANCO (si está activo): toma la sesión MÁS VIEJA del país
  sorteado dentro de la ventana del proveedor (FIFO: aprovechá antes
  de que venza). El score ya pasó al llenar — cero espera.
FASE 1 — PRE-CHECK (si el banco no tiene): sid nuevo + probe de IP por
  requests (~2s, SIN navegador) → gate de score (cache-first) →
  ventana anti-repetida (gratis). IP mala = descarte inmediato, sin
  timers ni launch (~8s vs ~30-50s del flujo viejo lanzando kernel
  para descubrir nada).
FASE 1b — VERIFICACIÓN POST-LAUNCH: el navegador confirma su IP real
  (goto in-browser). AMBOS proveedores reemplazan IPs caídas sin avisar
  (verificado en sus docs): si difiere de la pre-aprobada, la NUEVA se
  evalúa IN-SITU. Nunca una vista navega con una IP de estado
  desconocido.
  ├─ coincide → confianza total → flujo
  ├─ difiere + la nueva pasa → la vista sigue con la nueva
  └─ difiere + no pasa / goto falla (con check activo) → cierre YA
flujo normal:
  elegir URL (sesgo humano) + fbclid → goto con referer coherente al
  entorno sorteado (facebook_app → lm.facebook / chrome → m.facebook)
  → scroll → scripts PRE → permanencia (time_sleep + jitter)
  → scripts POST → clicks → registrar vista → cerrar
```

Los skips (riesgo, repetida, checker) reintentan **inmediato** — la
pausa anti-detect corre solo tras vistas completas. Todo queda como
eventos append-only: el panel de log muestra cada fase (`ip_probe`,
`ip_score`, `ip_verified`, `ip_mismatch`, `pool_take`, `pool_fill`).

### 🏦 Banco de sesiones (pool de checkers)

Por perfil: activás el **pool de checkers** (N hilos en paralelo) y
opcionalmente el **consumo FIFO**. El banco es la tabla
`session_pool` — sesiones pre-aprobadas a la cola:

- **Llenado**: cada hilo sortea país con las probabilidades DEL
  PERFIL (el banco respira como el perfil), proveedor activo, probe,
  **anti-repetida** (la IP no debe estar en el banco NI haber
  generado vista dentro de `ip_reuse_days`), gate de score → sesión a
  la cola con `(sid, ip, score)`.
- **LEY de integridad**: si el cheque falla, NADA se almacena — el
  banco contiene solo información real y verificada, siempre.
- **Consumo**: FIFO por antigüedad dentro del país (las más viejas
  primero — aprovechá antes de vencer). Banco vacío → pre-check
  propio como fallback, nunca se espera.
- **Llenado adaptativo por déficit**: el filler sortea país ponderado
  por **déficit** contra el objetivo (`pool_target_size` en Ajustes,
  default 30, repartido por los pesos del perfil) — el país hambriento
  se llena primero, el saturado descansa **sin quemar probes**
  (`pool_full` en el log), y el banco converge a tu regla en vez de
  desbalancearse (medido antes: co:80 vs us:8 contra 20%).
- **Rescate FIFO-global**: el worker sortea país con tu regla; si ese
  país no tiene stock, rescata la sesión más vieja de **cualquier**
  país (`pool_rescue` en el log) antes de pagar un pre-check — y usa
  el país DE LA FILA (el sid fue probeado con su país: otro país con
  ese sid le daría otra IP al gateway).
- **Ventanas por proveedor** (Ajustes, CSV `host:minutos`,
  defaults verificados de las docs): vencida = `expired`, jamás se
  usa — **pero no se borra**: la sesión muere, el conocimiento de su
  IP (en `ip_cache`) queda para siempre. Y una IP vencida no-usada
  **RENACE**: el re-llenado hace UPDATE de su fila (sid nuevo,
  created=now) — cero filas basura.
- **Conocimiento de IPs**: cada cheque guarda el **payload COMPLETO**
  del checker (`ip_cache.data`: país, ISP, flags, fuentes) — la
  próxima vez que esa IP aparezca, el score sale de la DB en cero
  segundos y cero scraping.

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

### 🧲 Checker sticky con rotación por fallos (semántica del usuario)

El proxy del checker NO rota por request: el sistema **pinea la
sesión que funciona** (marcador `{session}` en las URLs de Ajustes —
DataImpulse `;sessid.{session}`, NodeMaven `-sid-chk-{session}`) y
solo rota tras `checker_rotate_after` fallos CONSECUTIVOS: rotación
quirúrgica (nuevo tag → IP pineada nueva + siguiente URL base) sin
congelar nada. La lección medida: el rotativo puro hacía de cada
fetch una ruleta ante Cloudflare (31 `pool_unknown` en un job); el
sticky la convierte en un sorteo por vida de la IP, y un fetch que
responde (score ok o riesgo) **mantiene** la entrada. Sin `{session}`
la entrada queda rotativa pura como siempre.

### 📺 Logs separados + cola del banco en vivo

En la vista del job, **tabs de feed**: `todos` / `vistas` (workers) /
`pool checkers` — cada chequeo con su resultado: `pool_fill` (score
válido → encolada), `pool_risk` (score alto → NO encolada),
`pool_repeat` (repetida), `pool_unknown` (cheque falló, nada se
almacena), `checker_rotate` (rotación del checker), `pool_take`
(consumo FIFO). Y la página **🧲 Cola** por perfil (dashboard): el
estado del banco en vivo — readout (disponibles/consumidas/vencidas)
+ la cola en orden FIFO + historial cercano, refrescada cada 2s.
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
antibrow_mobile/  NÚCLEO merged (repo hermano absorbido): MobileAntiBrow,
                  identidades móviles, firewall, forwarder, environments
ipscore/          CHECKER merged (repo hermano absorbido): IPChecker,
                  StickyRotationProvider, parser de ipscore.me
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
