"""antibrow_mobile.forwarder — split-forwarder local (solo stdlib).

El kernel apunta SIEMPRE a este forwarder (127.0.0.1, puerto efimero).
Por cada conexion decide:

    host en allow_hosts  ->  tunel al upstream (http: CONNECT con
                             credenciales; socks5: RFC 1928/1929)
    resto                ->  socket directo al destino

El upstream NO se abre nunca fuera de la allowlist — esa es la garantia
de cero bytes de proxy para lo directo. Cada decision queda en
``routing_log`` (host, decision, bytes): la verdad de red, auditable.

Maneja ambos dialectos del cliente-kernel: ``CONNECT host:port``
(HTTPS/WS) y GET absolute-form (``GET http://host/path`` — HTTP plano y
el probe de geoip del SDK, que habla por sockets crudos).

Upstreams soportados: ``http://`` y ``socks5://``. Las credenciales
viven SOLO aqui — el cmdline del kernel lleva ``127.0.0.1`` (opsec).

Reaper de tuneles atascados: Chromium permite 6 conexiones por host y
un tunel que subio bytes y NUNCA recibio respuesta ocupa ese slot para
siempre (medido en vivo: script de challenge-platform y favicon con
~2.2KB arriba y 0 abajo, colgados hasta el cierre de sesion) — seis de
esos en un host y toda request nueva a ese host, INCLUIDA una recarga
del documento, queda en cola eterna dentro del navegador.
``stall_timeout`` (default 90s) cierra ese tunel: el navegador ve un
close limpio, la request falla en vez de colgar y el slot se libera —
la cola del grupo se drena sola y la pagina se auto-recupera. Stalls a
mitad de respuesta NO se tocan (matar respuestas lentas legítimas es
peor que el stall); ``stall_timeout=0`` apaga el reaper.
"""

from __future__ import annotations

import base64
import socket
import socketserver
import struct
import threading
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Set

from .firewall import match_domain

_HEADER_LIMIT = 8192
_PUMP_CHUNK = 65536
_CONNECT_TIMEOUT = 10.0


class UpstreamError(Exception):
    """El upstream rechazo o no respondio la tunelizacion."""


# ----------------------------------------------------------------------
# upstreams
# ----------------------------------------------------------------------
def _recv_until_headers(sock: socket.socket) -> bytes:
    """Lee el bloque inicial del cliente (hasta \\r\\n\\r\\n)."""
    buf = b""
    while b"\r\n\r\n" not in buf:
        if len(buf) > _HEADER_LIMIT:
            raise ValueError("cabeceras del cliente demasiado largas")
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    return buf


def _basic_auth_header(username: str, password: Optional[str]) -> str:
    raw = "{0}:{1}".format(username, password or "").encode("utf-8")
    return "Basic {0}".format(base64.b64encode(raw).decode("ascii"))


def _http_connect_upstream(spec, host: str, port: int, timeout: float) -> socket.socket:
    """CONNECT al upstream http — el 407 se responde aca, no en el kernel."""
    sock = socket.create_connection((spec.host, spec.port or 80), timeout=timeout)
    try:
        req = ["CONNECT {0}:{1} HTTP/1.1".format(host, port),
               "Host: {0}:{1}".format(host, port)]
        if spec.username:
            req.append("Proxy-Authorization: " + _basic_auth_header(
                spec.username, spec.password))
        req.append("")
        sock.sendall("\r\n".join(req).encode("ascii") + b"\r\n")
        reply = _recv_until_headers(sock)
        status = reply.split(b"\r\n", 1)[0]
        if b" 200 " not in status:
            raise UpstreamError("upstream rechazo CONNECT: {0!r}".format(status[:80]))
        return sock
    except Exception:
        sock.close()
        raise


