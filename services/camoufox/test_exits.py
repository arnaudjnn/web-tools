"""exits.py: any proxy URL, named exits, countries, and what "unavailable" means."""
import socket
import threading

import pytest

import exits

STICKY = "http://u:pw_country-{country:IT}_session-{session}_lifetime-60@proxy.test:1000"


def test_a_plain_proxy_needs_no_provider_syntax():
    assert exits.proxy("http://proxy.test:3128") == {"server": "http://proxy.test:3128"}
    assert exits.proxy("socks5://proxy.test:1080/") == {"server": "socks5://proxy.test:1080"}
    assert exits.proxy("http://u:p%40ss@proxy.test:1") == {"server": "http://proxy.test:1", "username": "u", "password": "p@ss"}


def test_placeholders_are_filled_wherever_they_are():
    assert exits.proxy(STICKY, "abcdef1234")["password"] == "pw_country-IT_session-abcdef1234_lifetime-60"
    assert exits.proxy(STICKY, "abcdef1234", "us")["password"] == "pw_country-US_session-abcdef1234_lifetime-60"
    assert exits.proxy("http://u-{session}-cc-{country}:p@proxy.test:1", "abcdef1234", "GB")["username"] == "u-abcdef1234-cc-GB"
    fresh = {exits.proxy(STICKY)["password"] for _ in range(5)}
    assert len(fresh) == 5  # no token asked for: a new one each time


def test_what_is_not_a_proxy_url_is_none():
    for bad in ("", "proxy.test:1", "ftp://proxy.test:1", "http://"):
        assert exits.proxy(bad) is None


def test_exits_are_named_by_the_deployment(monkeypatch):
    monkeypatch.delenv("EXITS", raising=False)
    assert exits.names(STICKY) == {"default": [STICKY]} and exits.names("") == {}
    monkeypatch.setenv("EXITS", '{"flat": ["http://a:1", "http://b:1"], "main": "default"}')
    assert exits.names(STICKY) == {"default": [STICKY], "flat": ["http://a:1", "http://b:1"], "main": [STICKY]}


def test_a_malformed_exits_never_shows_its_credentials(monkeypatch):
    for bad in ('{"flat": "http://u:secret@a:1"', '["http://u:secret@a:1"]', '{"flat": []}', '{"flat": [1]}'):
        monkeypatch.setenv("EXITS", bad)
        with pytest.raises(ValueError) as e:
            exits.names(STICKY)
        assert "secret" not in str(e.value) and e.value.__suppress_context__


def _proxy_answering(raw: bytes):
    srv = socket.create_server(("127.0.0.1", 0))
    heads = []

    def one():
        c, _ = srv.accept()
        heads.append(c.recv(4096))
        c.sendall(raw)
        c.close()

    threading.Thread(target=one, daemon=True).start()
    return {"server": f"http://127.0.0.1:{srv.getsockname()[1]}", "username": "u", "password": "p"}, heads


def test_check_passes_a_proxy_that_works():
    p, heads = _proxy_answering(b"HTTP/1.1 200 OK\r\n\r\n")
    exits.check(p)
    assert heads[0].startswith(b"CONNECT example.com:443 HTTP/1.1\r\n") and b"Proxy-Authorization: Basic dTpw\r\n" in heads[0]
    exits.check(_proxy_answering(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")[0])  # about the target, not the proxy


def test_check_says_when_to_come_back():
    with pytest.raises(exits.Unavailable, match="503") as e:
        exits.check(_proxy_answering(b"HTTP/1.1 503 Paused\r\nRetry-After: 540\r\n\r\n")[0])
    assert e.value.retry_after_s == 540
    for status in (402, 407):
        with pytest.raises(exits.Unavailable, match=str(status)) as e:
            exits.check(_proxy_answering(b"HTTP/1.1 %d No\r\n\r\n" % status)[0])
        assert e.value.retry_after_s == exits.RETRY_AFTER_S


def test_check_on_a_proxy_that_is_down():
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    with pytest.raises(exits.Unavailable, match="did not answer"):
        exits.check({"server": f"http://127.0.0.1:{port}"})


def test_a_known_country_looks_local():
    o = exits.context_options("US")
    assert o["locale"] == "en-US" and o["timezone_id"] == "America/New_York"
    assert o["extra_http_headers"]["Accept-Language"].startswith("en-US")
    assert exits.context_options("BR") == {} and exits.context_options(None) == {}


def test_rejects_anything_but_iso2():
    for bad in ("USA", "u", "U1", "US_x"):
        with pytest.raises(ValueError):
            exits.normalize(bad)
