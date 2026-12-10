"""JobRunner: los workers, el ciclo por vista y el log append-only.

Diferencias contra el ejemplo (deliberadas, no capricho):

1. Los workers NO viven en globals sueltos del proceso Flask: viven en
   ``JobRunner`` con un handle por job (threads + stop_event + contadores
   bajo lock). La DB es la fuente persistente, la memoria la liveness.
2. El log es APPEND-ONLY: cada evento de cada vista es un INSERT en
   ``event`` — nada se pisa, el historial queda completo (el ejemplo
   hacia UPDATE de una fila unica por proceso).
3. El ciclo por vista delega en ``antibrow_mobile``: new_session(country=...)
   resuelve proxy/{country}/{session}, identidad, geoip y ruteo. Cero
   parches CDP: eso lo hace el kernel, no nosotros.
4. Stop limpio: ``threading.Event`` + sleeps interrumpibles por chunks —
   un "Detener" tarda como maximo medio segundo en notarse, no un
   PageTimer completo.
"""

from __future__ import annotations

import json
import random
import shutil
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import ipcheck, mapping, rotors, settings
from .db import db
from .stats import format_bytes, summarize_proxy_traffic

# cap de intentos totales del job: vistas validas * esto + colchon.
# Sin cap, un pool de proxies que devuelve siempre las mismas IPs
# generaria un loop infinito de skips.
ATTEMPTS_FACTOR = 3
ATTEMPTS_PAD = 20


def _sleep(seconds: float, stop: threading.Event, chunk: float = 0.5) -> None:
    """Sleep interrumpible: el stop se nota en <= chunk segundos."""
    deadline = time.monotonic() + max(0.0, seconds)
    while not stop.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        stop.wait(min(chunk, remaining))


def _extract_ip(payload: str) -> Optional[str]:
    """IP desde el body del ip_endpoint (ipify y derivados decodo)."""
    try:
        data = json.loads(payload)
    except (ValueError, TypeError):
        return None
    if isinstance(data, dict):
        if isinstance(data.get("ip"), str):
            return data["ip"]
        proxy = data.get("proxy")
        if isinstance(proxy, dict) and isinstance(proxy.get("ip"), str):
            return proxy["ip"]
    return None


class _JobHandle:
    """Estado en memoria de un job vivo (la DB guarda el resto)."""

    def __init__(self, job_id: int, config_id: int, views: int, max_errors: int = 50):
        self.job_id = job_id
        self.config_id = config_id
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.threads: List[threading.Thread] = []
        self.valid = 0          # vistas validas registradas
        self.skipped = 0        # IPs repetidas/riesgo/checker-fail descartadas
        self.errors = 0
        self.attempts = 0
        self.views_target = views
        self.max_errors = max_errors
        self.behaviour: Dict[str, Any] = {}
        self.mobile: Any = None
        self.picker: Optional[rotors.HumanUrlPicker] = None
        self.ip_lookup: Optional[Callable[[str], Dict[str, Any]]] = None
        # fail-closed del checker: caidas CONSECUTIVAS que paran TODO
        self.checker_failures = 0
        self.checker_max_failures = 5
        self.fatal: Optional[str] = None  # motivo del kill (job -> failed)
        # multi-proveedor: indice activo + repeats CONSECUTIVAS por IP
        self.provider_index = 0
        self.provider_repeats = 0
        self.base_kwargs: Dict[str, Any] = {}

    def ticket(self) -> bool:
        """True si este worker puede intentar una vista mas."""
        max_attempts = self.views_target * ATTEMPTS_FACTOR + ATTEMPTS_PAD
        with self.lock:
            if (self.valid >= self.views_target
                    or self.attempts >= max_attempts
                    or self.errors >= self.max_errors):
                return False
            self.attempts += 1
            return True

    def mark_valid(self) -> None:
        with self.lock:
            self.valid += 1

    def mark_skip(self) -> None:
        with self.lock:
            self.skipped += 1

    def mark_error(self) -> int:
        with self.lock:
            self.errors += 1
            return self.errors


