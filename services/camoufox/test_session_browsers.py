"""session.py: one browser per exit country, all on one Playwright."""
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import session


class FakeBrowser:
    closed = False
    dead = False  # it died, and nothing noticed yet

    def is_connected(self):
        return not self.closed

    def new_context(self, **_):
        if self.dead:
            self.closed = True  # the event arrives while the failing call runs
            raise RuntimeError("Browser.new_context: Target page, context or browser has been closed")
        return FakeContext(self)

    def close(self):
        self.closed = True


class FakeContext:
    def __init__(self, browser):
        self.browser = browser

    def new_page(self):
        return FakePage(self.browser)

    def close(self):
        pass


class FakePage:
    url = "https://shop.test/"

    def __init__(self, browser):
        self.browser = browser

    def evaluate(self, js, _arg=None):
        if js == "ok":
            return 1
        if js == "driver dies":
            self.browser.close = lambda: threading.Event().wait(3)  # it never answers
            raise RuntimeError("Page.evaluate: Connection closed while reading from the driver")
        if js == "browser dies":
            self.browser.closed = True
        raise RuntimeError("Page.evaluate: Target page, context or browser has been closed")


class FakePlaywright:
    stopped = False

    def stop(self):
        self.stopped = True


@pytest.fixture
def env(monkeypatch):
    started, launched = [], []

    def start():
        started.append(FakePlaywright())
        return started[-1]

    def launch(pw, proxy):
        assert not pw.stopped
        launched.append((proxy["password"], FakeBrowser()))
        return launched[-1][1]

    def clean():
        session._sessions.clear()
        session._browsers.clear()
        session._playwright = None

    monkeypatch.setattr(session, "_start_playwright", start)
    monkeypatch.setattr(session, "_launch", launch)
    clean()
    yield started, launched
    clean()


def ensure(env, country):
    return session._ensure_browser({"password": f"p_{country}"}, country)


def test_countries_get_their_own_browser_on_one_playwright(env):
    us = ensure(env, "US")
    session._sessions["s"] = {"country": "US"}
    default = ensure(env, None)
    assert default is not us and ensure(env, "US") is us
    assert [p for p, _ in env[1]] == ["p_US", "p_None"]
    assert len(env[0]) == 1


def test_idle_country_browser_closes_and_the_next_still_launches(env):
    us = ensure(env, "US")
    ensure(env, None)
    assert us.closed and "US" not in session._browsers
    assert not env[0][0].stopped  # stopping it would block every later launch
    assert not ensure(env, "US").closed and len(env[0]) == 1


def test_a_dead_browser_is_replaced_on_a_fresh_thread(env):
    us, old = ensure(env, "US"), session._executor
    session._start_over()
    old.shutdown(wait=True)
    assert us.closed and env[0][0].stopped and session._executor is not old
    ensure(env, "US")
    assert len(env[0]) == 2


def call(name, js=None, **more):
    c = TestClient(app())
    steps = [{"action": "eval", "js": js}] if js else []
    return c.post("/session", json={"session": name, **{"steps": steps, **more}})


def app():
    a = FastAPI()
    session.register(a, proxy_url="http://u:pw_{country:IT}@proxy.test:1", new_token=lambda: "tok123", session_id=lambda t: t)
    return a


@pytest.fixture
def web(env, monkeypatch):
    monkeypatch.setattr(session.exits, "check", lambda p: None)
    return env


def test_a_browser_that_died_idle_is_replaced_before_the_caller_sees_it(web):
    call("old", "ok")
    web[1][0][1].dead = True
    r = call("new", "ok")
    assert r.status_code == 200 and r.json()["error"] is None and r.json()["created"]
    assert len(web[1]) == 2 and list(session._sessions) == ["new"]
    web[1][1][1].closed = True  # this death was noticed: no failed call is needed
    assert call("newer", "ok").json()["error"] is None and len(web[1]) == 3


def test_a_browser_that_dies_on_the_first_page_load_is_retried_once(web, monkeypatch):
    seen = []

    def step(page, s):
        seen.append(s["action"])
        if len(seen) <= fail:
            page.browser.closed = True
            raise RuntimeError("Page.goto: Target page, context or browser has been closed")
        return True

    monkeypatch.setattr(session, "_run_step", step)
    steps = [{"action": "goto", "url": "https://shop.test/"}, {"action": "eval", "js": "ok"}]
    fail = 1
    r = call("a", steps=steps).json()
    assert r["error"] is None and seen == ["goto", "goto", "eval"]
    seen.clear()
    fail = 9
    assert call("b", steps=steps).json()["error"].startswith("session_lost") and seen == ["goto", "goto"]
    # An open session is never replayed: its page held what the caller had done.
    seen.clear()
    fail = 0
    call("c", steps=steps)
    seen.clear()
    fail = 1
    assert call("c", steps=steps).json()["error"].startswith("session_lost") and seen == ["goto"]


def test_a_page_that_closes_itself_costs_its_own_session_only(web):
    call("login", "ok")
    r = call("other", "window.close()")
    assert r.status_code == 200 and r.json()["error"].startswith("session_lost: step 0 (eval)")
    assert list(session._sessions) == ["login"] and len(web[1]) == 1
    assert call("login", "ok", create=False).json()["results"][0]["ok"]


def test_a_dying_browser_leaves_the_other_countries_alone(web):
    call("us", "ok", country="US")
    call("it", "ok")
    assert call("it", "browser dies").json()["error"].startswith("session_lost")
    assert list(session._sessions) == ["us"]
    assert call("us", "ok", create=False).json()["error"] is None


def test_a_dead_driver_whose_browser_never_closes_blocks_nobody(web, monkeypatch):
    call("a", "ok")
    browser, release = web[1][0][1], threading.Event()

    def dead(**_):
        raise RuntimeError("Browser.new_context: Connection closed while reading from the driver")

    monkeypatch.setattr(browser, "new_context", dead)
    monkeypatch.setattr(browser, "close", lambda: release.wait(20))
    started = time.monotonic()
    assert call("b", "ok").json()["error"] is None
    assert time.monotonic() - started < 5
    release.set()


def test_a_driver_that_dies_under_a_step_is_an_answer_and_is_not_replayed(web):
    call("login", "ok")
    call("a", "ok")
    started = time.monotonic()
    assert call("a", "driver dies").json()["error"].startswith("session_lost: step 0")
    assert call("login", create=False).json()["error"] == "no_session"
    assert call("a", "ok").json()["created"] and time.monotonic() - started < 2


def test_a_dead_driver_is_restarted_once_then_reported(web, monkeypatch):
    calls = []

    def dies(*a):
        calls.append(a)
        raise RuntimeError("Connection closed while reading from the driver")

    with monkeypatch.context() as m:
        m.setattr(session, "_launch", dies)
        assert call("s", "ok").status_code == 502 and len(calls) == 2
    assert call("s", "ok").json()["error"] is None
