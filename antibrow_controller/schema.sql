-- antibrow_controller schema — SQLite persistente (modo WAL)
-- Todo lo que el ejemplo pisaba en una fila unica, aca es append-only.

CREATE TABLE IF NOT EXISTS user (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  created TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Una "configuracion" = lo que el ejemplo llamaba asociatedAccounts,
-- pero con JSON donde habia CSV planos y con nombre legible.
CREATE TABLE IF NOT EXISTS config (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  author_id INTEGER NOT NULL REFERENCES user(id),
  name TEXT NOT NULL,
  created TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,

  -- objetivos
  urls TEXT NOT NULL,                  -- JSON array de URLs destino
  views INTEGER NOT NULL DEFAULT 10,   -- vistas validas TOTALES del job
  threads INTEGER NOT NULL DEFAULT 1, -- workers simultaneos
  time_sleep REAL NOT NULL DEFAULT 30, -- seg en pagina
  time_jitter REAL NOT NULL DEFAULT 20,-- + rand()*jitter
  pause REAL NOT NULL DEFAULT 10,     -- pausa entre vistas (anti-detect)

  -- proxy (plantilla con placeholders: {user} {pass} {host} se resuelven
  -- aca; {country} y {session} los resuelve EL NUCLEO por sesion)
  proxy_template TEXT NOT NULL,
  proxy_user TEXT DEFAULT '',
  proxy_pass TEXT DEFAULT '',
  proxy_host TEXT DEFAULT '',
  countries TEXT NOT NULL DEFAULT '{}',  -- JSON {codigo: peso}
  -- multi-proveedor: JSON array de proveedores extra (el principal son
  -- las columnas de arriba); tras N IPs repetidas CONSECUTIVAS el
  -- runner brinca al siguiente (round-robin). 0 = un solo proveedor.
  proxy_providers TEXT NOT NULL DEFAULT '[]',
  provider_switch_after INTEGER NOT NULL DEFAULT 0,

  -- identidad
  env_probabilities TEXT NOT NULL DEFAULT '{"facebook_app": 85, "chrome_facebook": 15}',
  referer_mode TEXT NOT NULL DEFAULT 'auto', -- auto|custom|none
  custom_referer TEXT DEFAULT '',
  headless INTEGER NOT NULL DEFAULT 0,
  real_fingerprint INTEGER NOT NULL DEFAULT 0,
  geo_probe INTEGER NOT NULL DEFAULT 1,

  -- red
  allow_domains TEXT NOT NULL DEFAULT '[]',   -- JSON array -> por proxy
  blocked_patterns TEXT NOT NULL DEFAULT '[]', -- JSON array -> abort pre-red
  ip_endpoint TEXT NOT NULL DEFAULT 'https://api.ipify.org/?format=json',

  -- solo first-party (guard del nucleo, ver mapping.make_solo_first_party):
  -- aborta toda request cuya host NO sea party (match exacto o sufijo
  -- con punto, JAMAS substring — semantica de examples/firewallTest.py)
  sfp_enabled INTEGER NOT NULL DEFAULT 0,
  sfp_domains TEXT NOT NULL DEFAULT '[]',  -- JSON array: parties extra

  -- ip check (score de riesgo via ipscore)
  -- los proxies del checker viven en la config GLOBAL (tabla setting)
  ip_check_enabled INTEGER NOT NULL DEFAULT 0,
  ip_check_max_score REAL NOT NULL DEFAULT 30, -- score <= umbral: valida

  -- programador: one-shot ISO local, vacio = sin programa
  scheduled_at TEXT NOT NULL DEFAULT '',

  -- banco de sesiones (pool de checkers -> cola pre-aprobada)
  pool_enabled INTEGER NOT NULL DEFAULT 0,   -- llenar el banco
  pool_threads INTEGER NOT NULL DEFAULT 2,   -- hilos de chequeo paralelos
  pool_consume INTEGER NOT NULL DEFAULT 0,    -- workers consumen del banco

  -- comportamiento en pagina
  scripts_pre TEXT NOT NULL DEFAULT '[]',   -- nombres de scripts/*.js
  scripts_post TEXT NOT NULL DEFAULT '[]',
  scroll_target TEXT DEFAULT '',
  inject_fbclid INTEGER NOT NULL DEFAULT 1,

  -- clicks
  click_targets TEXT NOT NULL DEFAULT '[]',  -- JSON array de selectores
  ads_click INTEGER NOT NULL DEFAULT 0,
  ads_host_attr TEXT DEFAULT '',  -- valor del data-type del shadow host
  ads_selector TEXT DEFAULT '',   -- selector css dentro del shadow root
  click_prob REAL NOT NULL DEFAULT 0,

  -- control
  ip_reuse_days INTEGER NOT NULL DEFAULT 2, -- ventana anti-IP-repetida
  keep_profiles INTEGER NOT NULL DEFAULT 0,  -- 0: borra perfil tras usarlo

  UNIQUE (author_id, name)
);

-- Un job = una corrida de una config. Estado en DB + liveness en memoria.
CREATE TABLE IF NOT EXISTS job (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  config_id INTEGER NOT NULL REFERENCES config(id),
  author_id INTEGER NOT NULL REFERENCES user(id),
  status TEXT NOT NULL DEFAULT 'running',  -- running|stopping|done|stopped|failed
  started TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  ended TIMESTAMP
);

-- El log en vivo: append-only, un INSERT por evento (nunca UPDATE).
CREATE TABLE IF NOT EXISTS event (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id INTEGER NOT NULL REFERENCES job(id),
  worker TEXT DEFAULT '',
  ts TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  level TEXT NOT NULL DEFAULT 'info',  -- info|warn|error|skip
  kind TEXT NOT NULL DEFAULT 'log',     -- job_start|session_open|page_loaded|...
  detail TEXT DEFAULT '',
  url TEXT DEFAULT '',
  ip TEXT DEFAULT '',
  country TEXT DEFAULT '',
  profile TEXT DEFAULT '',
  environment TEXT DEFAULT '',
  model TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_event_job ON event(job_id, id);

-- Registro de vistas validas (como la tabla Views del ejemplo).
CREATE TABLE IF NOT EXISTS view_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id INTEGER NOT NULL REFERENCES job(id),
  config_id INTEGER NOT NULL REFERENCES config(id),
  domain TEXT NOT NULL,
  ip TEXT NOT NULL,
  country TEXT NOT NULL,
  ua TEXT NOT NULL,
  profile TEXT NOT NULL,
  environment TEXT NOT NULL,
  fingerprint TEXT NOT NULL DEFAULT '',  -- JSON: la huella COMPLETA de
                                         -- esa simulacion (modelo, cores,
                                         -- RAM, pantalla, build, ua...)
  created TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_viewlog_ip ON view_log(ip, domain, created);

-- Cache de IPs con su score (la "base de IPs de riesgo"):
-- * risk=1  -> marcada de riesgo: NUNCA se re-consulta el checker
--              (riesgo es riesgo); el skip por cache es gratis.
-- * risk=0  -> buen score: se re-comprueba en la proxima visita porque
--              el score cambia con el tiempo.
-- * hits    -> cuantas veces aparecio en sesiones (info reutilizable).
-- * data    -> payload COMPLETO del checker (JSON): pais, ISP, flags,
--              fuentes — conocimiento reaprovechable, cero re-scrape.
CREATE TABLE IF NOT EXISTS ip_cache (
  ip TEXT PRIMARY KEY,
  score REAL NOT NULL,
  risk INTEGER NOT NULL DEFAULT 0,
  level TEXT NOT NULL DEFAULT '',
  hits INTEGER NOT NULL DEFAULT 0,
  data TEXT NOT NULL DEFAULT '',  -- payload COMPLETO del checker (JSON)
  checked_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- BANCO DE SESIONES (cola de sesiones pre-aprobadas, modelo unificado):
-- el pool de checkers llena; los jobs consumen FIFO por antiguedad
-- (dentro del pais y la ventana del proveedor). status:
--   queued  -> esperando worker
--   used    -> genero vista (consumida)
--   expired -> vencio la ventana del proveedor: INUTILIZABLE pero se
--              CONSERVA como conocimiento (la IP no se olvida jamas)
-- La unicidad de IP dentro de la ventana la garantiza el llenado
-- (no se almacenan repetidas); el conocimiento del IP vive en ip_cache.
CREATE TABLE IF NOT EXISTS session_pool (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  config_id INTEGER NOT NULL REFERENCES config(id),
  provider TEXT NOT NULL,          -- label del proveedor del perfil
  country TEXT NOT NULL,
  sid TEXT NOT NULL,
  ip TEXT NOT NULL,
  score REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued',
  created TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  used_at TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_pool_take ON session_pool(status, provider, country, created);

-- Configuracion GLOBAL del proyecto (proxy del checker, caps, defaults):
-- key-value con defaults en codigo (ver settings.py).
CREATE TABLE IF NOT EXISTS setting (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- Trafico bajo proxy: un INSERT por host por vista (desde el
-- routing_log del forwarder del nucleo — la verdad de red, auditable).
CREATE TABLE IF NOT EXISTS traffic_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id INTEGER NOT NULL REFERENCES job(id),
  config_id INTEGER NOT NULL REFERENCES config(id),
  ip TEXT NOT NULL DEFAULT '',
  host TEXT NOT NULL,
  bytes INTEGER NOT NULL DEFAULT 0,
  created TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_traffic_job ON traffic_log(job_id, id);
CREATE INDEX IF NOT EXISTS idx_traffic_host ON traffic_log(host);
