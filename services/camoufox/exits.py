"""Exit countries for a session: one place that knows how to move an Evomi
residential exit to another country and what a visitor from there looks like.

The pool default stays the country in PROXY_URL (`_country-IT`): the Akamai
warm page, the render browser and the form flow all keep it. A web_session
can ask for another country on creation; only that session's context moves.

Evomi reads the country from the PASSWORD, `_country-<ISO2>` (docs.evomi.com,
residential "Targeting"). A visitor is coherent when the browser's language
and timezone match the exit too, so a country also sets the context's
locale, timezone and Accept-Language (sites that geo-route on any of them,
e.g. a US store that hides its chat from EU visitors, then see a local).
"""
from __future__ import annotations

import base64
import re
import socket
import ssl

import proxy_relay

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
_COUNTRY_OPT = re.compile(r"_country-[A-Za-z]{2}")


def normalize(country: str | None) -> str | None:
    """'us' -> 'US'; None or '' -> None (the pool default). Raises on anything else."""
    if not country:
        return None
    if not _ISO2.match(country):
        raise ValueError(f"country must be an ISO 3166-1 alpha-2 code, got {country!r}")
    return country.upper()


def with_country(proxy: dict | None, country: str | None) -> dict | None:
    """The same Playwright proxy dict, its exit moved to `country` (rewrites an
    existing `_country-XX` option or adds one). None country: unchanged.
    Never log the result: it carries the credential."""
    cc = normalize(country)
    if proxy is None or cc is None:
        return proxy
    password = proxy.get("password") or ""
    if _COUNTRY_OPT.search(password):
        password = _COUNTRY_OPT.sub(f"_country-{cc}", password, count=1)
    else:
        password = f"{password}_country-{cc}"
    return {**proxy, "password": password}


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


def relayed(proxy: dict, key: str) -> dict:
    """The proxy behind its own local relay (proxy_relay.py): Firefox caches proxy
    credentials per proxy host, so without this every Evomi context would reuse
    the first login, and with it the first country. Stop it with
    proxy_relay.stop(key) when the session closes."""
    m = re.match(r"^(https?)://([^:/]+):(\d+)$", proxy["server"])
    if not m:
        raise ValueError("proxy server must be http(s)://host:port")
    scheme, host, port = m.group(1), m.group(2), int(m.group(3))
    auth_b64 = base64.b64encode(f"{proxy['username']}:{proxy['password']}".encode()).decode()

    def connect() -> socket.socket:
        raw = socket.create_connection((host, port), timeout=30)
        if scheme == "https":
            return ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        return raw

    return {"server": proxy_relay.start(key, connect, auth_b64, label=f"exit {key}")}
