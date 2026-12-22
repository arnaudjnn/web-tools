"""session.py: one browser per exit country, all on one Playwright."""
import pytest

import session


class FakeBrowser:
    closed = False

    def close(self):
        self.closed = True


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
    session._drop_browser()
    session._reset_executor()
    assert us.closed and env[0][0].stopped and session._executor is not old
    ensure(env, "US")
    assert len(env[0]) == 2
