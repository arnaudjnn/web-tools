"""Exits: which proxy a browser leaves through, and what a visitor from there looks like.

An exit is a NAME and a proxy URL, both set by whoever deploys; no provider is
known here. `PROXY_URL` is the exit named "default". `EXITS` adds others, as JSON:

    {"flat": "http://10.0.0.5:8101", "pool": ["http://a:3128", "http://b:3128"], "main": "default"}

A list is several addresses of one exit: a session that is closed and opened again
under the same name takes the next one. "default" as a value is another name for
PROXY_URL.

Two placeholders are filled in wherever a provider wants them:

    {country}      ISO 3166-1 alpha-2; {country:IT} is IT unless the caller asks
    {session}      6-10 alphanumerics; the same token keeps the same IP

A URL without them is used as it is. See docs/proxies.md for examples.

A visitor is coherent when the browser's language and timezone match the exit, so a
country also sets the context's locale, timezone and Accept-Language (sites that
geo-route on any of them, e.g. a US store that hides its chat from EU visitors).
"""
from __future__ import annotations

import base64
import json
import os
import re
import socket
import ssl
from urllib.parse import unquote

import proxy_session

DEFAULT = "default"
NAME = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$"
PROBE_TIMEOUT_S = 8
RETRY_AFTER_S = 60  # when an unavailable exit does not say
_COUNTRY = re.compile(r"\{country(?::([A-Za-z]{2}))?\}")
_SESSION = "{session}"
_URL = re.compile(r"^(https?|socks5)://(?:([^:@/]+):([^@]+)@)?([^@/]+?)/?$")


class Unavailable(Exception):
    """The proxy itself refuses or does not answer; nothing reached a site."""

    def __init__(self, reason: str, retry_after_s: int = RETRY_AFTER_S):
        super().__init__(reason)
        self.retry_after_s = retry_after_s


def names(default_url: str) -> dict[str, list[str]]:
    """Every configured exit and its URLs. Raises ValueError on a malformed EXITS."""
    out = {DEFAULT: [default_url]} if default_url else {}
    raw = os.environ.get("EXITS", "").strip()
    if raw:
        try:
            extra = json.loads(raw)
            for name, urls in extra.items():
                urls = [urls] if isinstance(urls, str) else list(urls)
                if not urls or not all(isinstance(u, str) and u for u in urls):
                    raise ValueError(name)
                out[name] = [default_url if u == DEFAULT else u for u in urls]
        except (ValueError, AttributeError, TypeError):  # never echo it: it holds credentials
            raise ValueError("EXITS must be JSON: {name: proxy URL, or a list of them}") from None
    return out


def takes_country(url: str) -> bool:
    return bool(_COUNTRY.search(url))


def proxy(url: str, session: str | None = None, country: str | None = None) -> dict | None:
    """A proxy URL as Playwright's dict, placeholders filled. None when it is not one.
    Never log the result: it carries the credential."""
    cc = normalize(country)
    url = _COUNTRY.sub(lambda m: cc or (m.group(1) or "").upper(), url or "")
    if _SESSION in url:
        url = url.replace(_SESSION, proxy_session.session_id(session or proxy_session.new_token()))
    m = _URL.match(url)
    if not m:
        return None
    scheme, user, password, host = m.groups()
    out = {"server": f"{scheme}://{host}"}
    if user:
        out.update(username=unquote(user), password=unquote(password))
    return out


def check(p: dict, target: str = "example.com:443") -> None:
    """One CONNECT through the proxy; raises Unavailable when the PROXY says no (its
    login, its credit, a pause) or does not answer. Any other answer means it works:
    what it says about this target is not our question. SOCKS is not checked."""
    scheme, _, rest = p["server"].partition("://")
    if scheme == "socks5":
        return
    host, _, port = rest.rpartition(":") if ":" in rest else (rest, "", "")
    head = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
    if p.get("username"):
        auth = base64.b64encode(f"{p['username']}:{p['password']}".encode()).decode()
        head += f"Proxy-Authorization: Basic {auth}\r\n"
    try:
        with socket.create_connection((host, int(port or (443 if scheme == "https" else 80))), timeout=PROBE_TIMEOUT_S) as raw:
            s = ssl.create_default_context().wrap_socket(raw, server_hostname=host) if scheme == "https" else raw
            s.sendall((head + "\r\n").encode())
            answer = b""
            while b"\r\n\r\n" not in answer and len(answer) < 16384:
                chunk = s.recv(4096)
                if not chunk:
                    break
                answer += chunk
        status = int(answer.split(b" ", 2)[1])
    except (OSError, IndexError, ValueError) as e:
        raise Unavailable(f"the proxy did not answer ({type(e).__name__})") from None
    if status in (402, 407, 429, 503):
        after = re.search(rb"\r\nretry-after:\s*(\d+)", answer, re.I)
        raise Unavailable(f"the proxy answered {status}", int(after.group(1)) if after else RETRY_AFTER_S)


# ISO 3166-1 alpha-2 -> (locale, IANA timezone). Countries we have a reason to
# browse from; extend as needed. A country missing here is still accepted for
# the exit, only the locale/timezone are left to the browser's defaults.
COUNTRIES: dict[str, tuple[str, str]] = {
    "US": ("en-US", "America/New_York"),
    "CA": ("en-CA", "America/Toronto"),
    "GB": ("en-GB", "Europe/London"),
    "IE": ("en-IE", "Europe/Dublin"),
    "AU": ("en-AU", "Australia/Sydney"),
    "IT": ("it-IT", "Europe/Rome"),
    "FR": ("fr-FR", "Europe/Paris"),
    "DE": ("de-DE", "Europe/Berlin"),
    "ES": ("es-ES", "Europe/Madrid"),
    "NL": ("nl-NL", "Europe/Amsterdam"),
}

_ISO2 = re.compile(r"^[A-Za-z]{2}$")


def normalize(country: str | None) -> str | None:
    """'us' -> 'US'; None or '' -> None (the pool default). Raises on anything else."""
    if not country:
        return None
    if not _ISO2.match(country):
        raise ValueError(f"country must be an ISO 3166-1 alpha-2 code, got {country!r}")
    return country.upper()


def context_options(country: str | None) -> dict:
    """new_context() kwargs that make the visitor look local to `country`."""
    cc = normalize(country)
    if cc is None or cc not in COUNTRIES:
        return {}
    locale, tz = COUNTRIES[cc]
    lang = locale.split("-")[0]
    return {
        "locale": locale,
        "timezone_id": tz,
        "extra_http_headers": {"Accept-Language": f"{locale},{lang};q=0.9"},
    }