def _socks5_connect_upstream(spec, host: str, port: int, timeout: float) -> socket.socket:
    """RFC 1928 + RFC 1929: greeting, auth si el server exige, CONNECT."""
    sock = socket.create_connection((spec.host, spec.port or 1080), timeout=timeout)
    try:
        sock.sendall(b"\x05\x02\x00\x02")  # ofrecemos: sin auth y user/pass
        resp = sock.recv(2)
        if len(resp) != 2 or resp[0] != 0x05:
            raise UpstreamError("greeting socks5 invalido: {0!r}".format(resp))
        if resp[1] == 0x02:
            user = (spec.username or "").encode("utf-8")
            pwd = (spec.password or "").encode("utf-8")
            sock.sendall(bytes([0x01, len(user)]) + user + bytes([len(pwd)]) + pwd)
            auth = sock.recv(2)
            if len(auth) != 2 or auth[1] != 0x00:
                raise UpstreamError("auth socks5 rechazada (RFC 1929)")
        elif resp[1] != 0x00:
            raise UpstreamError("metodo socks5 no negociado: {0!r}".format(resp))
        host_b = host.encode("idna")
        sock.sendall(b"\x05\x01\x00\x03" + bytes([len(host_b)]) + host_b +
                     struct.pack(">H", port))
        head = b""
        while len(head) < 4:
            chunk = sock.recv(4 - len(head))
            if not chunk:
                raise UpstreamError("respuesta socks5 vacia")
            head += chunk
        if head[1] != 0x00:
            raise UpstreamError("CONNECT socks5 rechazado: rep={0}".format(head[1]))
        atyp = head[3]
        rest = {0x01: 4 + 2, 0x04: 16 + 2}.get(atyp, 2)
        if atyp == 0x03:
            ln = sock.recv(1)
            rest = (ln[0] if ln else 0) + 2
        got = max(0, len(head) - 4)
        while got < rest:
            chunk = sock.recv(rest - got)
            if not chunk:
                break
            got += len(chunk)
        return sock
    except Exception:
        sock.close()
        raise


def _pump(src: socket.socket, dst: socket.socket, counter: Dict[str, Any]) -> None:
    try:
        while True:
            data = src.recv(_PUMP_CHUNK)
            if not data:
                break
            counter["bytes"] += len(data)
            counter["last"] = time.monotonic()
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


# ----------------------------------------------------------------------
# servidor
# ----------------------------------------------------------------------
class _ClientHandler(socketserver.BaseRequestHandler):

    def handle(self) -> None:
        try:
            head = _recv_until_headers(self.request)
        except (OSError, ValueError):
            return
        line, _, rest = head.partition(b"\r\n")
        parts = line.split()
        if len(parts) < 2:
            return
        method = parts[0].decode("latin-1", "replace").upper()
        if method == "CONNECT":
            try:
                host, port_s = parts[1].decode("latin-1").rsplit(":", 1)
                port = int(port_s)
            except ValueError:
                return
            if host.startswith("[") and host.endswith("]"):
                host = host[1:-1]
            self._tunnel(host, port, connect_ok=b"HTTP/1.1 200 Connection established\r\n\r\n",
                         first_bytes=None)
            return
        if method in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
            url = parts[1].decode("latin-1", "replace")
            if not url.startswith(("http://", "https://")):
                return
            parsed = urllib.parse.urlsplit(url)
            host = parsed.hostname or ""
            if host.startswith("[") and host.endswith("]"):
                host = host[1:-1]
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            target = (parsed.path or "/") + (("?" + parsed.query) if parsed.query else "")
            version = parts[2].decode("latin-1", "replace") if len(parts) > 2 else "HTTP/1.1"
            rewritten = "{0} {1} {2}".format(method, target, version).encode("latin-1")
            self._tunnel(host, port, connect_ok=None,
                         first_bytes=rewritten + b"\r\n" + rest)
            return
        try:
            self.request.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
        except OSError:
            pass

    def _tunnel(self, host: str, port: int, connect_ok, first_bytes) -> None:
        fwd = self.server.forwarder
        decision = "proxy" if match_domain(host, fwd.allow_hosts) else "direct"
        entry: Dict[str, Any] = {
            "ts": time.time(), "host": host, "port": port,
            "decision": decision, "bytes_up": 0, "bytes_down": 0, "error": None,
        }
        # visible desde que NACE la conexion: los campos (bytes/error) se
        # actualizan in place al morir. Antes el entry aparecia solo al
        # CERRAR, y un reader con conexiones vivas veia un hueco — hosts
        # conectados sin entrada, que el chequeo empirico leyo como
        # falso bypass UDP (medido en el run de DataImpulse).
        fwd._log(entry)
        fwd._track(self.request)
        target: Optional[socket.socket] = None
        try:
            if decision == "proxy":
                if fwd.upstream.scheme in ("socks5", "socks"):
                    target = _socks5_connect_upstream(
                        fwd.upstream, host, port, fwd.connect_timeout)
                else:
                    target = _http_connect_upstream(
                        fwd.upstream, host, port, fwd.connect_timeout)
            else:
                target = socket.create_connection((host, port), timeout=fwd.connect_timeout)
        except Exception as exc:
            entry["error"] = "{0}: {1}".format(type(exc).__name__, exc)
            try:
                self.request.sendall(
                    b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            return
        try:
            if connect_ok is not None:
                self.request.sendall(connect_ok)
            else:
                target.sendall(first_bytes)
        except OSError:
            try:
                target.close()
            except OSError:
                pass
            return
        up = {"bytes": len(first_bytes) if first_bytes else 0,
              "last": time.monotonic() if first_bytes else None}
        down = {"bytes": 0, "last": None}
        tunnel = {
            "client": self.request, "target": target,
            "entry": entry, "up": up, "down": down,
            "birth": time.monotonic(), "reaped": None,
        }
        fwd._tunnel_track(tunnel)
        t1 = threading.Thread(target=_pump, args=(self.request, target, up), daemon=True)
        t2 = threading.Thread(target=_pump, args=(target, self.request, down), daemon=True)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        fwd._tunnel_untrack(tunnel)
        entry["bytes_up"] = up["bytes"]
        entry["bytes_down"] = down["bytes"]
        if tunnel["reaped"]:
            entry["reaped"] = tunnel["reaped"]
        try:
            target.close()
        except OSError:
            pass


class _ForwarderServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr, forwarder: "SplitForwarder") -> None:
        self.forwarder = forwarder
        super().__init__(addr, _ClientHandler)


