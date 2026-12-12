/* antibrow_controller/static/app.js
 * 1) paises con sliders de peso (como el ejemplo, pero serializando a CSV)
 * 2) polling incremental del log de job (cursor por event id)
 * Cero dependencias: la UI no necesita build ni node_modules.
 */

// ---------------------------------------------------------------------
// form de config: sliders de paises
// ---------------------------------------------------------------------
function initConfigForm() {
  const codes = document.getElementById("countries");
  const rows = document.getElementById("countryRows");
  const weightsInput = document.getElementById("countryWeights");
  if (!codes || !rows) return;

  const parseWeights = () => {
    const out = {};
    (weightsInput.value || "").split(",").forEach((pair) => {
      const [code, val] = pair.split(":");
      if (code && val) out[code.trim()] = parseFloat(val);
    });
    return out;
  };

  const serialize = () => {
    const parts = [];
    rows.querySelectorAll(".country-row").forEach((row) => {
      const code = row.dataset.code;
      const val = row.querySelector("input[type=range]").value;
      row.querySelector(".weight").textContent = val + "%";
      if (code) parts.push(code + ":" + val);
    });
    weightsInput.value = parts.join(",");
  };

  const render = () => {
    const saved = parseWeights();
    const list = codes.value.split(",").map((c) => c.trim()).filter(Boolean);
    rows.innerHTML = "";
    const uniq = [...new Set(list)];
    uniq.forEach((code) => {
      const row = document.createElement("div");
      row.className = "country-row";
      row.dataset.code = code;
      const equal = uniq.length ? (100 / uniq.length).toFixed(1) : 0;
      const weight = saved[code] != null ? saved[code] : equal;
      row.innerHTML =
        "<span class='mono'>" + code + "</span>" +
        "<input type='range' min='0' max='100' step='1' value='" + weight + "'>" +
        "<span class='weight mono'>" + weight + "%</span>";
      row.querySelector("input[type=range]").addEventListener("input", serialize);
      rows.appendChild(row);
    });
    serialize();
  };

  codes.addEventListener("input", render);
  render();
}

// ---------------------------------------------------------------------
// form de config: filas de proveedores (failover multi-proxy)
// ---------------------------------------------------------------------
function initProviderRows() {
  const rows = document.getElementById("providerRows");
  const hidden = document.getElementById("providersJson");
  const addBtn = document.getElementById("providerAdd");
  if (!rows || !hidden || !addBtn) return;

  const serialize = () => {
    const items = [];
    rows.querySelectorAll(".provider-row").forEach((row) => {
      const template = row.querySelector(".p-template").value.trim();
      if (!template) return; // fila vacía: no se guarda
      items.push({
        template: template,
        user: row.querySelector(".p-user").value.trim(),
        pass: row.querySelector(".p-pass").value.trim(),
        host: row.querySelector(".p-host").value.trim(),
      });
    });
    hidden.value = JSON.stringify(items);
  };

  const addRow = (data) => {
    data = data || {};
    const row = document.createElement("div");
    row.className = "provider-row";
    const mk = (cls, ph, val) => {
      const inp = document.createElement("input");
      inp.className = cls;
      inp.placeholder = ph;
      inp.value = val || "";
      if (cls === ".p-template" || cls === ".p-host") {
        inp.classList.add("mono");
      }
      inp.addEventListener("input", serialize);
      return inp;
    };
    const template = mk(".p-template", "http://{user}-country-{country}:{pass}@{host}", data.template);
    const user = mk(".p-user", "user", data.user);
    const pass = mk(".p-pass", "pass", data.pass);
    const host = mk(".p-host", "gw.proveedor.com:7000", data.host);
    const remove = document.createElement("input");
    remove.type = "button";
    remove.className = "btn small ghost provider-remove";
    remove.value = "−";
    remove.addEventListener("click", () => { row.remove(); serialize(); });
    row.append(template, user, pass, host, remove);
    rows.appendChild(row);
  };

  // pinta los proveedores ya guardados (values via .value, sin innerHTML)
  let saved = [];
  try { saved = JSON.parse(hidden.value || "[]"); } catch (e) { saved = []; }
  if (Array.isArray(saved)) saved.forEach((p) => addRow(p));

  addBtn.addEventListener("click", () => addRow({}));
  document.querySelector("form.config")
    .addEventListener("submit", serialize);
}

