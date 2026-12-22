"""Per-session exit countries (exits.py)."""
import pytest

import exits

BASE = {"server": "http://rp.evomi.com:1000", "username": "u", "password": "pw_country-IT_session-abc123defg_lifetime-60"}


def test_rewrites_the_pool_country():
    p = exits.with_country(BASE, "us")
    assert p["password"] == "pw_country-US_session-abc123defg_lifetime-60"
    assert BASE["password"].startswith("pw_country-IT")  # the pool's dict is untouched


def test_adds_a_country_when_the_pool_has_none():
    p = exits.with_country({**BASE, "password": "pw_session-abc"}, "GB")
    assert p["password"] == "pw_session-abc_country-GB"


def test_no_country_keeps_the_pool_default():
    assert exits.with_country(BASE, None) is BASE
    assert exits.context_options(None) == {}


def test_a_known_country_looks_local():
    o = exits.context_options("US")
    assert o["locale"] == "en-US" and o["timezone_id"] == "America/New_York"
    assert o["extra_http_headers"]["Accept-Language"].startswith("en-US")
    assert exits.context_options("BR") == {}  # exit only, browser defaults


def test_rejects_anything_but_iso2():
    for bad in ("USA", "u", "U1", "US_x"):
        with pytest.raises(ValueError):
            exits.normalize(bad)
