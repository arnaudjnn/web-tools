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

import proxy_relay

log = logging.getLogger("camoufox.nord")

NORD_PORT = 89
_HOSTS_URL = ("https://api.nordvpn.com/v1/servers/recommendations"
              "?filters[country_id]=106&filters[servers_technologies][identifier]=proxy_ssl&limit=10")
_HOSTS_TTL_S = 3600
PROBE_TIMEOUT_S = 5
REFUSED_TTL_S = 300

_hosts: tuple[float, list[str]] = (0.0, [])
_refused: dict[str, tuple[float, str]] = {}  # host → (when, its answer)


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


def _status(host: str) -> int:
    """What this host answers to one CONNECT with our credentials (0: no answer)."""
    try:
        with _connect_tls(host)() as s:
            s.settimeout(PROBE_TIMEOUT_S)
            s.sendall(with_auth(b"CONNECT api.nordvpn.com:443 HTTP/1.1\r\nHost: api.nordvpn.com:443\r\n\r\n", _auth()))
            return int(s.recv(1024).split(b" ", 2)[1])
    except (OSError, IndexError, ValueError):
        return 0


def pick_host(token: str) -> str:
    """The first host, from the one this exit token maps to, that takes our credentials.

    Many of the listed hosts answer 407 to a valid login, and which ones changes within
    minutes (2026-12-24: 7 of 8, the same pair accepted by the eighth). A session asks
    once, when it opens, and keeps that host.

    A refusal is remembered for REFUSED_TTL_S: at times every host refuses, and asking
    all ten again for each session cost 12 s and ten more logins on a refusing account.
    """
    hosts = italian_hosts()
    first = sum(token.encode()) % len(hosts)
    answers = []
    for host in hosts[first:] + hosts[:first]:
        at, answer = _refused.get(host, (0.0, ""))
        if not answer or time.monotonic() - at > REFUSED_TTL_S:
            status = _status(host)
            if status == 200:
                _refused.pop(host, None)
                return host
            answer = str(status or "no answer")
            _refused[host] = (time.monotonic(), answer)
        answers.append(f"{host.split('.')[0]}={answer}")
    raise RuntimeError(f"NordVPN: no Italian host took our credentials ({', '.join(answers)})")


# Shared with every relay (proxy_relay.py); kept under these names for callers and tests.
with_auth = proxy_relay.with_auth


def _connect_tls(host: str):
    def connect():
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # NordVPN's proxy certificate does not name its host
        raw = socket.create_connection((host, NORD_PORT), timeout=10)
        return ctx.wrap_socket(raw, server_hostname=host)
    return connect


def _auth() -> str:
    user, pw = os.environ.get("NORD_SOCKS_USER"), os.environ.get("NORD_SOCKS_PASS")
    if not (user and pw):
        raise RuntimeError("NORD_SOCKS_USER / NORD_SOCKS_PASS are not set on this service")
    return base64.b64encode(f"{user}:{pw}".encode()).decode()


def relay_url(host: str) -> str:
    """http://127.0.0.1:<port> forwarding to <host>:89, started once per host."""
    return proxy_relay.start(f"nord:{host}", _connect_tls(host), _auth(), label=f"nord {host}")
