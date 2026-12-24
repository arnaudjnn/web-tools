"""PROXY_URL, whoever the provider is. Used by app.py and, in its own venv, by
agent_runner.py: standard library only.

Placeholders are filled in wherever a provider wants them: `{country:US}` is US, and
`{session}` a fresh token per call. A URL without them is used as it is. Same
syntax as the Camoufox sidecar's exits.py; see docs/proxies.md.
"""
from __future__ import annotations

import re
import secrets
from urllib.parse import unquote

_COUNTRY = re.compile(r"\{country(?::([A-Za-z]{2}))?\}")
_URL = re.compile(r"^(https?|socks5)://(?:([^:@/]+):([^@]+)@)?([^@/]+?)/?$")


def fill(url: str) -> str:
    """The URL with its placeholders filled."""
    url = _COUNTRY.sub(lambda m: (m.group(1) or "").upper(), url or "")
    return url.replace("{session}", secrets.token_hex(5))


def parse(url: str) -> dict | None:
    """The browser's proxy dict; None when it is not a proxy URL. Never log the result."""
    m = _URL.match(fill(url))
    if not m:
        return None
    scheme, user, password, host = m.groups()
    out = {"server": f"{scheme}://{host}"}
    if user:
        out.update(username=unquote(user), password=unquote(password))
    return out
