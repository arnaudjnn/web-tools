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
