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

import random
import shutil
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import ipcheck, mapping, rotors, settings
from . import session_pool
from .db import db
from .stats import format_bytes, summarize_proxy_traffic

# cap de intentos totales del job: vistas validas * esto + colchon.
# Sin cap, un pool de proxies que devuelve siempre las mismas IPs
# generaria un loop infinito de skips.
ATTEMPTS_FACTOR = 3
ATTEMPTS_PAD = 20


def _checker_backoff(failures: int) -> float:
    """Backoff creciente tras caidas CONSECUTIVAS del checker.

    La leccion medida (job #5): con reintentos instantaneos, 10 caidas
    caben dentro de UNA ventana de cooldown de 60s -> el job se mata
    solo. Con este ritmo, superar las N vidas exige minutos de caida
    REAL sostenida: la ventana se atraviesa (el cooldown expira, el
    checker vuelve, el contador se resetea) y el fail-closed queda
    intacto — mientras espera, no se lanza nada.
    """
    return min(30.0, 5.0 * max(1, int(failures)))


FINGERPRINT_KEYS = (
    "model", "name", "brand", "soc", "gpu", "android", "build",
    "screen", "dpr", "deviceMemory", "cores", "ua", "uaMode",
    "environment",
)


def fingerprint_of(identity: Dict[str, Any]) -> Dict[str, Any]:
    """La huella COMPLETA de la simulacion (lo que el sitio vio).

    Del identity del handle tomamos solo lo fisico/dispositivo: modelo,
    marca, SoC/GPU, android+build, pantalla+dpr, cores, RAM, el UA con
    su modo y el entorno de llegada — todo lo que hace a esa vista
    irrepetible y auditable. Fuera: paths locales y warnings (ruido).
    """
    out: Dict[str, Any] = {}
    for key in FINGERPRINT_KEYS:
        value = identity.get(key)
        if value is not None:
            out[key] = value
    return out


