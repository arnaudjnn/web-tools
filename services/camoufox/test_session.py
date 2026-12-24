"""/session wiring without a browser: the models resolve as a JSON body (they
once sat inside register() under `from __future__ import annotations` and
FastAPI read the request as a query param: 422 on every call)."""
import socket

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import session


def _client():
    app = FastAPI()
    session.register(app, parse_proxy=None, proxy_url="",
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


def _nord_hosts(monkeypatch, statuses):
    import time
    import nord_relay
    monkeypatch.setattr(nord_relay, "_hosts", (time.monotonic(), list(statuses)))
    monkeypatch.setattr(nord_relay, "_refused", {})
    monkeypatch.setattr(nord_relay, "_current", None)
    monkeypatch.setattr(nord_relay, "_status", statuses.get)
    return nord_relay


def test_nord_sessions_share_the_host_that_accepts(monkeypatch):
    statuses = {"it1.nordvpn.com": 407, "it2.nordvpn.com": 200, "it3.nordvpn.com": 200}
    nord, asked = _nord_hosts(monkeypatch, statuses), []
    monkeypatch.setattr(nord, "_status", lambda h: asked.append(h) or statuses[h])
    assert [nord.pick_host() for _ in range(3)] == ["it2.nordvpn.com"] * 3
    assert "it3.nordvpn.com" not in asked
    # kept when NordVPN stops listing it, left when it refuses
    monkeypatch.setattr(nord, "italian_hosts", lambda: ["it3.nordvpn.com"])
    assert nord.pick_host() == "it2.nordvpn.com"
    statuses["it2.nordvpn.com"] = 407
    assert nord.pick_host() == "it3.nordvpn.com"


def test_nord_error_names_every_refusal(monkeypatch):
    nord = _nord_hosts(monkeypatch, {"it1.nordvpn.com": 407, "it2.nordvpn.com": 0})
    with pytest.raises(RuntimeError, match="it1=407.*it2=no answer|it2=no answer.*it1=407"):
        nord.pick_host()


def test_nord_refusals_are_not_asked_again_until_they_expire(monkeypatch):
    statuses = {"it1.nordvpn.com": 407, "it2.nordvpn.com": 407}
    nord, asked = _nord_hosts(monkeypatch, statuses), []
    monkeypatch.setattr(nord, "_status", lambda h: asked.append(h) or statuses[h])
    for _ in range(3):
        with pytest.raises(RuntimeError):
            nord.pick_host()
    assert len(asked) == 2
    statuses["it2.nordvpn.com"] = 200
    monkeypatch.setattr(nord, "REFUSED_TTL_S", -1)
    assert nord.pick_host() == "it2.nordvpn.com"


def test_nord_status_reads_the_proxys_answer(monkeypatch):
    import nord_relay
    from test_proxy_relay import _fake_upstream
    monkeypatch.setenv("NORD_SOCKS_USER", "u")
    monkeypatch.setenv("NORD_SOCKS_PASS", "p")
    port = _fake_upstream()
    monkeypatch.setattr(nord_relay, "_connect_tls", lambda h: lambda: socket.create_connection(("127.0.0.1", port), timeout=5))
    assert nord_relay._status("it1.nordvpn.com") == 200

    def refused():
        raise ConnectionRefusedError
    monkeypatch.setattr(nord_relay, "_connect_tls", lambda h: refused)
    assert nord_relay._status("it1.nordvpn.com") == 0


class _Frame:
    def __init__(self, url, name=""):
        self.url, self.name = url, name


class _Page:
    def __init__(self, frames):
        self.main_frame = _Frame("https://shop.test/")
        self.frames = [self.main_frame, *frames]
        self.waited = 0

    def wait_for_timeout(self, ms):
        self.waited += ms


def test_frame_regex_finds_a_cross_origin_frame_by_url_or_name():
    chat = _Frame("https://config.gorgias.chat/widget", "")
    named = _Frame("about:blank", "intercom-messenger-frame")
    page = _Page([chat, named])
    assert session._target(page, {"action": "text", "frame": r"gorgias\.chat"}, 1000) is chat
    assert session._target(page, {"action": "text", "frame": "^intercom-messenger"}, 1000) is named
    assert session._target(page, {"action": "text"}, 1000) is page


def test_frame_regex_never_matches_the_main_frame_and_times_out():
    page = _Page([])
    try:
        session._target(page, {"action": "text", "frame": "shop"}, 600)
        raise AssertionError("expected LookupError")
    except LookupError as e:
        assert "no frame matching" in str(e)
    assert page.waited >= 500


def test_page_only_actions_refuse_a_frame():
    for action in ("goto", "press", "screenshot", "wait"):
        try:
            session._target(_Page([]), {"action": action, "frame": "x"}, 100)
            raise AssertionError(action)
        except ValueError as e:
            assert "runs on the page" in str(e)


def test_frame_fields_and_recording_flags_are_accepted():
    c = _client()
    r = c.post("/session", json={"session": "a", "close": True, "return_video": True})
    assert r.status_code == 200 and "video" not in r.json()  # nothing to return for a missing session
    assert c.post("/session", json={"session": "b", "create": False, "record": True,
                                    "steps": [{"action": "frames"}, {"action": "text", "frame": "chat"}]}).status_code == 200


def test_video_over_the_cap_is_refused_not_returned(tmp_path, monkeypatch):
    (tmp_path / "v.webm").write_bytes(b"x" * 64)
    page = type("P", (), {"video": None})()
    monkeypatch.setattr(session, "VIDEO_MAX_BYTES", 10)
    big = session._read_video(page, str(tmp_path))
    assert "base64" not in big and big["bytes"] == 64
    monkeypatch.setattr(session, "VIDEO_MAX_BYTES", 100)
    ok = session._read_video(page, str(tmp_path))
    assert ok["mime"] == "video/webm" and ok["bytes"] == 64


def test_record_without_ffmpeg_fails_fast_instead_of_hanging(monkeypatch):
    monkeypatch.setattr(session, "_ffmpeg_present", lambda: False)
    r = session._do_session({"session": "rec", "record": True}, lambda u, t: None, "", lambda: "t", lambda t: t)
    assert r["error"].startswith("recording_unavailable") and "rec" not in session._sessions


def test_country_is_validated_and_needs_the_evomi_exit():
    c = _client()
    assert c.post("/session", json={"session": "a", "country": "USA"}).status_code == 422
    r = c.post("/session", json={"session": "a", "country": "US", "proxy": "nordvpn-it"}).json()
    assert r["error"].startswith("bad_country")