class SplitForwarder:
    """El unico punto de ruteo de una sesion — muere con ella."""

    def __init__(self, upstream, allow_hosts,
                 connect_timeout: float = _CONNECT_TIMEOUT,
                 stall_timeout: float = 90.0) -> None:
        if upstream.scheme not in ("http", "socks5", "socks"):
            raise ValueError(
                "upstream {0!r} no soportado por el forwarder — usar http:// o socks5://".format(
                    upstream.scheme))
        if not upstream.host:
            raise ValueError("upstream sin host")
        self.upstream = upstream
        self.allow_hosts: Set[str] = set(allow_hosts)
        self.connect_timeout = connect_timeout
        # 0 = reaper apagado (tuneles atascados viven para siempre)
        self.stall_timeout = max(0.0, float(stall_timeout or 0.0))
        self.reaped = 0
        self.routing_log: List[Dict[str, Any]] = []
        self._lock = threading.Lock()
        self._server: Optional[_ForwarderServer] = None
        self._clients: Set[socket.socket] = set()
        self._tunnels: List[Dict[str, Any]] = []
        self._reaper_stop = threading.Event()
        self._reaper: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._server is not None:
            return
        self._server = _ForwarderServer(("127.0.0.1", 0), self)
        threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.1},
            daemon=True).start()
        if self.stall_timeout > 0:
            self._reaper = threading.Thread(
                target=self._reap_loop, daemon=True)
            self._reaper.start()

    @property
    def port(self) -> Optional[int]:
        if self._server is None:
            return None
        return int(self._server.socket.getsockname()[1])

    @property
    def url(self) -> str:
        return "http://127.0.0.1:{0}".format(self.port)

    def stop(self) -> None:
        self._reaper_stop.set()
        srv, self._server = self._server, None
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        with self._lock:
            clients = list(self._clients)
            self._clients.clear()
            self._tunnels.clear()
        for client in clients:
            try:
                client.close()
            except OSError:
                pass

    # interno
    def _track(self, client: socket.socket) -> None:
        with self._lock:
            self._clients.add(client)

    def _log(self, entry: Dict[str, Any]) -> None:
        with self._lock:
            self.routing_log.append(entry)

    def _tunnel_track(self, tunnel: Dict[str, Any]) -> None:
        with self._lock:
            self._tunnels.append(tunnel)

    def _tunnel_untrack(self, tunnel: Dict[str, Any]) -> None:
        with self._lock:
            try:
                self._tunnels.remove(tunnel)
            except ValueError:
                pass  # stop() ya vacio la lista

    def _reap_loop(self) -> None:
        """Cosecha first-byte stalls: subio, jamas respondio, timeout.

        Cierra AMBOS sockets: las pumps ven EOF, la request del
        navegador falla con un close limpio y el slot del grupo-6 de
        Chromium se libera — la cola se drena sola y la pagina se
        auto-recupera. Preconnects (0 bytes arriba) no se tocan:
        Chromium los reapa el mismo a los 60s. Stalls a mitad de
        respuesta tampoco: matar una respuesta lenta legitima seria
        peor que el stall que se quiere curar.
        """
        scan = max(0.5, self.stall_timeout / 6.0)
        while not self._reaper_stop.wait(scan):
            now = time.monotonic()
            with self._lock:
                live = list(self._tunnels)
            for tun in live:
                up, down = tun["up"], tun["down"]
                if up["bytes"] <= 0 or down["bytes"] > 0:
                    continue
                ref = up.get("last") or tun["birth"]
                idle = now - ref
                if idle < self.stall_timeout:
                    continue
                tun["reaped"] = (
                    "stall: {0:.0f}s sin primera respuesta".format(idle))
                with self._lock:
                    self.reaped += 1
                for sock in (tun["client"], tun["target"]):
                    try:
                        sock.close()
                    except OSError:
                        pass


__all__ = ["SplitForwarder", "UpstreamError"]