// ---------------------------------------------------------------------
// job: polling incremental (con feeds: todos / vistas / pool checkers)
// ---------------------------------------------------------------------
function initJobPolling() {
  const box = document.getElementById("logbox");
  if (!box) return;
  const jobId = box.dataset.job;
  let cursor = 0;
  let running = true;
  let feed = "all";
  let lastViewsSig = null;  // firma del view_log: DOM intacto si no cambia

  const tabs = document.querySelectorAll("#feedTabs [data-feed]");
  tabs.forEach((btn) => {
    btn.addEventListener("click", () => {
      feed = btn.dataset.feed;
      tabs.forEach((b) => {
        b.className = "btn small " + (b === btn ? "primary" : "ghost");
      });
      box.innerHTML = "";   // feed nuevo: log desde cero
      cursor = 0;
      tick();               // refresco inmediato
    });
  });

  const line = (ev) => {
    const div = document.createElement("div");
    div.className = "logline " + ev.level + " " + ev.kind;
    const ts = (ev.ts || "").replace("T", " ").slice(0, 19);
    const ip = ev.ip ? "[" + ev.ip + "]" : "";
    div.innerHTML =
      "<span class='ts'>" + ts + "</span>" +
      "<span class='w'>" + (ev.worker || "·") + "</span>" +
      "<span class='k'>" + ev.kind + "</span>" +
      "<span class='ip'>" + ip + "</span>" +
      "<span class='m'>" + (ev.detail || "") +
      (ev.url ? " — " + ev.url : "") + "</span>";
    return div;
  };

  const atBottom = () =>
    box.scrollHeight - box.scrollTop - box.clientHeight < 40;

  const refreshViews = async () => {
    // X ultimas: configurable en el input (#viewsLimit), guardado en
    // localStorage — 10 filas al tick es liviano; 100 ahogaba el DOM
    const limitInput = document.getElementById("viewsLimit");
    let limit = 10;
    try {
      limit = parseInt(localStorage.getItem("antibrow_views_limit"), 10) || 10;
    } catch (e) { /* sin storage: default */ }
    limit = Math.max(1, Math.min(100, limit));
    if (limitInput) {
      limitInput.value = String(limit);
      if (!limitInput.dataset.bound) {
        limitInput.dataset.bound = "1";
        limitInput.addEventListener("change", () => {
          const v = Math.max(1, Math.min(100,
            parseInt(limitInput.value, 10) || 10));
          limitInput.value = String(v);
          lastViewsSig = null;  // cambio manual: forzar redibujo
          try { localStorage.setItem("antibrow_views_limit", String(v)); }
          catch (e) { /* sin storage: vive la sesion */ }
          refreshViews();
        });
      }
    }
    const res = await fetch("/api/job/" + jobId + "/views?limit=" + limit);
    const data = await res.json();
    // BUG medido en vivo: reconstruir cada tick cerraba SOLO cualquier
    // <details> de huella abierto (el usuario lo desplegaba y a los
    // 1.5s moria). Doble fix: (1) NO tocar el DOM si nada cambio —
    // el details abierto sobrevive; (2) si llegaron vistas nuevas,
    // recordar los abiertos (por key de fila) y re-abrirlos en el
    // render nuevo.
    const sig = (data.views || []).map(v => (v.created || "") + "|" + (v.ip || "")).join(";");
    if (sig === lastViewsSig) return;      // nada nuevo: DOM intacto
    const openKeys = new Set();
    const tbody = document.querySelector("#viewsTable tbody") ||
        document.getElementById("viewsTable");
    tbody.querySelectorAll("tr").forEach((tr) => {
      const d = tr.querySelector("details");
      if (d && d.open && tr.dataset.key) openKeys.add(tr.dataset.key);
    });
    lastViewsSig = sig;
    tbody.querySelectorAll("tr").forEach((r) => r.remove());
    (data.views || []).forEach((v) => {
      const tr = document.createElement("tr");
      const ts = (v.created || "").replace("T", " ").slice(0, 19);
      const fp = v.fingerprint || {};
      const hasFp = fp.model || fp.ua || fp.cores;
      const key = (v.created || "") + "|" + (v.ip || "");
      tr.dataset.key = key;
      let fpCell;
      if (!hasFp) {
        // vista registrada ANTES de v0.8: la huella no existia como
        // columna — decircelo claro en vez de una tabla de '?'
        fpCell =
          "<span class='muted' style='font-size:11.5px'>— registrada antes" +
          " de v0.8 (sin huella persistida)</span>";
      } else {
        const fpRows = [
          ["modelo", fp.model || fp.name || "?"],
          ["teléfono", (fp.brand || "") + " " + (fp.name || "")],
          ["android", fp.android || "?"],
          ["build", fp.build || "?"],
          ["pantalla", fp.screen ? fp.screen.join("×") + " @" + (fp.dpr || "?") : "?"],
          ["cores", fp.cores || "?"],
          ["RAM", fp.deviceMemory ? fp.deviceMemory + " GB" : "?"],
          ["SoC", fp.soc || "?"],
          ["GPU", fp.gpu || "?"],
          ["UA modo", fp.uaMode || "?"],
          ["entorno", fp.environment || "?"],
          ["UA", fp.ua || v.ua || "?"],
        ].map(([k, val]) =>
          "<tr><td class='muted' style='padding:2px 8px'>" + k +
          "</td><td style='padding:2px 8px'>" + val + "</td></tr>"
        ).join("");
        // restaurar el estado abierto tras el redibujo (openKeys)
        const openAttr = openKeys.has(key) ? " open" : "";
        fpCell =
          "<details" + openAttr + "><summary class='muted' style='cursor:pointer'>huella</summary>" +
          "<table style='min-width:260px; font-size:11.5px'>" + fpRows + "</table>" +
          "</details>";
      }
      tr.innerHTML =
        "<td class='mono muted'>" + ts + "</td>" +
        "<td class='mono'>" + v.ip + "</td>" +
        "<td class='mono'>" + v.country + "</td>" +
        "<td class='muted'>" + v.environment + "</td>" +
        "<td class='mono muted'>" + v.domain + "</td>" +
        "<td class='mono muted'>" + v.profile + "</td>" +
        "<td>" + fpCell + "</td>";
      tbody.appendChild(tr);
    });
  };

  const tick = async () => {
    try {
      const res = await fetch(
        "/api/job/" + jobId + "/events?after=" + cursor +
        "&feed=" + feed);
      const data = await res.json();
      const stick = atBottom();
      (data.events || []).forEach((ev) => {
        box.appendChild(line(ev));
        cursor = Math.max(cursor, ev.id);
      });
      if ((data.events || []).length && stick) box.scrollTop = box.scrollHeight;
      if (data.views != null)
        document.getElementById("stViews").textContent = data.views;
      if (data.skipped != null)
        document.getElementById("stSkipped").textContent = data.skipped;
      if (data.errors != null)
        document.getElementById("stErrors").textContent = data.errors;
      if (data.traffic_bytes != null) {
        const el = document.getElementById("stTraffic");
        if (el) el.textContent = (data.traffic_bytes / 1048576.0).toFixed(2) + " MB";
      }
      if (data.workers_alive != null)
        document.getElementById("stWorkers").textContent = data.workers_alive;
      const badge = document.getElementById("statusBadge");
      if (badge && data.status) {
        badge.textContent = data.status;
        badge.className = "badge " + data.status;
      }
      const rx = document.getElementById("rxState");
      if (rx) {
        rx.className = "rx" + (data.running ? "" : " off");
        rx.textContent = data.running ? "receiving" : "cerrado";
      }
      const rc = document.getElementById("rxCount");
      if (rc) rc.textContent = (data.views || 0) + " vistas";
      // la tabla de vistas respira EN VIVO: cada tick trae la ultima
      // hojita registrada (antes solo se refrescaba al TERMINAR el job
      // — la ultima vista quedaba invisible durante la corrida)
      refreshViews();
      if (data.running === false) {
        running = false;
      }
    } catch (err) { /* red teniendo un mal momento: reintenta igual */ }
    if (running) setTimeout(tick, 1500);
    else setTimeout(refreshViews, 800);
  };

  tick();
}

