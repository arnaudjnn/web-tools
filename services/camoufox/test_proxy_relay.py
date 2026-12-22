"""proxy_relay: each relay adds its own credentials (the NordVPN relay is built on it)."""
import base64
import socket
import threading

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
    up = lambda: socket.create_connection(("127.0.0.1", port))
    us = proxy_relay.start("session:a", up, base64.b64encode(b"user:pw_country-US").decode())
    gb = proxy_relay.start("session:b", up, base64.b64encode(b"user:pw_country-GB").decode())
    assert us != gb
    assert _ask(us) == "user:pw_country-US"
    assert _ask(gb) == "user:pw_country-GB"  # and never the client's own header
    proxy_relay.stop("session:a")
    proxy_relay.stop("session:b")
    assert "session:a" not in proxy_relay.active()


def test_same_key_reuses_the_relay():
    port = _fake_upstream()
    up = lambda: socket.create_connection(("127.0.0.1", port))
    one = proxy_relay.start("session:same", up, "dTpw")
    two = proxy_relay.start("session:same", up, "dTpw")
    assert one == two
    proxy_relay.stop("session:same")


def test_one_browser_per_exit_country():
    import session

    launched = []

    class FakeCamoufox:
        def __init__(self, **kw):
            self.kw = kw

        def __enter__(self):
            launched.append(self.kw["proxy"]["password"])
            return object()

        def __exit__(self, *a):
            launched.append("closed")

    session._browsers.clear()
    session._sessions.clear()
    us = session._ensure_browser(FakeCamoufox, {"password": "p_country-US"}, "US")
    assert session._ensure_browser(FakeCamoufox, {"password": "other"}, "US") is us
    session._sessions["s"] = {"country": "US"}
    default = session._ensure_browser(FakeCamoufox, {"password": "p_country-IT"}, None)
    assert default is not us and "US" in session._browsers  # still in use: kept
    session._sessions.clear()
    session._ensure_browser(FakeCamoufox, {"password": "p_country-IT"}, None)
    assert "US" not in session._browsers and launched[-1] == "closed"  # idle country browser closed
    assert launched[:2] == ["p_country-US", "p_country-IT"]
    session._browsers.clear()