def log_event(job_id: int, worker: str = "", level: str = "info",
              kind: str = "log", detail: str = "", **fields: Any) -> None:
    """Un evento = un INSERT. Columnas extra como kwargs (ip, url, ...)."""
    cols = ["job_id", "worker", "level", "kind", "detail"]
    vals: List[Any] = [job_id, worker, level, kind, detail]
    for key in ("url", "ip", "country", "profile", "environment", "model"):
        if key in fields:
            cols.append(key)
            vals.append(str(fields[key]))
    with db() as conn:
        conn.execute(
            "INSERT INTO event ({0}) VALUES ({1})".format(
                ", ".join(cols), ", ".join("?" for _ in cols)),
            vals)


class JobRunner:
    """Singleton por app: lanca/para/consulta jobs y dispara programas."""

    def __init__(self) -> None:
        self._jobs: Dict[int, _JobHandle] = {}
        self._lock = threading.Lock()
        self._scheduler = threading.Thread(
            target=self._schedule_loop, daemon=True, name="scheduler")
        self._scheduler.start()

    # ------------------------------------------------------------------
    # programador (one-shot por config: fecha+hora local ISO)
    # ------------------------------------------------------------------
    def _schedule_loop(self) -> None:
        """Cada 30s busca configs cuya hora llego y las dispara."""
        while True:
            time.sleep(30)
            try:
                self._run_due_schedules()
            except Exception as exc:  # el scheduler nunca muere
                try:
                    settings.set_many({
                        "scheduler_last_error":
                            "{0}: {1}".format(type(exc).__name__, exc)})
                except Exception:
                    pass

    def _run_due_schedules(self) -> None:
        now_iso = time.strftime("%Y-%m-%dT%H:%M")
        with db() as conn:
            due = conn.execute(
                "SELECT * FROM config WHERE scheduled_at != ''"
                " AND scheduled_at <= ? ORDER BY scheduled_at",
                (now_iso,)).fetchall()
        for row in due:
            # one-shot: se limpia SIEMPRE (lanze o falle) para no
            # reintentar en cada vuelta del loop
            with db() as conn:
                conn.execute(
                    "UPDATE config SET scheduled_at = '' WHERE id = ?",
                    (row["id"],))
            if self.live_job(row["id"]) is not None:
                continue  # ya esta corriendo (se lanzo a mano antes)
            try:
                self.launch(row)
            except Exception as exc:
                settings.set_many({
                    "scheduler_last_error":
                        "perfil '{0}': {1}: {2}".format(
                            row["name"], type(exc).__name__, exc)})

    # ------------------------------------------------------------------
    # consultas (para la UI)
    # ------------------------------------------------------------------
    def live_job(self, config_id: int) -> Optional[int]:
        """job_id del job VIVO de esa config (None si no hay)."""
        for job_id, handle in list(self._jobs.items()):
            if handle.config_id == config_id and any(
                    t.is_alive() for t in handle.threads):
                return job_id
        return None

    def handle(self, job_id: int) -> Optional[_JobHandle]:
        return self._jobs.get(job_id)

    def job_stats(self, job_id: int) -> Dict[str, Any]:
        handle = self._jobs.get(job_id)
        alive = 0
        if handle:
            with handle.lock:
                alive = sum(1 for t in handle.threads if t.is_alive())
        with db() as conn:
            row = conn.execute(
                "SELECT status, started, ended FROM job WHERE id = ?",
                (job_id,)).fetchone()
            done = conn.execute(
                "SELECT COUNT(*) c FROM view_log WHERE job_id = ?",
                (job_id,)).fetchone()["c"]
            skipped = conn.execute(
                "SELECT COUNT(*) c FROM event WHERE job_id = ? AND kind IN"
                " ('ip_skip', 'ip_risk', 'ip_blacklisted')",
                (job_id,)).fetchone()["c"]
            errors = conn.execute(
                "SELECT COUNT(*) c FROM event WHERE job_id = ? AND level = 'error'",
                (job_id,)).fetchone()["c"]
            traffic = conn.execute(
                "SELECT COALESCE(SUM(bytes), 0) b FROM traffic_log"
                " WHERE job_id = ?", (job_id,)).fetchone()["b"]
        return {
            "status": row["status"] if row else "unknown",
            "started": row["started"] if row else None,
            "ended": row["ended"] if row else None,
            "views": done,
            "skipped": skipped,
            "errors": errors,
            "traffic_bytes": traffic,
            "workers_alive": alive,
            "running": bool(row and row["status"] in ("running", "stopping")),
        }

    # ------------------------------------------------------------------
    # control
    # ------------------------------------------------------------------
    def launch(self, config_row: Any) -> int:
        """Crea el job y larga los workers. Devuelve el job_id.

        Orden deliberado: TODO lo que puede fallar (params, nucleo,
        checker) se construye ANTES del INSERT del job — un launch
        fallido no deja jobs huerfanos en la DB.
        """
        from antibrow_mobile import MobileAntiBrow  # lazy: la UI anda sin nucleo

        config_id = config_row["id"]
        if self.live_job(config_id) is not None:
            raise RuntimeError("ya hay un job activo para esta config")

        global_settings = settings.get_all()
        params = mapping.behaviour(config_row)  # valida URLs
        kwargs = mapping.core_kwargs(config_row)

        # multi-proveedor: cada uno debe validar por si solo (proxy no
        # vacio; {country} exige paises) — el brinco en caliente no
        # puede descubrir un proveedor roto en medio del job
        for provider in params["providers"]:
            if not provider["proxy"]:
                raise RuntimeError(
                    "proveedor '{0}' sin proxy: completá su plantilla".format(
                        provider["label"]))
            if "{country}" in provider["proxy"] and not params["countries"]:
                raise RuntimeError(
                    "proveedor '{0}' usa {country} pero la config no tiene "
                    "paises con pesos — agregalos en la seccion Proxy".format(
                        provider["label"]))
        proxy = params["providers"][0]["proxy"]
        kwargs["proxy"] = proxy
        if not proxy:
            raise RuntimeError("config sin proxy: define la plantilla")

        threads_n = max(1, int(config_row["threads"]))
        threads_n = min(threads_n, int(global_settings["max_threads"]))

        handle = _JobHandle(
            job_id=0, config_id=config_id,
            views=max(1, int(config_row["views"])))
        handle.mobile = MobileAntiBrow(**kwargs)
        handle.behaviour = params
        handle.picker = rotors.HumanUrlPicker(params["urls"])
        handle.checker_max_failures = max(
            1, int(global_settings["checker_max_failures"]))
        handle.base_kwargs = dict(kwargs)

        # ip check por job: un checker reutiliza la rotacion de proxys.
        # FAIL-CLOSED: con el check activo la vista OBLIGATORIAMENTE
        # pasa el score — sin score no hay vista.
        if params["ip_check_enabled"]:
            handle.ip_lookup = ipcheck.make_lookup(
                global_settings["checker_proxies"])

        # solo first-party: guard del nucleo (ver mapping.make_solo_first_party).
        # Parties = hosts de las URLs del perfil (first-party por
        # definicion) + los extra configurados + el host del check de IP
        # (si no, el guard abortaria el paso 1 del ciclo de cada vista).
        if params["sfp_enabled"]:
            parties = set(params["domains"]) | set(params["sfp_domains"])
            ip_host = urllib.parse.urlsplit(params["ip_endpoint"]).hostname
            if ip_host:
                parties.add(ip_host)
            kwargs["on_request"] = mapping.make_solo_first_party(
                sorted(parties))

        with db() as conn:
            cursor = conn.execute(
                "INSERT INTO job (config_id, author_id) VALUES (?, ?)",
                (config_row["id"], config_row["author_id"]))
            handle.job_id = int(cursor.lastrowid)

        if handle.ip_lookup is not None and not global_settings["checker_proxies"]:
            log_event(handle.job_id, level="warn", kind="ip_check",
                      detail="checker sin proxies globales: consultas "
                              "directas a ipscore.me (solo pruebas) — "
                              "configuralas en Ajustes")

        log_event(handle.job_id, kind="job_start", level="info",
                  detail="job lanzado: {0} vistas objetivo, {1} workers".format(
                      handle.views_target, threads_n))

        for i in range(threads_n):
            t = threading.Thread(
                target=self._worker, args=(handle, "w{0}".format(i + 1)),
                daemon=True, name="job{0}-w{1}".format(handle.job_id, i + 1))
            handle.threads.append(t)
            t.start()

        with self._lock:
            self._jobs[handle.job_id] = handle
        return handle.job_id

    def stop(self, job_id: int) -> None:
        handle = self._jobs.get(job_id)
        if handle is None or handle.stop.is_set():
            return
        handle.stop.set()
        with db() as conn:
            conn.execute(
                "UPDATE job SET status = 'stopping' WHERE id = ? AND "
                "status = 'running'", (job_id,))
        log_event(job_id, level="warn", kind="stop", detail="detencion solicitada")

    def cleanup_interrupted(self) -> None:
        """Startup: los 'running' de corridas anteriores mueren aqui."""
        with db() as conn:
            conn.execute(
                "UPDATE job SET status = 'failed', ended = CURRENT_TIMESTAMP "
                "WHERE status IN ('running', 'stopping')")

    # ------------------------------------------------------------------
    # el worker
    # ------------------------------------------------------------------
    def _worker(self, handle: _JobHandle, worker: str) -> None:
        rng = random.Random()
        while handle.ticket():
            if handle.stop.is_set():
                break
            try:
                self._one_view(handle, worker, rng)
            except Exception as exc:  # noqa: BLE001 — un worker no muere por una vista
                count = handle.mark_error()
                log_event(handle.job_id, worker, level="error", kind="error",
                          detail="{0}: {1}".format(type(exc).__name__, exc))
                if count >= handle.max_errors:
                    handle.stop.set()
                    break
            # pausa anti-detect entre vistas, interrumpible
            _sleep(handle.behaviour["pause"] * (0.5 + rng.random()),
                   handle.stop)
        self._worker_exit(handle, worker)

    def _register_checker_failure(self, handle: _JobHandle) -> bool:
        """Caida consecutiva del checker. True = ya mato el job entero.

        Un check exitoso (score ok o risk) resetea el contador en el
        gate. Llegar al limite setea stop + fatal: el job cierra como
        ``failed`` con registro del error en el log.
        """
        with handle.lock:
            handle.checker_failures += 1
            if handle.fatal is not None:
                return True  # ya lo matamos antes
            if handle.checker_failures < handle.checker_max_failures:
                return False
            handle.fatal = "checker: {0} caidas consecutivas".format(
                handle.checker_failures)
        handle.stop.set()
        with db() as conn:
            conn.execute(
                "UPDATE job SET status = 'failed' WHERE id = ? AND "
                "status IN ('running', 'stopping')", (handle.job_id,))
        return True

    def _register_provider_repeat(self, handle: _JobHandle) -> bool:
        """Una IP repetida mas del proveedor ACTIVO. True = hubo switch.

        Consecutivas: una vista valida resetea (ver mark_valid en
        _one_view). Llegar al umbral brinca al siguiente proveedor
        (round-robin) y reconstruye la instancia del nucleo con SU
        proxy — el pool actual esta reciclando IPs de la ventana.
        """
        switch_after = int(handle.behaviour.get("provider_switch_after") or 0)
        providers = handle.behaviour.get("providers") or []
        if switch_after <= 0 or len(providers) < 2:
            return False  # failover desactivado (o un solo proveedor)
        with handle.lock:
            handle.provider_repeats += 1
            if handle.provider_repeats < switch_after:
                return False
            handle.provider_repeats = 0
            handle.provider_index = (handle.provider_index + 1) % len(providers)
            index = handle.provider_index
        provider = providers[index]
        from antibrow_mobile import MobileAntiBrow  # mismo lazy import
        kwargs = dict(handle.base_kwargs)
        kwargs["proxy"] = provider["proxy"]
        handle.mobile = MobileAntiBrow(**kwargs)
        log_event(
            handle.job_id, level="warn", kind="provider_switch",
            detail="proveedor brincado tras {0} IPs repetidas: ahora {1}"
                   " (proveedor {2}/{3})".format(
                       switch_after, provider["label"], index + 1,
                       len(providers)))
        return True

    def _worker_exit(self, handle: _JobHandle, worker: str) -> None:
        with handle.lock:
            alive = sum(1 for t in handle.threads if t.is_alive() and t is not threading.current_thread())
        log_event(handle.job_id, worker, kind="worker_exit",
                  detail="worker terminado ({0} vivos)".format(alive))
        if alive > 0:
            return
        # el ultimo que apaga la luz cierra el job
        if handle.fatal is not None:
            status = "failed"  # kill por checker muerto (fail-closed)
        elif handle.valid >= handle.views_target:
            status = "done"
        elif handle.stop.is_set():
            status = "stopped"
        else:
            status = "failed"
        detail = ("job {0}: {1} vistas validas, {2} skips, {3} errores "
                  "de {4} intentos".format(status, handle.valid, handle.skipped,
                                            handle.errors, handle.attempts))
        with db() as conn:
            conn.execute(
                "UPDATE job SET status = ?, ended = CURRENT_TIMESTAMP "
                "WHERE id = ?", (status, handle.job_id))
        log_event(handle.job_id, kind="job_end", level="info", detail=detail)
        with self._lock:
            self._jobs.pop(handle.job_id, None)

    # ------------------------------------------------------------------
    # UNA vista: sesion nueva -> IP -> pagina -> comportamiento -> cierre
    # ------------------------------------------------------------------
    def _one_view(self, handle: _JobHandle, worker: str,
                  rng: random.Random) -> None:
        cfg = handle.behaviour
        countries = cfg["countries"]
        country = rotors.roll_weighted(countries, rng) if countries else None

        browser = handle.mobile.new_session(country=country)
        identity = browser.identity
        profile = identity["profile"]
        try:
            log_event(handle.job_id, worker, kind="session_open",
                      detail="sesion abierta ({0})".format(country or "proxy fijo"),
                      profile=profile, model=identity.get("model") or "",
                      environment=identity.get("environment", ""))

            page = browser.new_page()

            # 1. IP de salida por el proxy (mismo patron del ejemplo, sin
            #    selenium-wire: el dominio entro a allow_domains en mapping)
            ip = None
            try:
                response = page.goto(cfg["ip_endpoint"], timeout=30000)
                if response is not None:
                    ip = _extract_ip(response.text())
            except Exception as exc:  # sin IP conocida seguimos igual
                log_event(handle.job_id, worker, level="warn", kind="ip_check",
                          detail="ip check fallo: {0}".format(exc))
            if ip:
                log_event(handle.job_id, worker, kind="ip_ready", ip=ip,
                          country=country or "",
                          detail="ip de salida lista")

            # 2. ventana anti-IP-repetida (puerto de IsValidView)
            if ip and not self._ip_is_fresh(handle, ip, cfg["domains"],
                                            cfg["ip_reuse_days"]):
                handle.mark_skip()
                self._register_provider_repeat(handle)
                log_event(handle.job_id, worker, level="skip", kind="ip_skip",
                          ip=ip, country=country or "",
                          detail="ip ya usada en {0} dias — vista descartada".format(
                              cfg["ip_reuse_days"]))
                return  # no cuenta como vista ni como error

            # 2b. ip check FAIL-CLOSED: con el check activo, la vista
            # OBLIGATORIAMENTE pasa el score. Sin score no hay vista.
            if cfg["ip_check_enabled"] and ip:
                result = ipcheck.evaluate(
                    ip, cfg["ip_check_max_score"], handle.ip_lookup)
                if result["verdict"] == "risk":
                    handle.checker_failures = 0  # el checker respondio
                    handle.mark_skip()
                    log_event(
                        handle.job_id, worker, level="skip",
                        kind="ip_blacklisted" if result["cached"] else "ip_risk",
                        ip=ip, country=country or "",
                        detail=("ip en base de riesgo (cache, score {0}) — sin "
                                "consultar, sesion cerrada".format(result["score"])
                                if result["cached"] else
                                "score {0} > umbral {1} — ip guardada como "
                                "riesgo, sesion cerrada".format(
                                    result["score"], cfg["ip_check_max_score"])))
                    return  # cerrada en el finally; proxima iteracion
                if result["verdict"] == "unknown":
                    # FAIL-CLOSED: la vista se bloquea completa. Y si el
                    # checker cae MUY seguido, TODO el flujo se detiene.
                    handle.mark_skip()
                    if self._register_checker_failure(handle):
                        log_event(
                            handle.job_id, worker, level="error",
                            kind="checker_dead",
                            ip=ip, country=country or "",
                            detail="CHECKER CAIDO: {0} caidas consecutivas "
                                   "({1}) — FLUJO DETENIDO. Registro del "
                                   "error: {2}".format(
                                       handle.checker_max_failures,
                                       "checker_max_failures en Ajustes",
                                       result["error"]))
                    else:
                        log_event(
                            handle.job_id, worker, level="warn",
                            kind="ip_check_fail",
                            ip=ip, country=country or "",
                            detail="checker fallo — VISTA BLOQUEADA (fail-"
                                   "closed): {0}".format(result["error"]))
                    return  # bloqueada; proxima iteracion
                # score ok
                handle.checker_failures = 0
                log_event(handle.job_id, worker, kind="ip_score", ip=ip,
                          country=country or "",
                          detail="score {0} <= {1} ({2}) — ok".format(
                              result["score"], cfg["ip_check_max_score"],
                              result["level"] or "sin nivel"))

            # 3. URL destino + fbclid
            url = handle.picker.choose()
            if cfg["inject_fbclid"]:
                url = rotors.inject_fbclid(url, rng)

            # 4. llegada con referer coherente al entorno sorteado
            referer = rotors.referer_for(
                identity.get("environment", ""), cfg["referer_mode"],
                cfg["custom_referer"])
            page.goto(url, timeout=60000, referer=referer)
            log_event(handle.job_id, worker, kind="page_loaded", ip=ip or "",
                      country=country or "", url=url,
                      detail="cargada desde {0}".format(referer or "directo"))

            # 5. scroll al target (smooth, como el ejemplo)
            if cfg["scroll_target"]:
                try:
                    page.evaluate(
                        "sel => {{ const el = document.querySelector(sel);"
                        " if (el) el.scrollIntoView({{behavior:'smooth',"
                        " block:'center'}}); }}", cfg["scroll_target"])
                except Exception as exc:
                    log_event(handle.job_id, worker, level="warn",
                              kind="scroll", detail="scroll fallo: {0}".format(exc))

            # 6. scripts pre (tras la carga, igual que el ejemplo)
            for name in cfg["scripts_pre"]:
                try:
                    page.evaluate(mapping.read_script(name))
                    log_event(handle.job_id, worker, kind="script_pre",
                              detail=name)
                except Exception as exc:
                    log_event(handle.job_id, worker, level="warn",
                              kind="script_pre",
                              detail="{0} fallo: {1}".format(name, exc))

            # 7. permanencia en la pagina
            _sleep(cfg["time_sleep"] + rng.random() * cfg["time_jitter"],
                   handle.stop)

            # 8. scripts post
            for name in cfg["scripts_post"]:
                try:
                    page.evaluate(mapping.read_script(name))
                    log_event(handle.job_id, worker, kind="script_post",
                              detail=name)
                except Exception as exc:
                    log_event(handle.job_id, worker, level="warn",
                              kind="script_post",
                              detail="{0} fallo: {1}".format(name, exc))

            # 9. clicks (targets + ads en shadow root)
            self._clicks(handle, worker, page, cfg, rng)

            # 10. registrar la vista valida
            domain = (rotors.domains_of([url]) or [""])[0]
            with db() as conn:
                conn.execute(
                    "INSERT INTO view_log (job_id, config_id, domain, ip,"
                    " country, ua, profile, environment)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (handle.job_id, handle.config_id, domain, ip or "?",
                     country or "?", identity.get("ua") or "",
                     profile, identity.get("environment", "")))
            handle.mark_valid()
            with handle.lock:
                handle.provider_repeats = 0  # vista valida: el pool da IPs frescas
            log_event(handle.job_id, worker, kind="view_ok", ip=ip or "",
                      country=country or "", url=url,
                      detail="vista {0}/{1} registrada".format(
                          handle.valid, handle.views_target))
        finally:
            self._close_session(handle, worker, browser, profile, ip)

    def _close_session(self, handle: _JobHandle, worker: str,
                        browser: Any, profile: str,
                        ip: Optional[str] = None) -> None:
        try:
            browser.close()
        except Exception:
            pass
        self._log_proxy_traffic(handle, worker, browser, ip)
        if not handle.behaviour["keep_profiles"]:
            directory = Path(browser.identity.get("profile_dir") or "")
            if directory and directory.is_dir():
                shutil.rmtree(directory, ignore_errors=True)

    def _log_proxy_traffic(self, handle: _JobHandle, worker: str,
                           browser: Any, ip: Optional[str]) -> None:
        """Trafico bajo proxy de ESTA vista, desde el routing_log.

        El forwarder del nucleo deja {host, decision, bytes_up,
        bytes_down} por conexion — solo decision "proxy" cuenta: lo
        directo jamas toco el upstream. Los bytes finales se asignan
        cuando mueren las conexiones: breve espera post-close y
        snapshot. Sin allow_domains no hay forwarder -> sin medicion
        (el navegador uso el proxy nativo del kernel, invisible aca).
        """
        routing_log = getattr(browser, "routing_log", None)
        if not routing_log:
            return
        time.sleep(0.35)  # drenar los handlers del forwarder
        hosts = summarize_proxy_traffic(routing_log)
        if not hosts:
            return
        total = sum(hosts.values())
        with db() as conn:
            for host, byte_count in hosts.items():
                conn.execute(
                    "INSERT INTO traffic_log (job_id, config_id, ip, host,"
                    " bytes) VALUES (?, ?, ?, ?, ?)",
                    (handle.job_id, handle.config_id, ip or "", host,
                     byte_count))
        top = max(hosts.items(), key=lambda kv: kv[1])[0]
        log_event(handle.job_id, worker, kind="traffic", ip=ip or "",
                  detail="{0} bajo proxy en {1} hosts — top: {2}".format(
                      format_bytes(total), len(hosts), top))

    def _clicks(self, handle: _JobHandle, worker: str, page: Any,
                cfg: Dict[str, Any], rng: random.Random) -> None:
        # targets fijos: un click por selector
        for selector in cfg["click_targets"]:
            try:
                page.locator(selector).first.click(timeout=5000)
                _sleep(1.0 + rng.random() * 2.0, handle.stop)
                log_event(handle.job_id, worker, kind="click",
                          detail="target: {0}".format(selector))
            except Exception as exc:
                log_event(handle.job_id, worker, level="warn", kind="click",
                          detail="target {0} fallo: {1}".format(selector, exc))

        # ads en shadow root: probabilidad + selector piercing
        if not (cfg["ads_click"] and cfg["ads_host_attr"] and cfg["ads_selector"]):
            return
        if rng.random() * 100 >= cfg["click_prob"]:
            return  # esta vista no clica — asi era el ClickProb del ejemplo
        try:
            host = page.locator(
                '[data-type="{0}"]'.format(cfg["ads_host_attr"])).first
            ads = page.locator('{0} >>> {1}'.format(
                '[data-type="{0}"]'.format(cfg["ads_host_attr"]),
                cfg["ads_selector"]))
            total = ads.count()
            if total <= 0 or host.count() <= 0:
                log_event(handle.job_id, worker, level="warn", kind="ads",
                          detail="sin ads visibles (shadow root vacio?)")
                return
            target = ads.nth(rng.randrange(total))
            target.click(timeout=5000)
            log_event(handle.job_id, worker, kind="ads_click",
                      detail="ad clickeado de {0} disponibles".format(total))
        except Exception as exc:
            log_event(handle.job_id, worker, level="warn", kind="ads",
                      detail="ads click fallo: {0}".format(exc))

    def _ip_is_fresh(self, handle: _JobHandle, ip: str,
                     domains: List[str], days: int) -> bool:
        if not domains or days <= 0:
            return True
        cutoff = int(time.time()) - days * 86400
        with db() as conn:
            placeholders = ",".join("?" for _ in domains)
            row = conn.execute(
                "SELECT 1 FROM view_log WHERE ip = ? AND domain IN ({0})"
                " AND created > ? LIMIT 1".format(placeholders),
                [ip] + list(domains) + [cutoff]).fetchone()
        return row is None
