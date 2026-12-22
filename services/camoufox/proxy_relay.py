"""Local relays to an authenticated upstream proxy, one per credential.

Firefox talks to http://127.0.0.1:<port> without credentials; the relay adds
Proxy-Authorization and forwards the request (CONNECT or absolute-URI) to the
upstream proxy, then pipes bytes both ways. The target's TLS runs end to end
through the tunnel and is verified by the browser as usual.

Why a relay at all:
- Firefox caches proxy credentials per proxy HOST for the whole browser. Evomi
  encodes the exit country and the sticky session in the password, so two
  contexts on core-residential.evomi.com with different passwords both end up
  on whichever authenticated first (measured 2026-12-22: a `country: US`
  session exited in Italy). One relay per credential gives each context its
  own host:port, so its own exit.
- Firefox cannot use an authenticated proxy reached over TLS (NordVPN's port 89,
  nord_relay.py). The relay speaks TLS upstream for it.
"""
from __future__ import annotations

import logging
import socket
import threading
from typing import Callable

log = logging.getLogger("camoufox.relay")

Connect = Callable[[], socket.socket]

_lock = threading.Lock()
_relays: dict[str, tuple[int, socket.socket]] = {}


def with_auth(head: bytes, auth_b64: str) -> bytes:
    """The client's request head with our Proxy-Authorization (any of its own dropped)."""
    lines = head.split(b"\r\n")
    kept = [l for l in lines[1:] if l and not l.lower().startswith(b"proxy-authorization:")]
    return b"\r\n".join([lines[0], *kept, b"Proxy-Authorization: Basic " + auth_b64.encode(), b"", b""])


def pipe(a: socket.socket, b: socket.socket) -> None:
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


def serve(client: socket.socket, connect: Connect, auth_b64: str, label: str) -> None:
    """One browser connection: read its request head, forward it with our auth, pipe."""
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
        upstream = connect()
        upstream.sendall(with_auth(head + b"\r\n\r\n", auth_b64) + rest)
        client.settimeout(None)
        upstream.settimeout(None)
        t = threading.Thread(target=pipe, args=(upstream, client), daemon=True)
        t.start()
        pipe(client, upstream)
        t.join(timeout=5)
    except Exception as e:  # one connection; the relay keeps serving
        log.info("relay %s: %s", label, str(e)[:160])
    finally:
        for s in (client, upstream):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass


def start(key: str, connect: Connect, auth_b64: str, label: str = "") -> str:
    """http://127.0.0.1:<port> relaying to `connect()` with `auth_b64`; one per key."""
    with _lock:
        if key in _relays:
            return f"http://127.0.0.1:{_relays[key][0]}"
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(64)
        port = srv.getsockname()[1]

        def accept_loop() -> None:
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:  # stopped
                    return
                threading.Thread(target=serve, args=(c, connect, auth_b64, label or key), daemon=True).start()

        threading.Thread(target=accept_loop, name=f"relay-{label or key}", daemon=True).start()
        _relays[key] = (port, srv)
        log.info("relay %s on 127.0.0.1:%d", label or key, port)
        return f"http://127.0.0.1:{port}"


def stop(key: str) -> None:
    """Stop accepting on `key`'s relay (connections in flight finish on their own)."""
    with _lock:
        entry = _relays.pop(key, None)
    if entry:
        try:
            entry[1].close()
        except OSError:
            pass


def active() -> list[str]:
    with _lock:
        return list(_relays)
