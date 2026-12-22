"""proxy_relay: each relay adds its own credentials, so two sessions keep two exits."""
import base64
import socket
import threading

import exits
import proxy_relay


def _fake_upstream():
    """A proxy that answers each request with the Proxy-Authorization it received."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)

    def loop():
        while True:
            c, _ = srv.accept()
            head = b""
            while b"\r\n\r\n" not in head:
                head += c.recv(4096)
            auth = [l for l in head.split(b"\r\n") if l.lower().startswith(b"proxy-authorization:")]
            body = auth[0].split(b" ", 2)[2] if auth else b"none"
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
            c.close()

    threading.Thread(target=loop, daemon=True).start()
    return srv.getsockname()[1]


def _ask(relay_url: str) -> str:
    host, port = relay_url.rsplit("//", 1)[1].split(":")
    s = socket.create_connection((host, int(port)), timeout=5)
    s.sendall(b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\nProxy-Authorization: Basic leak\r\n\r\n")
    out = b""
    while True:
        chunk = s.recv(4096)
        if not chunk:
            break
        out += chunk
    s.close()
    return base64.b64decode(out.split(b"\r\n\r\n", 1)[1]).decode()


def test_each_relay_sends_its_own_credentials():
    port = _fake_upstream()
    base = {"server": f"http://127.0.0.1:{port}", "username": "user", "password": "pw_country-IT"}
    us = exits.relayed(exits.with_country(base, "US"), "session:a")
    gb = exits.relayed(exits.with_country(base, "GB"), "session:b")
    assert us["server"] != gb["server"]
    assert _ask(us["server"]) == "user:pw_country-US"
    assert _ask(gb["server"]) == "user:pw_country-GB"  # and never the client's own header
    proxy_relay.stop("session:a")
    proxy_relay.stop("session:b")
    assert "session:a" not in proxy_relay.active()


def test_same_key_reuses_the_relay():
    port = _fake_upstream()
    base = {"server": f"http://127.0.0.1:{port}", "username": "u", "password": "p"}
    one = exits.relayed(base, "session:same")
    two = exits.relayed(base, "session:same")
    assert one == two
    proxy_relay.stop("session:same")