// ---------------------------------------------------------------------
// cola del pool: en vivo (readout + tablas FIFO + historial)
// ---------------------------------------------------------------------
function initPoolQueue(configId) {
  const stQueued = document.getElementById("stQueued");
  if (!stQueued) return;

  const row = (cells, klass) => {
    const tr = document.createElement("tr");
    tr.innerHTML = cells.map(
      (c) => "<td class='" + (klass || "mono") + "'>" + c + "</td>"
    ).join("");
    return tr;
  };

  const fillTable = (tableId, rows, renderer) => {
    const table = document.getElementById(tableId);
    if (!table) return;
    table.querySelectorAll("tbody tr").forEach((r) => r.remove());
    const tbody = table.querySelector("tbody") || table;
    rows.forEach((r, i) => tbody.appendChild(renderer(r, i + 1)));
  };

  const ts = (raw) => (raw || "").replace("T", " ").slice(0, 19);

  const tick = async () => {
    try {
      const res = await fetch("/api/config/" + configId + "/pool");
      const data = await res.json();
      stQueued.textContent = (data.by_status || {}).queued || 0;
      document.getElementById("stUsed").textContent =
        (data.by_status || {}).used || 0;
      document.getElementById("stExpired").textContent =
        (data.by_status || {}).expired || 0;
      fillTable("queuedTable", data.queued || [], (r, i) => row(
        [i, r.ip, r.score, r.country || "-", r.provider, ts(r.created),
         (r.sid || "").slice(0, 8) + "…"]));
      fillTable("recentTable", data.recent || [], (r) => row(
        [r.status, r.ip, r.score, r.country || "-", r.provider,
         ts(r.used_at || r.created)]));
    } catch (err) { /* reintenta */ }
    setTimeout(tick, 2000);
  };

  tick();
}

