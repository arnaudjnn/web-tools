"""/session wiring without a browser: the models resolve as a JSON body (they
once sat inside register() under `from __future__ import annotations` and
FastAPI read the request as a query param: 422 on every call)."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import exits
import session

PROXY = "http://u:pw_country-{country:IT}_session-{session}@proxy.test:1000"


def _client():
    app = FastAPI()
    session.register(app, proxy_url=PROXY,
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


def test_exits_are_listed_by_name_and_an_unknown_one_is_refused(monkeypatch):
    monkeypatch.setenv("EXITS", '{"flat": "http://10.0.0.5:8101", "main": "default"}')
    c = _client()
    assert c.get("/sessions").json()["exits"] == ["default", "flat", "main"]
    r = c.post("/session", json={"session": "a", "proxy": "tor"})
    assert r.status_code == 200 and r.json()["error"].startswith("unknown_exit")
    assert c.post("/session", json={"session": "a", "proxy": "not a name"}).status_code == 422


class _Ctx:
    def new_page(self):
        return type("P", (), {"url": "about:blank"})()

    def close(self):
        pass


def _opened(monkeypatch, exits_env, check=lambda p: None):
    """The proxy of every context opened, with no browser and no network."""
    servers = []
    browser = type("B", (), {"new_context": lambda self, **kw: servers.append(kw["proxy"]) or _Ctx()})()
    monkeypatch.setenv("EXITS", exits_env)
    monkeypatch.setattr(session, "_ensure_browser", lambda proxy, country=None: browser)
    monkeypatch.setattr(session, "_sessions", {})
    monkeypatch.setattr(session, "_turns", {})
    monkeypatch.setattr(exits, "check", check)
    return servers


def test_a_session_opened_again_takes_its_exits_next_url(monkeypatch):
    servers = _opened(monkeypatch, '{"flat": ["http://a:1", "http://b:1"]}')
    c = _client()
    for name in ("s", "s", "other"):  # the second call finds the page still open
        c.post("/session", json={"session": name, "proxy": "flat"})
    assert [p["server"] for p in servers] == ["http://a:1", "http://a:1"]
    for _ in range(2):
        c.post("/session", json={"session": "s", "close": True})  # closing twice moves once
    c.post("/session", json={"session": "s", "proxy": "flat"})
    assert servers[-1]["server"] == "http://b:1"


def test_an_unavailable_exit_is_an_answer_not_a_502(monkeypatch):
    def check(p):
        raise exits.Unavailable("the proxy answered 503", 540)
    servers = _opened(monkeypatch, '{"flat": "http://a:1"}', check)
    r = _client().post("/session", json={"session": "s", "proxy": "flat"})
    assert r.status_code == 200 and servers == []
    assert r.json()["error"] == "exit_unavailable: the proxy answered 503" and r.json()["retry_after_s"] == 540


def test_the_default_exit_takes_the_callers_country_and_token(monkeypatch):
    servers = _opened(monkeypatch, "")
    c = _client()
    c.post("/session", json={"session": "a", "exit_session": "abcdef1234"})
    c.post("/session", json={"session": "b", "exit_session": "abcdef1234", "country": "us"})
    assert [p["password"] for p in servers] == ["pw_country-IT_session-abcdef1234", "pw_country-US_session-abcdef1234"]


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
    r = session._do_session({"session": "rec", "record": True}, "", lambda: "t", lambda t: t)
    assert r["error"].startswith("recording_unavailable") and "rec" not in session._sessions


def test_country_needs_an_exit_that_takes_one(monkeypatch):
    monkeypatch.setenv("EXITS", '{"flat": "http://10.0.0.5:8101"}')
    c = _client()
    assert c.post("/session", json={"session": "a", "country": "USA"}).status_code == 422
    r = c.post("/session", json={"session": "a", "country": "US", "proxy": "flat"}).json()
    assert r["error"].startswith("bad_country")
