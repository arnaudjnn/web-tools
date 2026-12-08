"""NordVPN's Italian HTTPS proxies, as a plain local HTTP proxy for Firefox.

Why: a session (session.py) normally exits through Evomi's residential pool.
When that account has no credit, Evomi answers every CONNECT with 402 and no
session can even launch. NordVPN (a normal subscription, no per-GB bill) has
HTTPS proxies in Italy on port 89. Measured 2026-12-08: bdp.giustizia.it served
its real page through it404/it421/it513 (AS207137, a datacenter range) to a
Chrome-like client, so for a target that keys on the user agent and the
country, not on residential reputation, it is a full substitute.

Firefox cannot use it directly: Playwright's Firefox speaks to HTTP and SOCKS
proxies, not to an authenticated proxy reached over TLS, and NordVPN's proxy
certificate does not even name its host. So each NordVPN host gets one relay
here: a listener on 127.0.0.1 that accepts the browser's plain HTTP proxy
request (CONNECT or absolute-URI), opens TLS to <host>:89 without checking
that certificate, adds Proxy-Authorization, and then pipes bytes both ways.
The target's own TLS runs end to end through the tunnel and is verified by the
browser as usual; only the hop to NordVPN skips the name check.

Credentials: NORD_SOCKS_USER / NORD_SOCKS_PASS — NordVPN SERVICE credentials
(dashboard → Services → NordVPN → manual setup), the same pair scartoffie uses.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import socket
import ssl
import threading
import time
import urllib.request

log = logging.getLogger("camoufox.nord")

NORD_PORT = 89
_HOSTS_URL = ("https://api.nordvpn.com/v1/servers/recommendations"
              "?filters[country_id]=106&filters[servers_technologies][identifier]=proxy_ssl&limit=10")
_HOSTS_TTL_S = 3600

_lock = threading.Lock()
_relays: dict[str, int] = {}
_hosts: tuple[float, list[str]] = (0.0, [])


def configured() -> bool:
    return bool(os.environ.get("NORD_SOCKS_USER") and os.environ.get("NORD_SOCKS_PASS"))


def italian_hosts() -> list[str]:
    """The least-loaded Italian proxy hosts NordVPN recommends (cached an hour)."""
    global _hosts
    at, hosts = _hosts
    if hosts and time.monotonic() - at < _HOSTS_TTL_S:
        return hosts
    with urllib.request.urlopen(_HOSTS_URL, timeout=20) as r:
        data = json.load(r)
    hosts = [s["hostname"] for s in data if s.get("hostname")]
    if not hosts:
        raise RuntimeError("NordVPN listed no Italian proxy_ssl servers")
    _hosts = (time.monotonic(), hosts)
    return hosts


def pick_host(token: str) -> str:
    """Sticky: the same exit token reaches the same NordVPN host (same IP)."""
    hosts = italian_hosts()
    return hosts[sum(token.encode()) % len(hosts)]


def with_auth(head: bytes, auth_b64: str) -> bytes:
    """The client's request head with our Proxy-Authorization (any of its own dropped)."""
    lines = head.split(b"\r\n")
    kept = [l for l in lines[1:] if l and not l.lower().startswith(b"proxy-authorization:")]
    return b"\r\n".join([lines[0], *kept, b"Proxy-Authorization: Basic " + auth_b64.encode(), b"", b""])


def _pipe(a: socket.socket, b: socket.socket) -> None:
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def _serve(client: socket.socket, host: str, auth_b64: str) -> None:
    upstream = None
    try:
        client.settimeout(30)
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = client.recv(8192)
            if not chunk:
                return
            head += chunk
            if len(head) > 65536:
                return
        head, rest = head.split(b"\r\n\r\n", 1)
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # NordVPN's proxy certificate does not name its host
        raw = socket.create_connection((host, NORD_PORT), timeout=30)
        upstream = ctx.wrap_socket(raw, server_hostname=host)
        upstream.sendall(with_auth(head + b"\r\n\r\n", auth_b64) + rest)
        client.settimeout(None)
        upstream.settimeout(None)
        t = threading.Thread(target=_pipe, args=(upstream, client), daemon=True)
        t.start()
        _pipe(client, upstream)
        t.join(timeout=5)
    except Exception as e:  # one connection; the relay keeps serving
        log.info("nord relay %s: %s", host, str(e)[:160])
    finally:
        for s in (client, upstream):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass


def relay_url(host: str) -> str:
    """http://127.0.0.1:<port> forwarding to <host>:89, started once per host."""
    with _lock:
        port = _relays.get(host)
        if port:
            return f"http://127.0.0.1:{port}"
        user, pw = os.environ.get("NORD_SOCKS_USER"), os.environ.get("NORD_SOCKS_PASS")
        if not (user and pw):
            raise RuntimeError("NORD_SOCKS_USER / NORD_SOCKS_PASS are not set on this service")
        auth_b64 = base64.b64encode(f"{user}:{pw}".encode()).decode()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(64)
        port = srv.getsockname()[1]

        def accept_loop() -> None:
            while True:
                c, _ = srv.accept()
                threading.Thread(target=_serve, args=(c, host, auth_b64), daemon=True).start()

        threading.Thread(target=accept_loop, name=f"nord-relay-{host}", daemon=True).start()
        _relays[host] = port
        log.info("nord relay for %s on 127.0.0.1:%d", host, port)
        return f"http://127.0.0.1:{port}"
