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
// job: polling incremental
// ---------------------------------------------------------------------
function initJobPolling() {
  const box = document.getElementById("logbox");
  if (!box) return;
  const jobId = box.dataset.job;
  let cursor = 0;
  let running = true;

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
    const res = await fetch("/api/job/" + jobId + "/views");
    const data = await res.json();
    const table = document.getElementById("viewsTable");
    table.querySelectorAll("tr:not(:first-child)").forEach((r) => r.remove());
    (data.views || []).forEach((v) => {
      const tr = document.createElement("tr");
      const ts = (v.created || "").replace("T", " ").slice(0, 19);
      tr.innerHTML =
        "<td class='mono muted'>" + ts + "</td>" +
        "<td class='mono'>" + v.ip + "</td>" +
        "<td class='mono'>" + v.country + "</td>" +
        "<td class='muted'>" + v.environment + "</td>" +
        "<td class='mono muted'>" + v.domain + "</td>" +
        "<td class='mono muted'>" + v.profile + "</td>";
      table.appendChild(tr);
    });
  };

  const tick = async () => {
    try {
      const res = await fetch(
        "/api/job/" + jobId + "/events?after=" + cursor);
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
      if (data.running === false) {
        running = false;
        refreshViews();
      }
    } catch (err) { /* red teniendo un mal momento: reintenta igual */ }
    if (running) setTimeout(tick, 1500);
    else setTimeout(refreshViews, 800);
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