def _sleep(seconds: float, stop: threading.Event, chunk: float = 0.5) -> None:
    """Sleep interrumpible: el stop se nota en <= chunk segundos."""
    deadline = time.monotonic() + max(0.0, seconds)
    while not stop.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        stop.wait(min(chunk, remaining))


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
        # banco: ventanas por proveedor (minutos), seteado en launch
        self.provider_ttls: Dict[str, int] = {}
        # banco: tamano objetivo (llenado adaptativo por deficit)
        self.pool_target: int = 30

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
                global_settings["checker_proxies"],
                rotate_after=int(global_settings.get("checker_rotate_after", 3)),
                on_rotation=lambda new_url, why: log_event(
                    # closure: job_id se setea tras el INSERT (deferido)
                    handle.job_id, level="warn", kind="checker_rotate",
                    detail="checker rotado tras {0} — nueva entrada:"
                           " {1}".format(why, new_url[:80])))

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

        # banco de sesiones: el pool de checkers llena en paralelo y
        # (opcional) los workers consumen FIFO. Requiere ip check (el
        # banco sin gate no tiene sentido) y proxy sticky (sin {session}
        # el probe no garantiza la IP del navegador).
        if params["pool_enabled"]:
            if not params["ip_check_enabled"]:
                raise RuntimeError(
                    "pool de checker activo pero ip check desactivado: el "
                    "banco es de sesiones PRE-APROBADAS — activa el ip check")
            sticky_any = any("{session}" in p["proxy"]
                             for p in params["providers"])
            if not sticky_any:
                raise RuntimeError(
                    "pool de checker activo pero ningun proveedor usa "
                    "{session}: sin sticky no hay pinneo que bancar")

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

        # pool de checkers: hilos que SOLO llenan el banco en paralelo
        # (llenado ADAPTATIVO por deficit: el pais hambriento primero,
        # el saturado descansa — contra el desbalance medido co:80/us:8)
        if params["pool_enabled"]:
            handle.provider_ttls = session_pool.provider_ttls_from_settings()
            handle.pool_target = int(global_settings.get("pool_target_size", 30))
            for i in range(max(1, params["pool_threads"])):
                t = threading.Thread(
                    target=self._pool_filler,
                    args=(handle, "p{0}".format(i + 1)),
                    daemon=True,
                    name="job{0}-p{1}".format(handle.job_id, i + 1))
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
            outcome = "ok"
            try:
                outcome = self._one_view(handle, worker, rng)
            except Exception as exc:  # noqa: BLE001 — un worker no muere por una vista
                count = handle.mark_error()
                log_event(handle.job_id, worker, level="error", kind="error",
                          detail="{0}: {1}".format(type(exc).__name__, exc))
                if count >= handle.max_errors:
                    handle.stop.set()
                    break
            # pausa anti-detect SOLO tras vistas completas: los skips
            # (riesgo, repetida, checker) reintentan INMEDIATO — pedido
            # explicito: minimizar el tiempo hasta la IP aceptada.
            # EXCEPCION: caidas del CHECKER (cooldown/timeout) merecen
            # paciencia — backoff creciente que atraviesa la ventana
            # sin quemar las N vidas consecutivas en 60s (leccion job #5)
            if outcome == "ok":
                _sleep(handle.behaviour["pause"] * (0.5 + rng.random()),
                       handle.stop)
            elif outcome == "skip_checker":
                _sleep(_checker_backoff(handle.checker_failures), handle.stop)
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

    # ------------------------------------------------------------------
    # pool de checkers: llenar el banco (sesiones pre-aprobadas)
    # ------------------------------------------------------------------
    def _pool_filler(self, handle: _JobHandle, name: str) -> None:
        """Hilo llenador: deficit -> probe -> gate -> banco.

        Backoff propio tras caidas del checker (la leccion del job #6:
        sin el, el llenador cicla en vano quemando probes del gateway
        del bot mientras el checker esta en su ventana de cooldown).
        'full' (banco cubierto): descanso LARGO — cero probes en vano.
        """
        rng = random.Random()
        fills = 0
        full_streak = 0
        checker_wait = 0.0
        while not handle.stop.is_set():
            try:
                outcome = self._fill_one(handle, name, rng)
                fills += 1
                if outcome == "unknown":
                    # el detalle del error ya lo logueo _fill_one
                    # (pool_unknown); aca solo el backoff creciente
                    checker_wait = min(30.0, (checker_wait or 5.0) + 5.0)
                    _sleep(checker_wait, handle.stop)
                    continue
                checker_wait = 0.0
                if outcome == "full":
                    # banco cubierto: descansar SIN quemar probes; log
                    # ocasional para que el feed sepa por que esta quieto
                    full_streak += 1
                    if full_streak % 20 == 1:
                        log_event(handle.job_id, name, kind="pool_full",
                                  detail="banco cubierto (objetivo {0})"
                                         " — descansando sin"
                                         " probes".format(handle.pool_target))
                    _sleep(10.0, handle.stop)
                    continue
                full_streak = 0
                if fills % 10 == 0:
                    # purga periodica: vencidas -> expired (nunca se
                    # borran — la sesion muere, el conocimiento queda)
                    expired = session_pool.purge_expired(handle.provider_ttls)
                    if expired:
                        log_event(handle.job_id, name, kind="pool_purge",
                                  detail="{0} sesiones vencidas (ventana del"
                                         " proveedor)".format(expired))
            except Exception as exc:  # noqa: BLE001
                log_event(handle.job_id, name, level="error",
                          kind="pool_error",
                          detail="{0}: {1}".format(type(exc).__name__, exc))
            # gap corto e interrumpible entre llenados (el probe ya da
            # ~2-8s de ritmo natural)
            _sleep(1.0, handle.stop)
        self._worker_exit(handle, name)

    def _fill_one(self, handle: _JobHandle, name: str,
                  rng: random.Random) -> str:
        """Un llenado ADAPTATIVO por déficit. Devuelve el resultado
        para el backoff del filler:

        'filled'  -> sesion encolada (o RENACIDA: update de fila vencida)
        'repeat'  -> ip repetida descartada (regla anti-repetida)
        'risk'    -> gate rechazo (conocimiento en ip_cache)
        'noprobe' -> probe caido (nada que hacer esta vuelta)
        'full'    -> deficit TOTAL en cero: el banco esta cubierto —
                     descansar SIN quemar probes del gateway
        'unknown' -> EL CHECKER fallo — LEY: nada se almacena
        """
        cfg = handle.behaviour
        provider = cfg["providers"][handle.provider_index]
        proxy_url = provider["proxy"]
        if "{session}" not in proxy_url:
            return "noprobe"
        # ventana del proveedor ACTIVO: gobierna el anti-repeat del
        # pool y el renacer de filas vencidas (diseno del usuario)
        ttl = session_pool._ttl_for(handle.provider_ttls, provider["label"])

        # ADAPTATIVO: sortear por DEFICIT contra el objetivo ponderado
        # por pais — el pais hambriento (us:8 contra ~6 esperadas) se
        # llena primero; el saturado (co:80) deja de acumular
        deficits = session_pool.deficit_by_country(
            provider["label"], cfg["countries"] or {},
            handle.pool_target, ttl, handle.config_id)
        positive = {c: d for c, d in deficits.items() if d > 0}
        if not positive:
            return "full"  # banco cubierto: cero probes en vano
        country = rotors.roll_weighted(positive, rng)

        sid = uuid.uuid4().hex[:12]
        probe_url = mapping.resolve_session_proxy(proxy_url, country, sid)
        ip = ipcheck.probe_exit_ip(probe_url, cfg["ip_endpoint"])
        if not ip:
            return "noprobe"  # proxy/probe caido: nada que llenar

        # anti-repetida al llenar: dos ventanas, dos sentidos (ver
        # ip_is_recent_anywhere) — una IP con fila vencida NO frena:
        # renace mas abajo sin duplicar espacio en la DB
        if session_pool.ip_is_recent_anywhere(ip, cfg["ip_reuse_days"], ttl):
            log_event(handle.job_id, name, level="skip", kind="pool_repeat",
                      ip=ip, country=country or "",
                      detail="ip repetida en {0} dias — sesion NO "
                             "almacenada".format(cfg["ip_reuse_days"]))
            return "repeat"

        result = ipcheck.evaluate(ip, cfg["ip_check_max_score"],
                                  handle.ip_lookup)
        if result["verdict"] == "risk":
            # visible en el feed del pool: el gate rechazo esta IP
            log_event(handle.job_id, name, level="skip", kind="pool_risk",
                      ip=ip, country=country or "",
                      detail="score {0} > umbral {1} — NO encolada"
                             " (guardada como riesgo en la base)".format(
                                 result["score"],
                                 cfg["ip_check_max_score"]))
            return "risk"  # conocimiento en ip_cache; al banco no entra
        if result["verdict"] == "unknown":
            # LEY: cheque fallado -> NADA se almacena (ni sesion ni
            # score basura): el banco dice solo la verdad. Antes este
            # retorno era SILENCIOSO — la leccion del job #6: las
            # ventanas de cooldown del checker quedaban invisibles.
            log_event(handle.job_id, name, level="warn",
                      kind="pool_unknown", ip=ip, country=country or "",
                      detail="checker fallo — sesion descartada, NADA "
                             "almacenado: {0}".format(result["error"]))
            return "unknown"
        # score ok -> sesion pre-aprobada a la cola (con renacer)
        outcome = session_pool.put_session(
            handle.config_id, provider["label"], country or "", sid, ip,
            result["score"], ttl_minutes=ttl)
        handle.checker_failures = 0
        log_event(handle.job_id, name, kind="pool_fill", ip=ip,
                  country=country or "",
                  detail="sesion {0} (score {1}, deficit {2})".format(
                      outcome, result["score"], deficits.get(country, 0)))
        return "filled"

    def _worker_exit(self, handle: _JobHandle, worker: str) -> None:
        """Salida unificada de worker O filler — el ULTIMO hilo vivo
        (de cualquier tipo) cierra el job. Bug medido en el job #6:
        los fillers no cerraban, y si morian ultimos el job quedaba
        'stopping' colgado eternamente."""
        is_filler = worker.startswith("p")
        kind = "pool_exit" if is_filler else "worker_exit"
        label = "llenador" if is_filler else "worker"
        with handle.lock:
            alive = sum(1 for t in handle.threads
                        if t.is_alive() and t is not threading.current_thread())
        log_event(handle.job_id, worker, kind=kind,
                  detail="{0} terminado ({1} vivos)".format(label, alive))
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
    # UNA vista: pre-check -> sesion -> verificacion -> flujo
    # ------------------------------------------------------------------
    def _gate_risk_skip(self, handle: _JobHandle, worker: str,
                        country: Optional[str], ip: str,
                        result: Dict[str, Any], threshold: float,
                        stage: str) -> None:
        """Gate rechazo la IP (score alto o cache de riesgo): skip."""
        handle.checker_failures = 0  # el checker respondio
        handle.mark_skip()
        log_event(
            handle.job_id, worker, level="skip",
            kind="ip_blacklisted" if result["cached"] else "ip_risk",
            ip=ip, country=country or "",
            detail=("{0} — base de riesgo (cache, score {1}), sin "
                     "consultar".format(stage, result["score"])
                     if result["cached"] else
                     "{0} — score {1} > umbral {2}, ip guardada como "
                     "riesgo".format(stage, result["score"], threshold)))

    def _gate_unknown_skip(self, handle: _JobHandle, worker: str,
                           country: Optional[str], ip: Optional[str],
                           result: Dict[str, Any], stage: str) -> None:
        """Checker cayo evaluando la IP (fail-closed): skip (+ kill)."""
        handle.mark_skip()
        if self._register_checker_failure(handle):
            log_event(
                handle.job_id, worker, level="error", kind="checker_dead",
                ip=ip or "", country=country or "",
                detail="CHECKER CAIDO ({0}): {1} caidas consecutivas — "
                       "FLUJO DETENIDO. Error: {2}".format(
                           stage, handle.checker_max_failures,
                           result["error"]))
        else:
            log_event(
                handle.job_id, worker, level="warn", kind="ip_check_fail",
                ip=ip or "", country=country or "",
                detail="{0} — checker fallo, VISTA BLOQUEADA (fail-closed):"
                       " {1}".format(stage, result["error"]))

    @staticmethod
    def _gate_score_ok(handle: _JobHandle, worker: str,
                       country: Optional[str], ip: str,
                       result: Dict[str, Any], threshold: float,
                       stage: str) -> None:
        handle.checker_failures = 0
        log_event(handle.job_id, worker, kind="ip_score", ip=ip,
                  country=country or "",
                  detail="{0}: score {1} <= {2} ({3}) — ok".format(
                      stage, result["score"], threshold,
                      result["level"] or "sin nivel"))

    def _one_view(self, handle: _JobHandle, worker: str,
                  rng: random.Random) -> str:
        """Una vista. Devuelve 'ok' (vista completa) o 'skip' — el
        worker reintenta INMEDIATO, sin pausa, en los skips (pedido:
        minimizar el tiempo hasta la IP aceptada).

        FASE 1 — pre-check por requests (SIN navegador): la IP la
        pinea el sid del proxy, no el kernel. Probe (~2s) -> gate de
        score (cache-first) -> anti-repeat gratis. Las IPs malas se
        descartan sin haber tocado el navegador (~8s vs ~30-50s del
        flujo anterior lanzando kernel para descubrir nada).

        FASE 1b — verificacion post-launch: goto in-browser -> IP
        real de la sesion. AMBOS proveedores reemplazan IPs caidas
        sin avisar (verificado en sus docs): si difiere de la
        pre-aprobada, la REAL se evalua IN-SITU. Nunca una vista navega
        con una IP de estado desconocido.

        Proxies sin {session} (rotacion por request): el pre-check no
        puede garantizar la IP del navegador -> gate post-launch como
        siempre (goto + evaluate).
        """
        cfg = handle.behaviour
        countries = cfg["countries"]
        country = rotors.roll_weighted(countries, rng) if countries else None
        provider = cfg["providers"][handle.provider_index]
        proxy_url = provider["proxy"]
        sticky = "{session}" in proxy_url
        sid = uuid.uuid4().hex[:12]  # mismo formato que el nucleo
        threshold = cfg["ip_check_max_score"]
        pre_ip: Optional[str] = None

        # ------- FASE 0: banco (sesion pre-aprobada, FIFO) -------
        # el gate ya paso al llenar; la verificacion 1b post-launch es
        # la garantia fina (ambos proveedores reemplazan IPs caidas)
        if cfg["pool_consume"] and sticky:
            ttl = handle.provider_ttls.get(provider["label"], 30)
            row = session_pool.take_session(
                handle.config_id, provider["label"], country or "", ttl)
            if row is not None:
                sid = row["sid"]
                pre_ip = row["ip"]
                log_event(handle.job_id, worker, kind="pool_take",
                          ip=pre_ip, country=country or "",
                          detail="sesion del banco (score {0}, FIFO — "
                                 "la mas vieja primero)".format(row["score"]))
            else:
                # RESCATE (diseno ratificado): el pais sorteado no tiene
                # stock -> la mas vieja de CUALQUIER pais antes de pagar
                # un pre-check de ~8s. El pais DE LA FILA manda: el sid
                # fue probeado con su propio pais (otro pais + ese sid
                # le daria otra IP al gateway).
                row = session_pool.take_any_session(
                    handle.config_id, provider["label"], ttl)
                if row is not None:
                    sid = row["sid"]
                    pre_ip = row["ip"]
                    country = row["country"] or country
                    log_event(handle.job_id, worker, kind="pool_rescue",
                              ip=pre_ip, country=country or "",
                              detail="pais sorteado sin stock — rescatada"
                                     " la mas vieja ({0})".format(country))
            if row is not None and not self._ip_is_fresh(
                    handle, pre_ip, cfg["domains"], cfg["ip_reuse_days"]):
                # al llenar se filtro, pero pudo usarse mientras
                # estuvo en cola: repetida -> rotacion + siguiente
                handle.mark_skip()
                self._register_provider_repeat(handle)
                log_event(handle.job_id, worker, level="skip",
                          kind="ip_skip", ip=pre_ip, country=country or "",
                          detail="ip del banco ya usada en {0} dias".format(
                              cfg["ip_reuse_days"]))
                return "skip"

        # ------- FASE 1: pre-check propio (solo si no vino del banco) -------
        if sticky and pre_ip is None:
            probe_url = mapping.resolve_session_proxy(proxy_url, country, sid)
            pre_ip = ipcheck.probe_exit_ip(probe_url, cfg["ip_endpoint"])
            if pre_ip:
                log_event(handle.job_id, worker, kind="ip_probe", ip=pre_ip,
                          country=country or "",
                          detail="probe por requests (sid {0}…, sin "
                                 "navegador)".format(sid[:6]))
                if cfg["ip_check_enabled"]:
                    result = ipcheck.evaluate(
                        pre_ip, threshold, handle.ip_lookup)
                    if result["verdict"] == "risk":
                        self._gate_risk_skip(
                            handle, worker, country, pre_ip, result,
                            threshold, "pre-check")
                        return "skip"
                    if result["verdict"] == "unknown":
                        self._gate_unknown_skip(
                            handle, worker, country, pre_ip,
                            result, "pre-check")
                        return "skip_checker"
                    self._gate_score_ok(
                        handle, worker, country, pre_ip,
                        result, threshold, "pre-check")
                # anti-repeat PRE: gratis, sin gastar el launch
                if not self._ip_is_fresh(handle, pre_ip, cfg["domains"],
                                         cfg["ip_reuse_days"]):
                    handle.mark_skip()
                    self._register_provider_repeat(handle)
                    log_event(handle.job_id, worker, level="skip",
                               kind="ip_skip", ip=pre_ip, country=country or "",
                               detail="ip ya usada en {0} dias — probe "
                                      "descartada sin launch".format(
                                          cfg["ip_reuse_days"]))
                    return "skip"
            elif cfg["ip_check_enabled"]:
                # fail-closed: sin IP probeada no hay gate que confiar
                handle.mark_skip()
                log_event(handle.job_id, worker, level="warn",
                          kind="probe_fail", country=country or "",
                          detail="probe de ip fallo — sin IP conocida, "
                                 "sesion ni se lanza (fail-closed)")
                return "skip"

        # ------- FASE 1b: launch + verificacion de la IP real -------
        browser = handle.mobile.new_session(
            country=country, session_id=sid if sticky else None)
        identity = browser.identity
        profile = identity["profile"]
        real_ip: Optional[str] = None
        try:
            log_event(handle.job_id, worker, kind="session_open",
                      detail="sesion abierta ({0})".format(country or "proxy fijo"),
                      profile=profile, model=identity.get("model") or "",
                      environment=identity.get("environment", ""),
                      ip=pre_ip or "")
            page = browser.new_page()

            try:
                response = page.goto(cfg["ip_endpoint"], timeout=30000)
                if response is not None:
                    real_ip = ipcheck.extract_ip(response.text())
            except Exception as exc:
                log_event(handle.job_id, worker, level="warn", kind="ip_check",
                          detail="verificacion goto fallo: {0}".format(exc))

            if real_ip is None and cfg["ip_check_enabled"]:
                # fail-closed: no se puede verificar la IP de esta sesion
                handle.mark_skip()
                log_event(handle.job_id, worker, level="warn",
                          kind="verify_fail", ip=pre_ip or "",
                          country=country or "",
                          detail="sin IP verificable en la sesion — "
                                 "descartada (fail-closed)")
                return "skip"

            if pre_ip and real_ip and real_ip != pre_ip:
                # la pre-aprobada murio: el gateway asigno otra — evaluar
                # la REAL in-situ (estado conocido SIEMPRE)
                log_event(handle.job_id, worker, level="warn",
                          kind="ip_mismatch", ip=real_ip,
                          country=country or "",
                          detail="ip cambio tras el pre-check "
                                 "({0} -> {1})".format(pre_ip, real_ip))
                # la pre-aprobada murio: el gateway asigno otra. Primero
                # el descarte GRATIS (medido en job #5: la misma IP
                # repetida evaluada dos veces pudiendo salir gratis),
                # recien despues el scrape del checker si hace falta.
                if not self._ip_is_fresh(handle, real_ip, cfg["domains"],
                                         cfg["ip_reuse_days"]):
                    handle.mark_skip()
                    self._register_provider_repeat(handle)
                    log_event(handle.job_id, worker, level="skip",
                              kind="ip_skip", ip=real_ip,
                              country=country or "",
                              detail="mismatch con ip YA USADA ({0} dias) —"
                                     " descartada gratis, sin gasto del"
                                     " checker".format(cfg["ip_reuse_days"]))
                    return "skip"
                if cfg["ip_check_enabled"]:
                    result = ipcheck.evaluate(
                        real_ip, threshold, handle.ip_lookup)
                    if result["verdict"] == "risk":
                        self._gate_risk_skip(
                            handle, worker, country, real_ip, result,
                            threshold, "mismatch in-situ")
                        return "skip"
                    if result["verdict"] == "unknown":
                        self._gate_unknown_skip(
                            handle, worker, country, real_ip,
                            result, "mismatch in-situ")
                        return "skip_checker"
                    self._gate_score_ok(
                        handle, worker, country, real_ip,
                        result, threshold, "mismatch reevaluada")
            elif pre_ip and real_ip == pre_ip:
                log_event(handle.job_id, worker, kind="ip_verified",
                          ip=real_ip, country=country or "",
                          detail="coincide con la pre-aprobada — "
                                 "confianza total")

            if not pre_ip and cfg["ip_check_enabled"] and real_ip:
                # proxy sin sticky: gate post-launch como siempre
                result = ipcheck.evaluate(
                    real_ip, threshold, handle.ip_lookup)
                if result["verdict"] == "risk":
                    self._gate_risk_skip(
                        handle, worker, country, real_ip, result,
                        threshold, "post-launch")
                    return "skip"
                if result["verdict"] == "unknown":
                    self._gate_unknown_skip(
                        handle, worker, country, real_ip,
                        result, "post-launch")
                    return "skip_checker"
                self._gate_score_ok(
                    handle, worker, country, real_ip,
                    result, threshold, "post-launch")

            # ------- anti-repeat FINAL contra la IP REAL de la sesion -------
            if real_ip and not self._ip_is_fresh(handle, real_ip,
                                                 cfg["domains"],
                                                 cfg["ip_reuse_days"]):
                handle.mark_skip()
                self._register_provider_repeat(handle)
                log_event(handle.job_id, worker, level="skip",
                          kind="ip_skip", ip=real_ip, country=country or "",
                          detail="ip ya usada en {0} dias — vista "
                                 "descartada".format(cfg["ip_reuse_days"]))
                return "skip"

            ip = real_ip or pre_ip  # fuente de verdad para el registro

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

            # 10. registrar la vista valida — con la huella COMPLETA de
            # la simulacion (modelo/cores/RAM/pantalla/ua: auditables)
            domain = (rotors.domains_of([url]) or [""])[0]
            import json as _json
            with db() as conn:
                conn.execute(
                    "INSERT INTO view_log (job_id, config_id, domain, ip,"
                    " country, ua, profile, environment, fingerprint)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (handle.job_id, handle.config_id, domain, ip or "?",
                     country or "?", identity.get("ua") or "",
                     profile, identity.get("environment", ""),
                     _json.dumps(fingerprint_of(identity))))
            handle.mark_valid()
            with handle.lock:
                handle.provider_repeats = 0  # vista valida: el pool da IPs frescas
            log_event(handle.job_id, worker, kind="view_ok", ip=ip or "",
                      country=country or "", url=url,
                      detail="vista {0}/{1} registrada".format(
                          handle.valid, handle.views_target))
            return "ok"
        finally:
            self._close_session(handle, worker, browser, profile,
                                real_ip or pre_ip)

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
        # cutoff en STRING UTC (moneda de CURRENT_TIMESTAMP): el
        # epoch INT comparaba contra texto con affinity ambigua — y
        # hora local desplazaba la ventana el offset de la zona
        cutoff = session_pool.utc_cutoff(days=days)
        with db() as conn:
            placeholders = ",".join("?" for _ in domains)
            row = conn.execute(
                "SELECT 1 FROM view_log WHERE ip = ? AND domain IN ({0})"
                " AND created > ? LIMIT 1".format(placeholders),
                [ip] + list(domains) + [cutoff]).fetchone()
        return row is None