// ---------------------------------------------------------------------
// stats por config: numeros + pasteles (cache-bust del src del <img>)
// ---------------------------------------------------------------------
function initStatsPolling(configId) {
  const bust = (img, url) => {
    img.src = url + (url.includes("?") ? "&" : "?") + "t=" + Date.now();
    img.style.display = "";
  };
  const tick = async () => {
    try {
      const res = await fetch("/api/config/" + configId + "/stats");
      const data = await res.json();
      const totalViews = Object.values(data.countries || {})
        .reduce((a, b) => a + b, 0);
      const set = (id, val) => {
        const el = document.getElementById(id);
        if (el) el.textContent = val;
      };
      set("stTraffic", (data.traffic_total / 1048576.0).toFixed(2) + " MB");
      const perGb = document.getElementById("stPerGb");
      if (perGb) {
        perGb.textContent = data.views_per_gb
          ? "≈ " + Math.round(data.views_per_gb) + " vistas"
          : "—";
      }
      set("stVelNow", data.velocity.now_1m);
      set("stVelAvg", data.velocity.avg_min);
      set("stVelProj", data.velocity.proj_hour + "/h · " +
        data.velocity.proj_day + "/día");
      const pieCountry = document.getElementById("pieCountry");
      const pieTraffic = document.getElementById("pieTraffic");
      if (totalViews > 0 && pieCountry)
        bust(pieCountry, pieCountry.src.split(/[?&]t=/)[0]);
      if ((data.hosts || []).length > 0 && pieTraffic)
        bust(pieTraffic, pieTraffic.src.split(/[?&]t=/)[0]);
    } catch (err) { /* reintenta */ }
    setTimeout(tick, 3000);
  };
  tick();
}
