"""/session wiring without a browser: the models resolve as a JSON body (they
once sat inside register() under `from __future__ import annotations` and
FastAPI read the request as a query param: 422 on every call)."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

import session


def _client():
    app = FastAPI()
    session.register(app, camoufox_cls=None, parse_proxy=None, proxy_url="",
                     new_token=lambda: "tok123", session_id=lambda t: t)
    return TestClient(app)


def test_close_and_missing_session_answer_as_data():
    c = _client()
    assert c.post("/session", json={"session": "a", "close": True}).json()["closed"] is True
    r = c.post("/session", json={"session": "b", "create": False, "steps": [{"action": "url"}]}).json()
    assert r["error"] == "no_session" and r["results"] == []
    assert c.get("/sessions").json()["sessions"] == []


def test_unknown_action_is_a_validation_error():
    assert _client().post("/session", json={"session": "a", "steps": [{"action": "rm"}]}).status_code == 422


def test_proxy_choice_is_validated_and_listed():
    c = _client()
    assert c.post("/session", json={"session": "a", "proxy": "tor"}).status_code == 422
    assert "nordvpn" in c.get("/sessions").json()


def test_nord_relay_adds_its_own_auth_and_drops_the_clients():
    import nord_relay
    head = b"CONNECT bdp.giustizia.it:443 HTTP/1.1\r\nHost: bdp.giustizia.it:443\r\nProxy-Authorization: Basic eA==\r\n\r\n"
    out = nord_relay.with_auth(head, "dTpw")
    assert out.startswith(b"CONNECT bdp.giustizia.it:443 HTTP/1.1\r\nHost: bdp.giustizia.it:443\r\n")
    assert out.count(b"Proxy-Authorization") == 1 and out.endswith(b"Proxy-Authorization: Basic dTpw\r\n\r\n")


def test_nord_host_is_sticky_per_exit_token():
    import nord_relay
    nord_relay._hosts = (__import__("time").monotonic(), ["it1.nordvpn.com", "it2.nordvpn.com", "it3.nordvpn.com"])
    assert nord_relay.pick_host("abc") == nord_relay.pick_host("abc")
